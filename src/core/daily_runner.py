import importlib
import argparse
import csv
import json
import math
import time
import datetime
from core.vault_log import write_vault_log
from pathlib import Path

from core.signals import add_indicators, add_relative_strength
from core.risk import add_position_size
from core.portfolio import (
    load_portfolio, position_count, sector_counts, total_invested,
    held_tickers, add_position, remove_position, add_to_position, save_portfolio,
    current_value, unrealized_pnl,
)
from core.price_cache import get_price_history, get_benchmark_history
from core.trade_log import log_trade

PROFILE_REGISTRY = {
    "profile_1": "profiles.profile_1.strategy",
    # "profile_2": "profiles.profile_2.strategy",  # not implemented yet -- needs fundamentals/news/LLM
    #                                               infrastructure first, see claude/development-backlog.md item 3b
}


def load_profile(profile_name: str):
    """Dynamically imports the chosen profile module. Every profile
    module must expose add_entry_signal(df) -> df, check_exit(position,
    today_row) -> dict, and trading_days_held(entry_date) -> int --
    daily_runner.py doesn't know or care HOW a profile decides, only
    that it exposes this interface."""
    if profile_name not in PROFILE_REGISTRY:
        raise ValueError(f"Unknown profile {profile_name!r}. Available: {list(PROFILE_REGISTRY)}")
    module = importlib.import_module(PROFILE_REGISTRY[profile_name])
    return module.add_entry_signal, module.check_exit, module.trading_days_held

PRICE_LOOKBACK_DAYS = 185       # equivalent to the old LOOKBACK = "6mo"
BENCHMARK_LOOKBACK_DAYS = 730   # equivalent to the old BENCHMARK_LOOKBACK = "2y"
REGIME_SMA_WINDOW = 200
MAX_POSITIONS = 10
CASH_RESERVE_PCT = 0.10
MIN_ADX = 20  # quality floor -- a candidate must show genuine trend strength, not just rank well today
ROTATION_SCORE_MARGIN = 1.5
MIN_HOLDING_DAYS_FOR_ROTATION = 14
SCENARIO = "scenario_1"

BENCHMARKS = {"europe": "^STOXX50E", "global": "^GSPC"}

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"


# ---------------------------------------------------------------------
# Transaction cost model (moved here 2026-12-10, from core/backtester.py
# -- core/backtester.py now imports these FROM here instead of defining
# its own copy; it already imports several other things from this
# module, so this is the only direction that avoids a circular import).
#
# Previously defined but never actually applied anywhere in this file:
# the fee only ever existed in the backtester's replay, never in live
# trading, so every live profile 1 commit so far has recorded trades at
# their raw shares*price with no commission/FX cost deducted at all.
# Fixed going forward only -- past committed state/logs are left as-is.
# ---------------------------------------------------------------------

def commission_for(ticker: str, track: str) -> float:
    if track == "global":
        return 1.00
    if ticker.endswith(".AS") or ticker.endswith(".BR"):
        return 2.00
    return 3.90


def fx_fee_for(track: str, trade_value: float) -> float:
    return trade_value * 0.0025 if track == "global" else 0.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the daily trading engine for a given scenario.")
    parser.add_argument("--scenario", default=SCENARIO,
                         help="Portfolio scenario name -- determines which saved state/log file is used "
                              "(e.g. scenario_1, scenario_2). Defaults to scenario_1.")
    parser.add_argument("--profile", default="profile_1", choices=list(PROFILE_REGISTRY),
                         help="Strategy profile to run -- determines the entry/exit decision logic used.")
    return parser.parse_args()


def load_latest_universe() -> dict:
    files = sorted(DATA_DIR.glob("universe_*.json"))
    with open(files[-1]) as f:
        return json.load(f)


def market_regime_ok(benchmark_df, window: int = REGIME_SMA_WINDOW) -> bool:
    if len(benchmark_df) < window:
        return True
    sma = benchmark_df["Close"].rolling(window=window).mean()
    return bool(benchmark_df["Close"].iloc[-1] > sma.iloc[-1])


