"""
profiles/profile_3/backtester.py

Historical replay of Profile 3's actual live mechanism (sleeves.py ->
sizing.py -> runner.py's trade logic), not a separate reimplementation.
Every cycle reuses the same functions daily/weekly live use calls:
run_sleeves, combine_sleeves, size_portfolio, and runner.py's already-
pure compute_exits/compute_trims/compute_new_buy_candidates/
compute_topup_candidates/allocate_trades. The only things this module
adds are: (1) truncating price/market-return history to each simulated
day so those functions' "last row = now" convention stays real-time
safe, (2) point-in-time fundamentals via core.fundamentals_history
(see that module's docstring for the look-ahead-bias problem it solves
and its own documented limitations), and (3) an in-memory-only
sleeve/regime/portfolio state, never the live on-disk state files.

Deliberately NOT called: reflection.maybe_reflect(). That's an LLM
sanity check meant for a human reviewing a live commit, not a backtest
input -- calling it here would mean a real Anthropic API call per
simulated cycle (slow, costs money, and non-deterministic), none of
which belongs in a reproducible backtest. Every cycle's trades are
auto-executed instead, same "auto-approve everything the rules select"
principle as core/backtester.py (Profile 1's backtester).

Cadence: defaults to DAILY rebalancing, matching runner.py's own cadence
as of 2026-12-10 -- it's now invoked every day from the same launcher as
Profile 1 (core/run_daily.py --profiles 1 3), rather than run by hand
weekly as it originally was. Each of the four sleeves still only
actually rebalances on its own clock (see sleeves.py); what runs daily
is the sizing/trade-diff/commit cycle around them. Pass step="weekly"
for a cheaper, less exhaustive version of the same mechanism -- useful
for a quick sanity check, but no longer the cadence actually in live
use, so treat a weekly run here as indicative, not as the real
validation.

Transaction fees: runner.py's _passes_cost_filter decides whether a
trade is ALLOWED at all; separately, this backtest (like the live
runner, as of 2026-12-10) also actually charges runner.py's own
_estimate_fee(ticker) against cash via core.portfolio's fee= parameter
on every exit/trim/entry/top-up, mirroring exactly what the live code
now does.

Rebalance-event gating for trims/top-ups (added 2026-12-10, mirroring
the identical fix in runner.py -- see that module's docstring for the
full rationale): trims and top-ups of a CONTINUING position are only
computed at all on a cycle where either some sleeve actually rebalanced
this cycle, or sizing's regime-persistence gate just confirmed a real
regime change. On a daily-step backtest this matters a great deal --
without it, size_portfolio's regime-HMM-plus-HRP solution gets refit
and retraded every single simulated day, which is what produced the
2026-12-10 backtest's pathological churn (2343 trims + 773 top-ups
against only 1597 entries and 87 exits over ~3.5 simulated years,
driving CAGR to -10.62% against +12-18% benchmarks almost entirely via
transaction-fee bleed on noise-driven resizing). On a weekly-step
backtest this still applies, but has much less effect in practice: each
weekly cycle already re-evaluates every sleeve's own clock and the
regime-persistence counter from scratch, so a materially stale
cadence's own lower sampling frequency already damps most of the same
noise that daily sampling exposes. Exits and brand-new entries are
untouched by this gating in both cadences, for the same reason given in
runner.py: both are already intrinsically tied to sleeve membership
changes, which only ever occur on a cycle that's already a rebalance
event by this same definition.

Selection-vs-sizing isolation (added 2026-12-11): replay_profile3's
sizing_mode parameter picks between two ways of turning the sleeves'
combined membership into weights. "hrp" (the default, and everything
described above) is the actual live mechanism. "equal_weight" is a
naive control used ONLY to answer a diagnostic question -- after the
2026-12-10 rebalance-event-gating fix brought CAGR from -10.62% to
-0.75% (still well behind the +12.64%/+17.77% benchmarks, though with
a much shallower drawdown), the open question was whether that gap is
the four sleeves not finding good stocks in this window, or the
regime-aware HRP sizing/5% cap diluting stocks they DID find. In
equal_weight mode: no regime model is fit at all, weights are a flat
1/N split across whatever the sleeves currently have combined, a
newly-selected ticker is bought at that split and then NEVER trimmed
or topped up for any reason (not even on a later rebalance event) --
it is only ever sold in full when some sleeve drops it. This isolates
pure stock-selection performance: same sleeves, same membership
timeline, same transaction-cost model, the only difference is zero
risk-managed sizing on top. run_selection_vs_sizing_comparison() runs
both modes against the same loaded data and reports them side by side.

HRP sizing decomposition (added 2026-12-11): once the first comparison
confirmed selection was good (equal_weight top-K: +19.82% CAGR, beating
both benchmarks) and HRP sizing was the drag (+0.19% CAGR on the exact
same picks), the next question is WHICH part of HRP sizing is costing
the ~19.6pp gap -- the hard 5% position cap, or the continuous
risk-parity trimming of winners back toward target, or both. Two more
sizing_mode values isolate each one on its own, holding everything
else (including the other mechanism) at its live setting:
"hrp_no_cap" -- full regime-aware HRP weighting, trims and top-ups
exactly as live, but max_position_weight=1.0 so cap_weights() never
actually clips anything. "hrp_no_trim" -- full regime-aware HRP
weighting AND the 5% cap exactly as live, but a continuing position is
never trimmed down to a lower target (only new entries and top-ups
still happen on a rebalance event) -- i.e. risk-parity still decides
how much NEW capital goes where, it just never sells down a winner
that's already running. run_selection_vs_sizing_comparison() now runs
all four modes ("hrp", "hrp_no_cap", "hrp_no_trim", "equal_weight") by
default and the interpretation print-out attributes the CAGR gap
between each ablation and the live "hrp" run to that one mechanism.

Top-up isolation (added 2026-12-14): after the drift-band fix (above)
only partially recovered the gap to hrp_no_trim, trimming was switched
off entirely in the live code (profiles/profile_3/runner.py's
ENABLE_TRIMMING=False) rather than guessing at another band size -- see
that module's docstring, "Trimming disabled pending a sizing redesign".
With trims gone from the live mechanism, the natural next question is
whether top-ups (which still resize a held position upward on a
rebalance event, using the same potentially-unstable HRP weight vector)
carry the same problem. sizing_mode="hrp_entry_only" tests this: HRP
still decides a NEW position's size at entry, but no held position is
ever resized afterward, trim or top-up -- only new entries and full
exits occur. Comparing "hrp_no_trim" (top-ups still on) against
"hrp_entry_only" (top-ups off too) isolates top-ups' own contribution,
the same way "hrp_no_trim" isolated trims' contribution against live
"hrp".

Known emergent behavior, not something special-cased here:
combine_sleeves() just sums whatever each sleeve currently holds, and a
sleeve whose factor scores are all-NaN (no qualifying point-in-time
fundamentals yet) naturally contributes nothing. So early in a long
backtest window, the simulated portfolio is effectively momentum+low_vol
only, and "gains" the value/quality sleeves once enough statement
history exists. For a genuine all-four-sleeves test, choose start_date
no earlier than roughly (today - 4 years + a few months' margin for the
reporting lag) -- see core.fundamentals_history's own documented depth
limitation.
"""

