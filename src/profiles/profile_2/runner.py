"""
profiles/profile_2_runner.py

Weekly entrypoint for Profile 2 (Buffett): screens the full universe for
free, force-includes any currently-held Profile 2 positions (so exits
aren't missed even if they wouldn't be newly flagged), runs the paid
persona evaluation on that combined set -- giving held tickers their
actual position context (shares, entry price/date, current price,
unrealized %) so the model makes a real position-management decision
rather than reasoning as if it owns nothing -- and applies BUY/ADD/
TRIM/SELL decisions sized mechanically from the persona's own stated
confidence. Ends with the same single commit/discard gate
daily_runner.py uses.

Takes its own --scenario (e.g. profile2_fresh, profile2_holdings) via
core/portfolio.py -- these must never collide with Profile 1's
scenario_1/scenario_2 names.

On a committed run, also logs a daily snapshot (core.daily_runner.
log_daily_snapshot) and a dated vault note with every evaluated
ticker's full reasoning (core.vault_log.write_vault_log) -- never
written on a discarded test run.

Position-management decisions (2026-12-07): a held ticker can get ADD,
HOLD, TRIM, or SELL (profiles/profile_2/strategy.py's build_user_prompt
asks for this). The model only picks direction + confidence; how much
an ADD/TRIM actually moves share count is entirely mechanical here, the
same philosophy BUY sizing already used:

- SELL and TRIM always execute unconditionally once triggered (never
  cash-gated -- shrinking/closing a position can't make cash go
  negative), same as every other profile's exits/trims. Low confidence
  is treated as a no-op for both, same existing convention as SELL.
- TRIM's target size is read off TRIM_TARGET_FRACTION by confidence --
  high conviction erosion cuts deeper (down to ~50% of current shares),
  medium cuts lighter (~75%) -- grounded in the persona's own margin-
  of-safety principle (the trim reflects how much that protective
  discount has narrowed, not a price-based stop).
- ADD competes for the SAME limited cash pool as brand-new BUY
  candidates (confidence-weighted, same as today), but is capped by
  remaining room under MAX_POSITION_PCT of the position's TOTAL size
  (not the full cap again on top of what's already held), and is
  explicitly exempt from the MAX_POSITIONS position-count cap -- adding
  to an existing name never opens a new slot, so it should never be
  blocked by how many *other* positions are already open.

Every executed trade (SELL, TRIM, BUY, ADD) is collected into
trade_log_entries as it's applied to portfolio_state, then -- ONLY if
the cycle is committed -- written out via core.trade_log.log_trade
inside the same `if choice == "y":` block that saves everything else.
A discarded run must leave no trace, same as save_portfolio/
log_daily_snapshot/the vault note, so nothing calls log_trade directly
at the point a trade is computed.

Transaction fees (added 2026-12-10): every executed trade now also
charges core.daily_runner's commission_for/fx_fee_for fee model against
cash, via core.portfolio's fee= parameter -- previously this file never
charged a fee at all (no cost filter either, unlike Profile 1/3). Since
this runner never stored a "track" (europe/global) field on positions
it opened (unlike Profile 1/3), there's nothing reliable to read off an
existing held position for this -- _track_for() below derives it fresh
each run from the current universe's europe list instead, which works
for old and new positions alike. New BUY entries now also store
track=... on the position going forward, for consistency with the
other profiles, though nothing here depends on that being present.
Fixed going forward only -- past committed state/logs are untouched.
"""

import argparse
import datetime
import math
import anthropic

from core.portfolio import (
    load_portfolio, save_portfolio, held_tickers, total_invested,
    position_count, add_position, remove_position, resize_position,
    current_value, unrealized_pnl,
)
from core.price_cache import get_price_history
from core.daily_runner import load_latest_universe, log_daily_snapshot, commission_for, fx_fee_for
from core.vault_log import write_vault_log
from core.trade_log import log_trade
from profiles.profile_2.screener import screen_tickers
from profiles.profile_2.strategy import evaluate_ticker, load_persona