def check_open_positions(portfolio_state: dict, price_data: dict, check_exit) -> list:
    exit_candidates = []
    for position in portfolio_state["positions"]:
        ticker = position["ticker"]
        prices = price_data.get(ticker)
        if prices is None or len(prices) < 60:
            print(f"  Skipping exit check for {ticker}: no recent price data")
            continue
        df = add_indicators(prices)
        today_row = df.iloc[-1]
        if math.isnan(today_row["Close"]):
            valid = df[df["Close"].notna()]
            if valid.empty:
                print(f"  Skipping exit check for {ticker}: no valid (non-NaN) close price available")
                continue
            today_row = valid.iloc[-1]
            print(f"  Warning: {ticker}'s latest close is missing/NaN -- falling back to its last "
                  f"known valid close ({today_row['Close']:.2f}, from {today_row.name}) for today's "
                  f"exit check instead of silently skipping it")
        result = check_exit(position, today_row)
        position["highest_close"] = result["highest_close"]
        if result["exit"]:
            exit_candidates.append({
                "ticker": ticker,
                "track": position["track"],
                "reason": result["reason"],
                "exit_price": round(result["exit_price"], 2),
                "shares": position["shares"],
                "proceeds": round(result["exit_price"] * position["shares"], 2),
            })
    return exit_candidates


def confirm_and_execute_exits(exit_candidates: list, portfolio_state: dict, scenario: str, as_of_date: str,
                               trade_log_entries: list) -> dict:
    if not exit_candidates:
        return portfolio_state

    print("\nThe following positions have hit an exit condition (auto-approved):")
    for e in exit_candidates:
        print(f"  {e['ticker']}: {e['reason']} at {e['exit_price']} "
              f"({e['shares']} shares, proceeds ~{e['proceeds']})")

    approved_tickers = {e["ticker"] for e in exit_candidates}

    for e in exit_candidates:
        if e["ticker"] in approved_tickers:
            fee = commission_for(e["ticker"], e["track"]) + fx_fee_for(e["track"], e["proceeds"])
            portfolio_state = remove_position(portfolio_state, e["ticker"], e["exit_price"], fee=fee)
            trade_log_entries.append({
                "date": as_of_date, "ticker": e["ticker"], "action": "exit",
                "shares": e["shares"], "price": e["exit_price"],
                "reason": e["reason"], "shares_after": 0,
            })
            print(f"Recorded exit: {e['ticker']} (fee ~{fee:.2f})")

    return portfolio_state


def find_candidates(universe: dict, price_data: dict, benchmarks: dict, portfolio_value: float, add_entry_signal) -> list:
    """Scans EVERY downloaded ticker for a fresh entry signal, regardless
    of whether it's currently held -- a held ticker whose signal fires
    again is a pyramid candidate, not a new position, and select_shortlist
    is what tells the two apart (held vs. not), not this function."""
    europe_set = set(universe["europe"])
    sectors = universe.get("sectors", {})
    candidates = []

    regime_ok = {track: market_regime_ok(df) for track, df in benchmarks.items()}
    for track, ok in regime_ok.items():
        if not ok:
            print(f"Market regime filter: {track} benchmark below its {REGIME_SMA_WINDOW}-day SMA "
                  f"-- pausing new entries for this track today")

    for ticker, prices in price_data.items():
        if len(prices) < 60:
            continue
        track = "europe" if ticker in europe_set else "global"
        if not regime_ok[track]:
            continue
        try:
            df = add_indicators(prices)
            df = add_relative_strength(df, benchmarks[track])
            df = add_entry_signal(df)
            df = add_position_size(df, portfolio_value)
            today = df.iloc[-1]
            if today["entry_signal"] and today["adx14"] >= MIN_ADX:
                candidates.append({
                    "ticker": ticker,
                    "track": track,
                    "sector": sectors.get(ticker, "Unknown"),
                    "close": round(today["Close"], 2),
                    "stop_price": round(today["stop_price"], 2),
                    "shares": int(today["position_shares"]),
                    "cost": round(today["position_cost"], 2),
                    "adx14": today["adx14"],
                    "rel_strength_60d": today["rel_strength_60d"],
                    "atr14": today["atr14"],
                })
        except Exception as e:
            print(f"  Skipped {ticker}: {e}")
    return candidates