import datetime
import statistics

import pandas as pd

from core.price_cache import get_price_history, get_benchmark_history
from core.daily_runner import load_latest_universe, BENCHMARKS
from core.portfolio import (
    held_tickers, add_position, remove_position, resize_position, current_value,
)
from core.fundamentals_history import get_statement_history_cached, build_fundamentals_by_ticker_asof
from core.backtester import _max_drawdown, _cagr, BENCHMARK_TOTAL_RETURN

from profiles.profile_3.sleeves import run_sleeves, combine_sleeves, _default_sleeve_state
from profiles.profile_3.sizing import size_portfolio, _default_regime_state, MAX_POSITION_WEIGHT
from profiles.profile_3.runner import (
    _blended_market_returns, _estimate_fee,
    compute_exits, compute_trims, compute_new_buy_candidates, compute_topup_candidates,
    allocate_trades, CASH_RESERVE_PCT,
)

WARMUP_BUFFER_DAYS = 400  # same convention as core.backtester.WARMUP_BUFFER_DAYS


def _equal_weights(combined_membership: dict, top_n: int = None) -> dict:
    """1/K split across the top-K tickers in combined_membership, ranked
    by combine_sleeves()'s own naive within-sleeve weight (the one piece
    of cross-sleeve conviction ranking available pre-sizing). K defaults
    to round(1 / MAX_POSITION_WEIGHT) -- i.e. the same ~20-name effective
    concentration that HRP's cap_weights() backstop produces on the
    "hrp" side. This match matters: a flat-EUR transaction fee makes a
    trade's economic viability a function of position size, not just
    stock-picking quality (see _passes_cost_filter / MIN_TRADE_VALUE /
    MAX_FEE_RATIO in runner.py). Spreading 25,000 EUR 1/N across the
    FULL combined membership (often 100+ names across four sleeves and
    two tracks) pushes most individual trade values below that
    threshold, so _passes_cost_filter silently rejects nearly every
    candidate all backtest long -- that produced the 2026-12-11 result
    of 0 entries/0 exits/flat 25,000.00 for the entire 3.8-year window,
    which was NOT "no selection edge", it was "never traded at all".
    Restricting equal_weight to the same position COUNT HRP actually
    funds keeps trade sizes comparable, so the comparison isolates
    selection quality rather than conflating it with cost-filter
    starvation."""
    if top_n is None:
        top_n = max(1, round(1.0 / MAX_POSITION_WEIGHT))
    ranked = sorted(combined_membership.items(), key=lambda kv: kv[1], reverse=True)
    top_tickers = [t for t, _ in ranked[:top_n]]
    if not top_tickers:
        return {}
    w = 1.0 / len(top_tickers)
    return {t: w for t in top_tickers}