MAX_POSITIONS = 6
CASH_RESERVE_PCT = 0.25
MAX_POSITION_PCT = 0.30  # no single position's TOTAL size may exceed 30% of total portfolio value --
                          # mirrors how Buffett actually builds conviction positions over many purchases
                          # across months/years, never committing most of the capital to one name at once
CONFIDENCE_WEIGHTS = {"high": 2.0, "medium": 1.0, "low": 0.0}

# How much a TRIM cuts current shares, keyed by confidence -- grounded in the
# persona's margin-of-safety principle (how much the protective discount has
# narrowed), not a price-based stop. "low" is never looked up here: a TRIM at
# low confidence is treated as a no-op, same existing convention as SELL.
TRIM_TARGET_FRACTION = {"high": 0.5, "medium": 0.75}


def parse_args():
    parser = argparse.ArgumentParser(description="Run the weekly Profile 2 (Buffett) engine.")
    parser.add_argument("--scenario", default="profile2_fresh",
                         help="Portfolio scenario name -- e.g. profile2_fresh or profile2_holdings. "
                              "Must NOT collide with Profile 1's scenario_1/scenario_2 names.")
    return parser.parse_args()


def _current_price(price_data, ticker):
    """Returns the most recent available closing price for `ticker`.
    Falls back to the last known valid (non-NaN) close -- printing a
    visible warning -- if the most recent row is missing data (e.g. a
    gap-fill miss in the price cache). This matters more here than it
    might look: unlike Profile 1's check_exit (a pure comparison, where
    a stray NaN just silently fails to trigger), this function's result
    is fed straight into SELL proceeds (which would corrupt cash to NaN
    on commit) and into TRIM/ADD/BUY share sizing (int(nan) raises
    ValueError). Raises only if NO valid close exists anywhere in the
    ticker's available history -- a genuinely degenerate case (the
    universe/price cache itself is broken for this ticker), not an
    ordinary gap-fill miss.

    Deliberately raises here rather than returning None the way
    profile_3/runner.py's equivalent does -- every call site in THIS
    file (building position context, SELL, TRIM, BUY, ADD) now catches
    ValueError individually and skips just that one ticker's action for
    the cycle, printing a warning, rather than silently proceeding with
    a fabricated price. Net behavior matches profile_3's "skip
    gracefully, don't crash the whole cycle" resilience -- the
    raise/catch is just how that's wired here, since unlike profile_3's
    callers (which already centrally guarded on `is None`), every call
    site here previously used the return value directly with no guard
    at all, so retrofitting a bare None return would have meant finding
    and fixing every arithmetic use-point blind; a raise that's loud by
    default and explicitly caught at each site is harder to miss."""
    prices = price_data[ticker]
    close = prices["Close"].iloc[-1]
    if math.isnan(close):
        valid = prices[prices["Close"].notna()]
        if valid.empty:
            raise ValueError(f"No valid (non-NaN) close price available for {ticker}")
        close = valid["Close"].iloc[-1]
        print(f"  Warning: {ticker}'s latest close is missing/NaN -- using its last known valid "
              f"close ({close:.2f}) instead")
    return float(close)