def zscore_params(values: list) -> tuple:
    mean = sum(values) / len(values)
    variance = sum((v - mean) ** 2 for v in values) / len(values)
    std = variance ** 0.5
    return mean, std


def apply_zscore(value: float, mean: float, std: float) -> float:
    if std == 0:
        return 0.0
    return (value - mean) / std


def score_candidates(candidates: list) -> tuple:
    adx_mean, adx_std = zscore_params([c["adx14"] for c in candidates])
    rs_mean, rs_std = zscore_params([c["rel_strength_60d"] for c in candidates])
    for c in candidates:
        za = apply_zscore(c["adx14"], adx_mean, adx_std)
        zr = apply_zscore(c["rel_strength_60d"], rs_mean, rs_std)
        c["score"] = 0.5 * za + 0.5 * zr
    ranked = sorted(candidates, key=lambda c: c["score"], reverse=True)
    return ranked, (adx_mean, adx_std, rs_mean, rs_std)


def select_shortlist(ranked_candidates: list, portfolio_state: dict, portfolio_value: float,
                      max_positions: int = MAX_POSITIONS, cash_reserve_pct: float = CASH_RESERVE_PCT) -> tuple:
    """Walks ranked_candidates once, in score order, routing each into
    exactly one bucket -- never double-booking cash between them:

    - already held, fresh re-confirmed entry signal -> PYRAMID candidate
      (adds to the existing position via add_to_position). Exempt from
      max_positions and the sector cap: adding to a name you already
      hold never opens a new slot or changes sector exposure count. No
      cap on how many times one position can be pyramided -- each add
      is independently risk-sized off current portfolio value (same
      ATR-based formula as a brand-new entry, via add_position_size),
      so the cash-reserve floor is what ultimately throttles growth,
      the same way it throttles everything else here.
    - not held, room available under max_positions/sector cap/cash
      reserve -> shortlist (brand-new entry), same gating as before
      this change.
    - not held, no room -> blocked (eligible for the rotation check).
      A pyramid candidate that doesn't currently fit under the cash
      reserve is silently skipped, not "blocked" -- rotation swaps a
      weak HELD position for a new one, which isn't a meaningful
      concept for a ticker that's already held.

    Note: this cash-reserve gating uses each candidate's pre-fee "cost"
    (shares*price), same as core/backtester.py's own select_shortlist
    call -- the fee is only actually charged at execution time
    (confirm_and_record/confirm_and_pyramid), consistent with how the
    already-validated backtester treats it, rather than introducing a
    stricter live-only reserve check that would make live and
    backtested behavior diverge.

    Returns (shortlist, pyramid_candidates, blocked)."""
    already_held = held_tickers(portfolio_state)
    running_count = position_count(portfolio_state)
    running_sector_counts = dict(sector_counts(portfolio_state))
    running_cash = portfolio_state["cash"]
    min_cash_reserve = cash_reserve_pct * portfolio_value

    shortlist = []
    pyramid_candidates = []
    blocked = []
    for c in ranked_candidates:
        if c["ticker"] in already_held:
            if running_cash - c["cost"] < min_cash_reserve:
                continue
            pyramid_candidates.append(c)
            running_cash -= c["cost"]
            continue
        if running_count >= max_positions:
            blocked.append(c)
            continue
        if running_cash - c["cost"] < min_cash_reserve:
            blocked.append(c)
            continue
        hypothetical_count = running_count + 1
        sector_cap = max(1, hypothetical_count // 3)
        current_sector_count = running_sector_counts.get(c["sector"], 0)
        if current_sector_count >= sector_cap:
            blocked.append(c)
            continue
        shortlist.append(c)
        running_count = hypothetical_count
        running_sector_counts[c["sector"]] = current_sector_count + 1
        running_cash -= c["cost"]
    return shortlist, pyramid_candidates, blocked


def confirm_and_record(shortlist: list, portfolio_state: dict, scenario: str, as_of_date: str,
                        trade_log_entries: list) -> dict:
    print(f"\nTaking all {len(shortlist)} shortlisted candidate(s) (auto-approved):")
    approved_tickers = {c["ticker"] for c in shortlist}

    for c in shortlist:
        if c["ticker"] in approved_tickers:
            fee = commission_for(c["ticker"], c["track"]) + fx_fee_for(c["track"], c["shares"] * c["close"])
            portfolio_state = add_position(
                portfolio_state,
                ticker=c["ticker"],
                sector=c["sector"],
                entry_date=as_of_date,
                entry_price=c["close"],
                shares=c["shares"],
                stop_price=c["stop_price"],
                track=c["track"],
                atr_at_entry=c["atr14"],
                fee=fee,
            )
            score = c.get("score")
            adx = c.get("adx14")
            reason = f"score={score:.2f}, ADX={adx:.1f}" if score is not None and adx is not None else "new entry"
            trade_log_entries.append({
                "date": as_of_date, "ticker": c["ticker"], "action": "entry",
                "shares": c["shares"], "price": c["close"],
                "reason": reason, "shares_after": c["shares"],
            })
            print(f"Recorded entry: {c['ticker']} (fee ~{fee:.2f})")

    return portfolio_state


def confirm_and_pyramid(pyramid_candidates: list, portfolio_state: dict, scenario: str, as_of_date: str,
                         trade_log_entries: list) -> dict:
    """Adds to an existing position on a fresh re-confirmed entry signal.
    Deliberately uses add_to_position (not add_position): it grows
    shares and recomputes entry_price as the weighted-average cost
    basis, but leaves entry_date, stop_price, atr_at_entry, and
    highest_close untouched -- check_exit never reads stop_price at
    all, and keeping atr_at_entry anchored to the ORIGINAL entry means
    the trailing-stop distance stays based on the volatility measured
    at the position's true first entry, not reset by a later add."""
    print(f"\nAdding to {len(pyramid_candidates)} existing position(s) on a fresh "
          f"re-confirmed signal (auto-approved):")
    for c in pyramid_candidates:
        position = next(p for p in portfolio_state["positions"] if p["ticker"] == c["ticker"])
        shares_before = position["shares"]
        fee = commission_for(c["ticker"], c["track"]) + fx_fee_for(c["track"], c["shares"] * c["close"])
        add_to_position(portfolio_state, c["ticker"], c["shares"], c["close"], fee=fee)
        trade_log_entries.append({
            "date": as_of_date, "ticker": c["ticker"], "action": "add",
            "shares": c["shares"], "price": c["close"],
            "reason": f"pyramid add, score={c['score']:.2f}", "shares_after": shares_before + c["shares"],
        })
        print(f"Added to {c['ticker']}: +{c['shares']} shares @ {c['close']} "
              f"(now {shares_before + c['shares']} shares, fee ~{fee:.2f})")
    return portfolio_state


def score_held_position(position: dict, price_data: dict, benchmarks: dict, scoring_params: tuple):
    ticker = position["ticker"]
    prices = price_data.get(ticker)
    if prices is None or len(prices) < 60:
        return None
    track = position["track"]
    df = add_indicators(prices)
    df = add_relative_strength(df, benchmarks[track])
    today = df.iloc[-1]
    adx_mean, adx_std, rs_mean, rs_std = scoring_params
    za = apply_zscore(today["adx14"], adx_mean, adx_std)
    zr = apply_zscore(today["rel_strength_60d"], rs_mean, rs_std)
    score = 0.5 * za + 0.5 * zr
    return score, round(today["Close"], 2)


def evaluate_rotation(blocked_candidates: list, portfolio_state: dict, price_data: dict,
                    benchmarks: dict, scoring_params: tuple, trading_days_held) -> dict:
    if not blocked_candidates or not portfolio_state["positions"]:
        return None

    eligible_held = []
    for position in portfolio_state["positions"]:
        days = trading_days_held(position["entry_date"])
        if days >= MIN_HOLDING_DAYS_FOR_ROTATION:
            result = score_held_position(position, price_data, benchmarks, scoring_params)
            if result is not None:
                held_score, held_close = result
                eligible_held.append((position, held_score, held_close))

    if not eligible_held:
        return None

    weakest_position, weakest_score, weakest_close = min(eligible_held, key=lambda x: x[1])
    best_blocked = blocked_candidates[0]
    margin = best_blocked["score"] - weakest_score

    if margin >= ROTATION_SCORE_MARGIN:
        return {
            "sell": weakest_position,
            "sell_score": weakest_score,
            "sell_price": weakest_close,
            "buy": best_blocked,
        }
    return None


def confirm_and_execute_rotation(rotation: dict, portfolio_state: dict, scenario: str, as_of_date: str,
                                  trade_log_entries: list) -> dict:
    sell = rotation["sell"]
    buy = rotation["buy"]
    margin = buy["score"] - rotation["sell_score"]
    print(f"\nRotation opportunity: {buy['ticker']} (score={buy['score']:.2f}) would replace "
          f"{sell['ticker']} (score={rotation['sell_score']:.2f}) -- margin {margin:.2f} (auto-approved).")

    sell_fee = commission_for(sell["ticker"], sell["track"]) + fx_fee_for(
        sell["track"], rotation["sell_price"] * sell["shares"])
    buy_fee = commission_for(buy["ticker"], buy["track"]) + fx_fee_for(buy["track"], buy["cost"])

    # Affordability check -- without this, a rotation buy could be sized
    # against stale/mark-to-market portfolio value that cash on hand
    # doesn't actually support, driving cash negative. Only proceed if
    # the buy (now fee-inclusive) is covered by what the sell actually
    # frees up (also fee-inclusive).
    sell_proceeds = rotation["sell_price"] * sell["shares"] - sell_fee
    cash_after_sell = portfolio_state["cash"] + sell_proceeds
    if buy["cost"] + buy_fee > cash_after_sell:
        print(f"Rotation aborted: buying {buy['ticker']} would cost {buy['cost'] + buy_fee:.2f} (incl. fee) "
              f"but only {cash_after_sell:.2f} would be available after selling "
              f"{sell['ticker']} (net of its own fee). Skipping -- no partial swap, no cash overdraft.")
        return portfolio_state

    portfolio_state = remove_position(portfolio_state, sell["ticker"], rotation["sell_price"], fee=sell_fee)
    trade_log_entries.append({
        "date": as_of_date, "ticker": sell["ticker"], "action": "rotation_sell",
        "shares": sell["shares"], "price": rotation["sell_price"],
        "reason": f"rotated out for {buy['ticker']} (margin {margin:.2f})", "shares_after": 0,
    })
    portfolio_state = add_position(
        portfolio_state,
        ticker=buy["ticker"],
        sector=buy["sector"],
        entry_date=as_of_date,
        entry_price=buy["close"],
        shares=buy["shares"],
        stop_price=buy["stop_price"],
        track=buy["track"],
        atr_at_entry=buy["atr14"],
        fee=buy_fee,
    )
    trade_log_entries.append({
        "date": as_of_date, "ticker": buy["ticker"], "action": "rotation_buy",
        "shares": buy["shares"], "price": buy["close"],
        "reason": f"rotated in from {sell['ticker']} (margin {margin:.2f})", "shares_after": buy["shares"],
    })
    print(f"Rotation executed: sold {sell['ticker']} (fee ~{sell_fee:.2f}), "
          f"bought {buy['ticker']} (fee ~{buy_fee:.2f})")
    return portfolio_state


def log_daily_snapshot(portfolio_state: dict, scenario: str, as_of: str = None, price_data: dict = None) -> None:
    """Appends one row per day to a running CSV log, so the portfolio's
    day-by-day history survives even though save_portfolio() only ever
    keeps the latest state. This is what the eventual equity curve /
    report gets built from -- call it once per run, after the day's
    decisions are made, regardless of whether anything happened.
    Idempotent per date: re-running and re-committing on the same day
    overwrites that day's row instead of duplicating it.

    `price_data` (ticker -> OHLC DataFrame), when passed, marks every
    open position to its current price so `market_value` and
    `unrealized_pnl` are real mark-to-market figures. `portfolio_value`
    is kept as the cash+cost-basis total for backward compatibility with
    existing log rows -- it is NOT the portfolio's real value, just the
    original accounting figure. Without price_data, market_value and
    unrealized_pnl fall back to cost basis / 0.0 -- callers should
    always pass price_data when they have it, which is every real run.

    Uses DictReader/DictWriter so adding new columns (as done here) never
    corrupts old rows: any row written before this change simply gets
    blank values for the new columns when rewritten, rather than the
    file becoming unreadable or column-misaligned."""
    as_of = as_of or datetime.date.today().isoformat()
    log_path = DATA_DIR / f"daily_log_{scenario}.csv"

    fieldnames = ["date", "cash", "invested", "portfolio_value",
                  "market_value", "unrealized_pnl", "open_positions"]

    rows = []
    if log_path.exists():
        with open(log_path, "r", newline="") as f:
            rows = list(csv.DictReader(f))

    invested = total_invested(portfolio_state)
    market_value_positions = current_value(portfolio_state, price_data)
    pnl = market_value_positions - invested
    cash = portfolio_state["cash"]

    new_row = {
        "date": as_of,
        "cash": round(cash, 2),
        "invested": round(invested, 2),
        "portfolio_value": round(cash + invested, 2),
        "market_value": round(cash + market_value_positions, 2),
        "unrealized_pnl": round(pnl, 2),
        "open_positions": position_count(portfolio_state),
    }

    existing_dates = [r["date"] for r in rows]
    if as_of in existing_dates:
        rows[existing_dates.index(as_of)] = new_row
    else:
        rows.append(new_row)

    with open(log_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, restval="", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    args = parse_args()
    scenario = args.scenario
    add_entry_signal, check_exit, trading_days_held = load_profile(args.profile)

    as_of_date = datetime.date.today().isoformat()
    trade_log_entries = []  # collected as trades are computed; only written to disk if committed below

    universe = load_latest_universe()
    all_tickers = universe["europe"] + universe["global"]

    portfolio_state = load_portfolio(scenario)
    held = held_tickers(portfolio_state)
    download_list = sorted(set(all_tickers) | held)

    print(f"Portfolio ({scenario}): cash={portfolio_state['cash']:.2f}, "
          f"invested={total_invested(portfolio_state):.2f}, open positions={position_count(portfolio_state)}")

    start = time.time()
    price_data = get_price_history(download_list, min_lookback_days=PRICE_LOOKBACK_DAYS)
    benchmarks = get_benchmark_history(BENCHMARKS, min_lookback_days=BENCHMARK_LOOKBACK_DAYS)
    print(f"Ready: {len(price_data)} tickers + {len(benchmarks)} benchmarks in {time.time() - start:.1f}s")

    market_value_positions = current_value(portfolio_state, price_data)
    print(f"Mark-to-market: positions worth {market_value_positions:.2f} "
          f"(unrealized P&L: {unrealized_pnl(portfolio_state, price_data):+.2f}), "
          f"total portfolio value {portfolio_state['cash'] + market_value_positions:.2f}")

    exit_candidates = []
    shortlist = []
    pyramid_candidates = []
    rotation = None

    if portfolio_state["positions"]:
        print("\nChecking open positions for exit conditions...")
        exit_candidates = check_open_positions(portfolio_state, price_data, check_exit)
        if exit_candidates:
            portfolio_state = confirm_and_execute_exits(exit_candidates, portfolio_state, scenario, as_of_date,
                                                         trade_log_entries)
        else:
            print("No exit conditions triggered today.")

    portfolio_value = portfolio_state["cash"] + current_value(portfolio_state, price_data)

    print("\nScanning for entry signals...")
    candidates = find_candidates(universe, price_data, benchmarks, portfolio_value, add_entry_signal)
    print(f"Found {len(candidates)} raw entry candidate(s) today")

    if candidates:
        ranked, scoring_params = score_candidates(candidates)
        shortlist, pyramid_candidates, blocked = select_shortlist(ranked, portfolio_state, portfolio_value)
        if shortlist:
            portfolio_state = confirm_and_record(shortlist, portfolio_state, scenario, as_of_date, trade_log_entries)
        if pyramid_candidates:
            portfolio_state = confirm_and_pyramid(pyramid_candidates, portfolio_state, scenario, as_of_date,
                                                   trade_log_entries)
        rotation = evaluate_rotation(blocked, portfolio_state, price_data, benchmarks, scoring_params, trading_days_held)
        if rotation:
            portfolio_state = confirm_and_execute_rotation(rotation, portfolio_state, scenario, as_of_date,
                                                            trade_log_entries)
    else:
        print("No candidates today.")

    print("\nCommit today's transactions to the saved portfolio state? (y/n):")
    choice = input("> ").strip().lower()
    if choice == "y":
        save_portfolio(portfolio_state, scenario)
        log_daily_snapshot(portfolio_state, scenario, as_of=as_of_date, price_data=price_data)
        for entry in trade_log_entries:
            log_trade(scenario, entry["date"], entry["ticker"], entry["action"], entry["shares"],
                       entry["price"], entry["reason"], entry["shares_after"])

        vault_lines = []
        if exit_candidates:
            vault_lines.append("## Exits")
            for e in exit_candidates:
                vault_lines.append(f"- **{e['ticker']}**: {e['reason']} at {e['exit_price']} "
                                    f"({e['shares']} shares, proceeds ~{e['proceeds']})")
        if shortlist:
            vault_lines.append("## New entries")
            for c in shortlist:
                vault_lines.append(f"- **{c['ticker']}** ({c['sector']}, {c['track']}): "
                                    f"score={c['score']:.2f}, bought {c['shares']} shares @ {c['close']} "
                                    f"(stop {c['stop_price']})")
        if pyramid_candidates:
            vault_lines.append("## Pyramid adds (existing positions, fresh re-confirmed signal)")
            for c in pyramid_candidates:
                vault_lines.append(f"- **{c['ticker']}** ({c['sector']}, {c['track']}): "
                                    f"score={c['score']:.2f}, added {c['shares']} shares @ {c['close']} "
                                    f"(new stop {c['stop_price']})")
        if rotation:
            vault_lines.append("## Rotation")
            vault_lines.append(f"- Sold **{rotation['sell']['ticker']}** (score={rotation['sell_score']:.2f}), "
                                f"bought **{rotation['buy']['ticker']}** (score={rotation['buy']['score']:.2f})")
        if not vault_lines:
            vault_lines.append("No transactions today.")

        write_vault_log(scenario, "Profile 1", vault_lines, portfolio_state, price_data=price_data)
        print("Committed -- portfolio state, daily log, and vault note updated.")
    else:
        print("Discarded -- this was a test run, nothing was saved.")