# ---------------------------------------------------------------------
# Data loading (expensive -- run once)
# ---------------------------------------------------------------------

def load_profile3_backtest_data(end_date: datetime.date, backfill_days: int) -> dict:
    """Loads cached price history (use_cache_only=True -- same
    convention as core.backtester.py's Profile 1 loader; this must
    already be populated by prior live/daily runs, no network calls for
    price data here), the blended market return series, each ticker's
    point-in-time statement history (core.fundamentals_history), and
    the dividend-reinvested total-return benchmarks used for comparison.
    """
    universe = load_latest_universe()
    sectors = universe.get("sectors", {})
    all_tickers = sorted(set(universe["europe"] + universe["global"]))

    print(f"Profile 3 backtester: loading {backfill_days} days of cached price history "
          f"(use_cache_only -- must already be populated by live runs)...")
    price_data = get_price_history(all_tickers, full_backfill_days=backfill_days, use_cache_only=True)
    benchmarks = get_benchmark_history(BENCHMARKS, full_backfill_days=backfill_days, use_cache_only=True)
    market_returns = _blended_market_returns(benchmarks)
    total_return_history = get_price_history(
        list(BENCHMARK_TOTAL_RETURN.values()), full_backfill_days=backfill_days, use_cache_only=True,
    )

    print("Fetching/caching point-in-time statement history for the universe "
          "(annual statements; network calls only for tickers not already cached)...")
    statement_history = get_statement_history_cached(all_tickers, as_of_date=end_date.isoformat())

    return {
        "sectors": sectors,
        "price_data": price_data,
        "market_returns": market_returns,
        "statement_history": statement_history,
        "total_return_history": total_return_history,
        "calendar": benchmarks["global"].index,
    }


# ---------------------------------------------------------------------
# Rebalance-date selection
# ---------------------------------------------------------------------

def _rebalance_dates(calendar, start_date, end_date, step="weekly"):
    """Trading dates within [start_date, end_date] at which the backtest
    actually runs the full sleeve/sizing/trade cycle. See module
    docstring for why "weekly" is the default.
    """
    calendar = calendar[(calendar.date >= start_date) & (calendar.date <= end_date)]
    if step == "daily":
        return calendar
    if step != "weekly":
        raise ValueError(f"Unknown step: {step!r} (expected 'daily' or 'weekly')")

    dates = []
    seen_weeks = set()
    for date in calendar:
        week_key = (date.isocalendar().year, date.isocalendar().week)
        if week_key not in seen_weeks:
            seen_weeks.add(week_key)
            dates.append(date)
    return pd.DatetimeIndex(dates)