def run(scenario):
    client = anthropic.Anthropic()
    persona_text = load_persona()

    as_of_date = datetime.date.today().isoformat()
    trade_log_entries = []  # collected as trades are computed; only written to disk if committed below

    portfolio_state = load_portfolio(scenario)
    held = held_tickers(portfolio_state)
    print(f"Profile 2 portfolio ({scenario}): cash={portfolio_state['cash']:.2f}, "
          f"invested={total_invested(portfolio_state):.2f}, open positions={position_count(portfolio_state)}")

    universe = load_latest_universe()
    all_tickers = list(set(universe["europe"] + universe["global"]))
    sectors = universe.get("sectors", {})
    europe_set = set(universe["europe"])

    def _track_for(ticker):
        """Derived fresh from the current universe rather than read off a
        stored position field -- this runner never stored "track" on
        positions before 2026-12-10 (unlike Profile 1/3), so it works for
        held positions opened before this fix just as well as new ones."""
        return "europe" if ticker in europe_set else "global"

    print("\nScreening universe (zero-token)...")
    flagged = screen_tickers(all_tickers)

    evaluation_set = sorted(set(flagged) | held)
    print(f"\nScreener flagged: {flagged}")
    print(f"Currently held: {sorted(held)}")

    price_data = get_price_history(evaluation_set, min_lookback_days=5)

    market_value_positions = current_value(portfolio_state, price_data)
    print(f"Mark-to-market: positions worth {market_value_positions:.2f} "
          f"(unrealized P&L: {unrealized_pnl(portfolio_state, price_data):+.2f}), "
          f"total portfolio value {portfolio_state['cash'] + market_value_positions:.2f}")

    positions_by_ticker = {p["ticker"]: p for p in portfolio_state["positions"]}

    print(f"Evaluating {len(evaluation_set)} tickers total this cycle (paid step)...\n")

    decisions = {}
    for ticker in evaluation_set:
        holding = None
        if ticker in held:
            position = positions_by_ticker[ticker]
            try:
                current_price = _current_price(price_data, ticker)
            except ValueError as e:
                # No valid close anywhere in this ticker's history -- can't
                # build real position context (shares/entry are known, but
                # current_price/unrealized_pct would be fabricated), and
                # evaluating it with NO position context would make the
                # model reason as if it doesn't hold the ticker at all,
                # which is worse than just skipping it for today. Same
                # "skip this one ticker, don't crash the whole cycle"
                # resilience as daily_runner.py's check_open_positions and
                # profile_3/runner.py's None-guarded callers.
                print(f"  Skipping {ticker} entirely this cycle: {e}")
                continue
            holding = {
                "shares": position["shares"],
                "entry_price": position["entry_price"],
                "entry_date": position["entry_date"],
                "current_price": current_price,
                "unrealized_pct": (current_price - position["entry_price"]) / position["entry_price"] * 100,
            }
        print(f"Evaluating {ticker}...")
        result = evaluate_ticker(ticker, client=client, persona_text=persona_text, holding=holding)
        print(f"  -> {result['decision']} ({result['confidence']}): {result['reasoning'][:100]}")
        decisions[ticker] = result

    # ---- SELLS: full exits, unconditional once triggered, low confidence is a no-op ----
    sells_executed = []
    for ticker in held:
        decision = decisions.get(ticker, {})
        if decision.get("decision") == "SELL" and decision.get("confidence") != "low":
            shares_before = positions_by_ticker[ticker]["shares"]
            try:
                exit_price = _current_price(price_data, ticker)
            except ValueError as e:
                # Can't execute a sale without a real price -- skip for
                # today (the position stays open, re-attempted next
                # cycle) rather than crashing the whole run over one
                # ticker's bad data.
                print(f"  Skipping SELL for {ticker} this cycle: {e}")
                continue
            track = _track_for(ticker)
            fee = commission_for(ticker, track) + fx_fee_for(track, shares_before * exit_price)
            print(f"\nSELL {ticker} ({decision['confidence']} confidence) @ {exit_price:.2f} (fee ~{fee:.2f})")
            remove_position(portfolio_state, ticker, exit_price, fee=fee)
            trade_log_entries.append({
                "date": as_of_date, "ticker": ticker, "action": "exit",
                "shares": shares_before, "price": exit_price,
                "reason": f"SELL ({decision['confidence']} confidence): {decision['reasoning'][:80]}",
                "shares_after": 0,
            })
            sells_executed.append(f"**{ticker}** @ {exit_price:.2f} ({decision['confidence']} confidence)")

    # ---- TRIMS: partial reductions, unconditional once triggered, low confidence is a no-op ----
    trims_executed = []
    for ticker in held:
        decision = decisions.get(ticker, {})
        if decision.get("decision") == "TRIM" and decision.get("confidence") in TRIM_TARGET_FRACTION:
            position = positions_by_ticker[ticker]
            try:
                price = _current_price(price_data, ticker)
            except ValueError as e:
                print(f"  Skipping TRIM for {ticker} this cycle: {e}")
                continue
            current_shares = position["shares"]
            fraction = TRIM_TARGET_FRACTION[decision["confidence"]]
            target_shares = int(current_shares * fraction)
            if target_shares < current_shares:
                track = _track_for(ticker)
                fee = commission_for(ticker, track) + fx_fee_for(track, (current_shares - target_shares) * price)
                print(f"\nTRIM {ticker} ({decision['confidence']} confidence) @ {price:.2f} -- "
                      f"{current_shares} -> {target_shares} shares (fee ~{fee:.2f})")
                resize_position(portfolio_state, ticker, target_shares, price, fee=fee)
                trade_log_entries.append({
                    "date": as_of_date, "ticker": ticker, "action": "trim",
                    "shares": current_shares - target_shares, "price": price,
                    "reason": f"TRIM ({decision['confidence']} confidence): {decision['reasoning'][:80]}",
                    "shares_after": target_shares,
                })
                trims_executed.append(f"**{ticker}** -- {current_shares} -> {target_shares} shares "
                                       f"@ {price:.2f} ({decision['confidence']} confidence)")

    # ---- BUY (new) and ADD (existing) compete for the same limited cash pool ----
    portfolio_value = portfolio_state["cash"] + current_value(portfolio_state, price_data)
    max_position_value = portfolio_value * MAX_POSITION_PCT

    buy_only = []
    for t in evaluation_set:
        if (t in held or decisions.get(t, {}).get("decision") != "BUY"
                or CONFIDENCE_WEIGHTS.get(decisions[t]["confidence"], 0) <= 0):
            continue
        try:
            price = _current_price(price_data, t)
        except ValueError as e:
            # Converted from a list comprehension to a loop specifically so
            # one ticker's missing price can be skipped without losing every
            # other BUY candidate that cycle.
            print(f"  Skipping BUY candidate {t} this cycle: {e}")
            continue
        buy_only.append({"ticker": t, "kind": "buy", "confidence": decisions[t]["confidence"],
                          "weight": CONFIDENCE_WEIGHTS[decisions[t]["confidence"]],
                          "price": price, "cap": max_position_value})
    # Position-count cap only limits NEW positions -- adding to an existing
    # one never opens a new slot, so it must never be gated by this.
    available_slots = MAX_POSITIONS - position_count(portfolio_state)
    buy_only = buy_only[:max(0, available_slots)]

    add_only = []
    for t in held:
        d = decisions.get(t, {})
        if d.get("decision") == "ADD" and CONFIDENCE_WEIGHTS.get(d.get("confidence"), 0) > 0:
            position = positions_by_ticker[t]
            try:
                price = _current_price(price_data, t)
            except ValueError as e:
                print(f"  Skipping ADD for {t} this cycle: {e}")
                continue
            current_position_value = position["shares"] * price
            remaining_room = max(0.0, max_position_value - current_position_value)
            add_only.append({
                "ticker": t, "kind": "add", "confidence": d["confidence"],
                "weight": CONFIDENCE_WEIGHTS[d["confidence"]],
                "price": price, "cap": remaining_room,
            })

    funding_candidates = buy_only + add_only

    buys_executed = []
    adds_executed = []
    if funding_candidates:
        investable_cash = portfolio_state["cash"] * (1 - CASH_RESERVE_PCT)
        total_weight = sum(c["weight"] for c in funding_candidates)
        print(f"\n{len(funding_candidates)} BUY/ADD candidate(s), confidence-weighted "
              f"(each capped at {MAX_POSITION_PCT:.0%} of portfolio for the position's total size):")
        for c in funding_candidates:
            allocation = investable_cash * (c["weight"] / total_weight)
            if allocation > c["cap"]:
                print(f"  capping {c['ticker']} ({c['kind']}) allocation from EUR {allocation:.2f} "
                      f"to EUR {c['cap']:.2f} (position cap)")
                allocation = c["cap"]
            price = c["price"]
            shares = int(allocation // price) if price else 0
            if shares < 1:
                print(f"  SKIP {c['ticker']} ({c['kind']}) -- allocation EUR {allocation:.2f} "
                      f"too small for one share @ {price:.2f}")
                continue
            track = _track_for(c["ticker"])
            fee = commission_for(c["ticker"], track) + fx_fee_for(track, shares * price)
            if c["kind"] == "buy":
                sector = sectors.get(c["ticker"], "Unknown")
                print(f"  BUY {c['ticker']} ({c['confidence']} confidence) -- "
                      f"{shares} shares @ {price:.2f} = EUR {shares * price:.2f} (fee ~{fee:.2f})")
                add_position(portfolio_state, c["ticker"], sector, as_of_date, price, shares,
                             track=track, fee=fee)
                trade_log_entries.append({
                    "date": as_of_date, "ticker": c["ticker"], "action": "entry",
                    "shares": shares, "price": price,
                    "reason": f"BUY ({c['confidence']} confidence)", "shares_after": shares,
                })
                buys_executed.append(f"**{c['ticker']}** -- {shares} shares @ {price:.2f} "
                                      f"({c['confidence']} confidence)")
            else:  # add
                position = positions_by_ticker[c["ticker"]]
                new_target = position["shares"] + shares
                print(f"  ADD {c['ticker']} ({c['confidence']} confidence) -- "
                      f"+{shares} shares @ {price:.2f} = EUR {shares * price:.2f} "
                      f"(now {new_target} shares, fee ~{fee:.2f})")
                resize_position(portfolio_state, c["ticker"], new_target, price, fee=fee)
                trade_log_entries.append({
                    "date": as_of_date, "ticker": c["ticker"], "action": "add",
                    "shares": shares, "price": price,
                    "reason": f"ADD ({c['confidence']} confidence)", "shares_after": new_target,
                })
                adds_executed.append(f"**{c['ticker']}** -- +{shares} shares @ {price:.2f} "
                                      f"(now {new_target} shares, {c['confidence']} confidence)")
    else:
        print("\nNo BUY/ADD candidates this cycle (none above low confidence, "
              "or none fit the available slots/position cap).")

    print("\nCommit this cycle's transactions to the saved portfolio state? (y/n):")
    choice = input("> ").strip().lower()
    if choice == "y":
        save_portfolio(portfolio_state, scenario)
        log_daily_snapshot(portfolio_state, scenario, as_of=as_of_date, price_data=price_data)
        for entry in trade_log_entries:
            log_trade(scenario, entry["date"], entry["ticker"], entry["action"], entry["shares"],
                       entry["price"], entry["reason"], entry["shares_after"])

        vault_lines = ["## Decisions"]
        for ticker in evaluation_set:
            d = decisions[ticker]
            vault_lines.append(f"### {ticker} -- {d['decision']} ({d['confidence']})")
            vault_lines.append(d["reasoning"])
            vault_lines.append("")

        vault_lines.append("## Actions taken")
        if sells_executed:
            vault_lines.append("**Sold (full exit):**")
            for line in sells_executed:
                vault_lines.append(f"- {line}")
        if trims_executed:
            vault_lines.append("**Trimmed:**")
            for line in trims_executed:
                vault_lines.append(f"- {line}")
        if buys_executed:
            vault_lines.append("**Bought (new):**")
            for line in buys_executed:
                vault_lines.append(f"- {line}")
        if adds_executed:
            vault_lines.append("**Added to:**")
            for line in adds_executed:
                vault_lines.append(f"- {line}")
        if not sells_executed and not trims_executed and not buys_executed and not adds_executed:
            vault_lines.append("No transactions this cycle.")

        write_vault_log(scenario, "Profile 2 (Buffett)", vault_lines, portfolio_state, price_data=price_data)
        print("Committed -- portfolio state, daily log, and vault note updated.")
    else:
        print("Discarded -- this was a test run, nothing was saved.")


if __name__ == "__main__":
    args = parse_args()
    run(args.scenario)