# ---------------------------------------------------------------------
# Replay (cheap-ish -- call multiple times against the same loaded data)
# ---------------------------------------------------------------------

def replay_profile3(data: dict, start_date: datetime.date, end_date: datetime.date,
                     initial_cash: float = 25000.0, step: str = "daily",
                     max_position_weight: float = MAX_POSITION_WEIGHT,
                     cash_reserve_pct: float = CASH_RESERVE_PCT,
                     sizing_mode: str = "hrp",
                     verbose: bool = False) -> dict:
    valid_sizing_modes = ("hrp", "hrp_no_cap", "hrp_no_trim", "hrp_entry_only", "equal_weight")
    if sizing_mode not in valid_sizing_modes:
        raise ValueError(f"Unknown sizing_mode: {sizing_mode!r} (expected one of {valid_sizing_modes})")
    full_price_data = data["price_data"]
    full_market_returns = data["market_returns"]
    sectors = data["sectors"]
    statement_history = data["statement_history"]

    calendar = _rebalance_dates(data["calendar"], start_date, end_date, step=step)

    sleeve_state = _default_sleeve_state()
    regime_state = _default_regime_state()
    portfolio_state = {"cash": initial_cash, "positions": []}

    equity_curve = []
    trade_log = []

    for date in calendar:
        as_of_date = date.date().isoformat()
        as_of_ts = pd.Timestamp(date)

        price_data = {t: df[df.index <= as_of_ts] for t, df in full_price_data.items()
                      if df is not None and len(df) > 0}
        market_returns = full_market_returns[full_market_returns.index <= as_of_ts]

        fundamentals_by_ticker = build_fundamentals_by_ticker_asof(
            statement_history, as_of_date, price_data,
        )

        sleeve_state, sleeve_diagnostics = run_sleeves(
            fundamentals_by_ticker, price_data, market_returns, as_of_date, state=sleeve_state,
        )
        combined = combine_sleeves(sleeve_state)

        if not combined:
            mtm = current_value(portfolio_state, price_data)
            equity_curve.append({"date": date.date(), "value": portfolio_state["cash"] + mtm,
                                  "cash": portfolio_state["cash"], "invested": mtm,
                                  "num_positions": len(portfolio_state["positions"])})
            continue

        if sizing_mode in ("hrp", "hrp_no_cap", "hrp_no_trim", "hrp_entry_only"):
            # hrp_no_cap isolates the 5%-cap backstop's own effect: full
            # regime-aware HRP weighting, continuous trim/top-up exactly
            # as live, but cap_weights() never has anything to clip
            # (max_position_weight=1.0 -- see module docstring's
            # "HRP sizing decomposition").
            effective_cap = 1.0 if sizing_mode == "hrp_no_cap" else max_position_weight
            weights, regime_state, sizing_diagnostics = size_portfolio(
                combined, price_data, regime_state=regime_state, as_of_date=as_of_date,
                max_position_weight=effective_cap,
            )
            weights = pd.Series(weights, dtype=float)

            # ---- Rebalance-event gating for trims/top-ups (added 2026-12-10) ----
            # See module docstring. Entries/exits are untouched -- both only
            # ever arise on a cycle where some sleeve's own clock just fired
            # anyway, which already makes that cycle a rebalance event.
            sleeve_rebalanced_this_cycle = any(diag["rebalanced"] for diag in sleeve_diagnostics.values())
            regime_changed_this_cycle = bool(sizing_diagnostics.get("regime_changed_confirmed", False))
            rebalance_event = sleeve_rebalanced_this_cycle or regime_changed_this_cycle
            # hrp_no_trim isolates continuous trimming's own effect: full
            # regime-aware HRP weighting AND the 5% cap exactly as live,
            # but a winner is never sold down to its new (lower) target --
            # only new entries and top-ups still happen on a rebalance
            # event, same priority/cash-reserve logic as live.
            # hrp_entry_only (added 2026-12-14) goes one step further: HRP
            # still decides a new position's INITIAL size at entry, but a
            # held position is never resized at all afterward -- neither
            # trimmed down nor topped up. This isolates whether top-ups
            # carry the same day-to-day weight instability trims did (see
            # module docstring's "Top-up isolation"), separate from the
            # already-confirmed "trimming disabled" live decision
            # (profiles/profile_3/runner.py's ENABLE_TRIMMING=False).
            trims_allowed = (sizing_mode not in ("hrp_no_trim", "hrp_entry_only")) and rebalance_event
            topups_allowed = (sizing_mode != "hrp_entry_only") and rebalance_event
        else:  # equal_weight -- see module docstring's "Selection-vs-sizing isolation"
            weights = pd.Series(_equal_weights(combined), dtype=float)
            trims_allowed = False
            topups_allowed = False

        portfolio_value = portfolio_state["cash"] + current_value(portfolio_state, price_data)
        positions_by_ticker = {p["ticker"]: p for p in portfolio_state["positions"]}
        target_tickers = set(weights.index)
        held = held_tickers(portfolio_state)

        exits, _ = compute_exits(held, target_tickers, positions_by_ticker, price_data)
        if trims_allowed:
            trims, _ = compute_trims(held, target_tickers, weights, price_data, positions_by_ticker, portfolio_value)
        else:
            trims = []
        new_candidates, _ = compute_new_buy_candidates(
            target_tickers, held, weights, sectors, price_data, portfolio_value,
        )
        if topups_allowed:
            topup_candidates, _ = compute_topup_candidates(
                held, target_tickers, weights, price_data, positions_by_ticker, portfolio_value,
            )
        else:
            topup_candidates = []

        for e in exits:
            fee = _estimate_fee(e["ticker"])
            cost_basis = positions_by_ticker[e["ticker"]].get("entry_price", e["exit_price"]) * e["shares"]
            remove_position(portfolio_state, e["ticker"], e["exit_price"], fee=fee)
            trade_log.append({"date": date.date(), "ticker": e["ticker"], "action": "exit",
                               "price": e["exit_price"], "shares": e["shares"],
                               "proceeds": e["proceeds"], "pnl": e["proceeds"] - fee - cost_basis})

        for t in trims:
            fee = _estimate_fee(t["ticker"])
            avg_cost = positions_by_ticker[t["ticker"]].get("entry_price", t["price"])
            resize_position(portfolio_state, t["ticker"], t["target_shares"], t["price"], fee=fee)
            trade_log.append({"date": date.date(), "ticker": t["ticker"], "action": "trim",
                               "price": t["price"], "shares": t["shares_sold"],
                               "proceeds": t["proceeds"], "pnl": t["proceeds"] - fee - avg_cost * t["shares_sold"]})

        combined_candidates = sorted(new_candidates + topup_candidates, key=lambda c: c["weight"], reverse=True)
        to_execute, _ = allocate_trades(combined_candidates, portfolio_value, portfolio_state["cash"], cash_reserve_pct)

        for c in to_execute:
            fee = _estimate_fee(c["ticker"])
            if c["kind"] == "new":
                add_position(portfolio_state, ticker=c["ticker"], sector=c["sector"],
                             entry_date=as_of_date, entry_price=c["price"], shares=c["shares"], fee=fee)
                trade_log.append({"date": date.date(), "ticker": c["ticker"], "action": "entry",
                                   "price": c["price"], "shares": c["shares"], "cost": c["cost"] + fee})
            else:
                resize_position(portfolio_state, c["ticker"], c["target_shares"], c["price"], fee=fee)
                trade_log.append({"date": date.date(), "ticker": c["ticker"], "action": "add",
                                   "price": c["price"], "shares": c["shares"], "cost": c["cost"] + fee})

        if verbose:
            mtm_now = current_value(portfolio_state, price_data)
            print(f"{as_of_date}: {len(exits)} exit(s), {len(trims)} trim(s), "
                  f"{len(to_execute)} buy/topup(s), value={portfolio_state['cash'] + mtm_now:.2f}")

        mtm = current_value(portfolio_state, price_data)
        equity_curve.append({"date": date.date(), "value": portfolio_state["cash"] + mtm,
                              "cash": portfolio_state["cash"], "invested": mtm,
                              "num_positions": len(portfolio_state["positions"])})

    return {
        "equity_curve": equity_curve,
        "trade_log": trade_log,
        "final_state": portfolio_state,
        "total_return_history": data["total_return_history"],
        "start_date": start_date,
        "end_date": end_date,
        "initial_cash": initial_cash,
        "step": step,
        "sizing_mode": sizing_mode,
    }


def run_backtest_profile3(start_date: datetime.date, end_date: datetime.date, **kwargs) -> dict:
    """Standalone single run -- loads data and replays in one call. For
    repeated runs, call load_profile3_backtest_data() once and
    replay_profile3() many times instead."""
    backfill_days = (datetime.date.today() - start_date).days + WARMUP_BUFFER_DAYS
    data = load_profile3_backtest_data(datetime.date.today(), backfill_days)
    return replay_profile3(data, start_date, end_date, **kwargs)


# ---------------------------------------------------------------------
# Performance metrics
#
# _max_drawdown/_cagr are reused as-is from core.backtester (both are
# periodicity-agnostic). Sharpe is NOT reused from there -- that
# version assumes daily returns (sqrt(252) annualization), which would
# silently overstate Sharpe by roughly 2.2x against this module's
# default weekly equity curve.
# ---------------------------------------------------------------------

def _periods_per_year(step: str) -> int:
    return 252 if step == "daily" else 52


def _sharpe_profile3(period_returns: list, periods_per_year: int) -> float:
    if len(period_returns) < 2:
        return 0.0
    mean = statistics.mean(period_returns)
    std = statistics.pstdev(period_returns)
    if std == 0:
        return 0.0
    return (mean / std) * (periods_per_year ** 0.5)


def _curve_summary_profile3(values: list, start_date, end_date, periods_per_year: int) -> dict:
    if len(values) < 2:
        return {"cagr": 0.0, "max_drawdown": 0.0, "sharpe": 0.0, "final_value": values[-1] if values else 0.0}
    years = (end_date - start_date).days / 365.25
    period_returns = [(values[i] / values[i - 1]) - 1 for i in range(1, len(values))]
    return {
        "cagr": _cagr(values[0], values[-1], years),
        "max_drawdown": _max_drawdown(values),
        "sharpe": _sharpe_profile3(period_returns, periods_per_year),
        "final_value": values[-1],
    }


def summarize_profile3(result: dict) -> dict:
    curve = result["equity_curve"]
    values = [p["value"] for p in curve]
    periods_per_year = _periods_per_year(result["step"])

    strategy = _curve_summary_profile3(values, result["start_date"], result["end_date"], periods_per_year)

    trade_log = result["trade_log"]
    strategy["num_entries"] = sum(1 for t in trade_log if t["action"] == "entry")
    strategy["num_exits"] = sum(1 for t in trade_log if t["action"] == "exit")
    strategy["num_trims"] = sum(1 for t in trade_log if t["action"] == "trim")
    strategy["num_topups"] = sum(1 for t in trade_log if t["action"] == "add")
    realized = [t["pnl"] for t in trade_log if t["action"] in ("exit", "trim")]
    strategy["realized_pnl_total"] = sum(realized) if realized else 0.0
    strategy["realized_win_rate"] = (sum(1 for p in realized if p > 0) / len(realized)) if realized else 0.0

    benchmarks = {}
    for track, ticker in BENCHMARK_TOTAL_RETURN.items():
        df = result["total_return_history"].get(ticker)
        if df is None:
            continue
        sliced = df.loc[(df.index.date >= result["start_date"]) & (df.index.date <= result["end_date"])]
        if sliced.empty:
            continue
        shares = result["initial_cash"] / sliced["Close"].iloc[0]
        bench_values = (shares * sliced["Close"]).tolist()
        # Benchmark comparison stays daily regardless of the strategy's
        # own step -- it's a separate, fully-known price series, so
        # there's no reason to throw away its real daily resolution.
        benchmarks[f"{track} ({ticker}, total return)"] = _curve_summary_profile3(
            bench_values, result["start_date"], result["end_date"], periods_per_year=252,
        )

    return {"strategy": strategy, "benchmarks": benchmarks}


def print_report_profile3(summary: dict, label: str = "Profile 3 Strategy") -> None:
    s = summary["strategy"]
    print(f"\n=== {label} ===")
    print(f"  CAGR: {s['cagr']*100:.2f}%  |  Max drawdown: {s['max_drawdown']*100:.2f}%  |  Sharpe: {s['sharpe']:.2f}")
    print(f"  Final value: {s['final_value']:.2f}")
    print(f"  Entries: {s['num_entries']}  |  Exits: {s['num_exits']}  |  "
          f"Trims: {s['num_trims']}  |  Top-ups: {s['num_topups']}")
    print(f"  Realized P&L (exits+trims): {s['realized_pnl_total']:.2f}  |  "
          f"Realized win rate: {s['realized_win_rate']*100:.1f}%")
    for name, b in summary["benchmarks"].items():
        print(f"\n=== Benchmark: {name} ===")
        print(f"  CAGR: {b['cagr']*100:.2f}%  |  Max drawdown: {b['max_drawdown']*100:.2f}%  |  Sharpe: {b['sharpe']:.2f}")
        print(f"  Final value: {b['final_value']:.2f}")


# ---------------------------------------------------------------------
# Selection-vs-sizing comparison (added 2026-12-11) -- see module
# docstring's "Selection-vs-sizing isolation" for the question this
# answers. Loads the (expensive) price/fundamentals data once and runs
# both sizing_mode variants against it, since they only differ in how
# weights are computed from the same sleeve membership timeline.
# ---------------------------------------------------------------------

SIZING_MODE_LABELS = {
    "hrp": "Profile 3 -- HRP sizing, capped, continuously trimmed (old live mechanism, pre-2026-12-14)",
    "hrp_no_cap": "Profile 3 -- HRP sizing, UNCAPPED, continuously trimmed (isolates the 5% cap)",
    "hrp_no_trim": "Profile 3 -- HRP sizing, capped, NEVER trims winners (isolates continuous trimming)",
    "hrp_entry_only": "Profile 3 -- HRP sizes entries only, never trims or tops up (isolates top-ups; current live mechanism as of 2026-12-14)",
    "equal_weight": "Profile 3 -- equal-weight top-K, never resized (selection-only control)",
}


def run_selection_vs_sizing_comparison(start_date: datetime.date, end_date: datetime.date,
                                        data: dict = None, modes: tuple = None, **kwargs) -> dict:
    """Runs replay_profile3 once per sizing_mode in `modes` (default: all
    four -- see module docstring's "HRP sizing decomposition" and
    "Selection-vs-sizing isolation") against the same loaded data and
    returns a summary per mode. Pass an already-loaded `data` dict (from
    load_profile3_backtest_data) to avoid reloading; otherwise it's
    loaded once here. kwargs are passed through to every replay_profile3
    call (step, initial_cash, etc. -- not sizing_mode, which this
    function controls)."""
    if modes is None:
        modes = ("hrp", "hrp_no_cap", "hrp_no_trim", "equal_weight")
    if data is None:
        backfill_days = (datetime.date.today() - start_date).days + WARMUP_BUFFER_DAYS
        data = load_profile3_backtest_data(datetime.date.today(), backfill_days)

    kwargs.pop("sizing_mode", None)

    summaries = {}
    for mode in modes:
        print(f"\n--- Running sizing_mode={mode!r} ---")
        result = replay_profile3(data, start_date, end_date, sizing_mode=mode, **kwargs)
        summaries[mode] = summarize_profile3(result)

    return summaries


def print_selection_vs_sizing_comparison(comparison: dict) -> None:
    for mode, summary in comparison.items():
        print_report_profile3(summary, label=SIZING_MODE_LABELS.get(mode, f"Profile 3 -- sizing_mode={mode}"))

    print("\n=== Interpretation ===")
    cagrs = {mode: s["strategy"]["cagr"] for mode, s in comparison.items()}
    entries = {mode: s["strategy"]["num_entries"] for mode, s in comparison.items()}

    for mode, n in entries.items():
        if n == 0:
            print(f"  sizing_mode={mode!r} made ZERO entries -- its comparison is void, not a result "
                  "(every candidate trade was rejected by the transaction-cost filter before any "
                  "sizing/selection difference could show up). Do not read its 0.00% as a real number.")

    if "hrp" in cagrs and "equal_weight" in cagrs and entries.get("equal_weight", 0) > 0:
        print(f"  HRP (live) CAGR: {cagrs['hrp']*100:.2f}%  |  Equal-weight selection-only CAGR: "
              f"{cagrs['equal_weight']*100:.2f}%")
        if cagrs["equal_weight"] > cagrs["hrp"]:
            print("  Equal-weight beats HRP sizing -- the sleeves are finding selections with real edge; "
                  "the sizing layer is what's diluting it.")

    if "hrp_no_cap" in cagrs and entries.get("hrp_no_cap", 0) > 0:
        cap_effect = cagrs["hrp_no_cap"] - cagrs.get("hrp", 0.0)
        print(f"  Removing the 5% cap alone (hrp vs hrp_no_cap): {cap_effect*100:+.2f}pp CAGR. "
              + ("The cap is costing real return -- winners are being capped before they can compound."
                 if cap_effect > 0.01 else
                 "The cap isn't the main story -- removing it barely moves CAGR."))

    if "hrp_no_trim" in cagrs and entries.get("hrp_no_trim", 0) > 0:
        trim_effect = cagrs["hrp_no_trim"] - cagrs.get("hrp", 0.0)
        print(f"  Never trimming winners alone (hrp vs hrp_no_trim): {trim_effect*100:+.2f}pp CAGR. "
              + ("Continuous risk-parity trimming is the dominant drag -- it's selling winners before "
                 "they can compound, which directly fights the momentum sleeves' edge."
                 if trim_effect > 0.01 else
                 "Trimming isn't the main story -- removing it barely moves CAGR."))

    if all(m in cagrs and entries.get(m, 0) > 0 for m in ("hrp", "hrp_no_cap", "hrp_no_trim", "equal_weight")):
        cap_effect = cagrs["hrp_no_cap"] - cagrs["hrp"]
        trim_effect = cagrs["hrp_no_trim"] - cagrs["hrp"]
        if cap_effect > trim_effect:
            print("  Net: the 5% position cap is the bigger single contributor to the gap vs. continuous "
                  "trimming -- worth revisiting the cap (or making it regime/conviction-dependent) before "
                  "touching the trim-trigger logic.")
        else:
            print("  Net: continuous risk-parity trimming is the bigger single contributor to the gap vs. "
                  "the 5% cap -- worth revisiting how aggressively (or how often) a winning position gets "
                  "resized down before touching the cap itself.")


def _parse_args():
    import argparse
    parser = argparse.ArgumentParser(
        description="Profile 3 backtest -- selection-vs-sizing decomposition. "
                     "Each sizing_mode is a full backtest over the window (the expensive part); "
                     "running all of them back to back can take hours, so pass --modes to run only "
                     "the one(s) you need, and --step weekly for a much cheaper (if less exhaustive) "
                     "pass -- see module docstring for why daily is the default/live cadence."
    )
    parser.add_argument(
        "--modes", nargs="+",
        choices=("hrp", "hrp_no_cap", "hrp_no_trim", "hrp_entry_only", "equal_weight"),
        default=None,
        help="Which sizing_mode(s) to run. Space-separated, e.g. '--modes hrp_entry_only'. "
             "Omit to run the default four (hrp/hrp_no_cap/hrp_no_trim/equal_weight -- slow).",
    )
    parser.add_argument(
        "--step", choices=("daily", "weekly"), default="daily",
        help="Rebalance-date cadence for the backtest itself (not sleeve/sizing internals). "
             "Default: daily, matching live cadence. weekly is much cheaper and useful for "
             "quickly sanity-checking whether an effect is cadence-dependent.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    end = datetime.date.today()
    # ~4 years back, leaving a margin so most of the window has all four
    # sleeves active rather than phasing value/quality in gradually --
    # see module docstring's "known emergent behavior" note.
    start = end - datetime.timedelta(days=365 * 4 - 120)
    backfill_days = (end - start).days + WARMUP_BUFFER_DAYS

    data = load_profile3_backtest_data(end, backfill_days)
    modes = tuple(args.modes) if args.modes else None
    comparison = run_selection_vs_sizing_comparison(
        start, end, data=data, modes=modes, step=args.step, verbose=True,
    )
    print_selection_vs_sizing_comparison(comparison)