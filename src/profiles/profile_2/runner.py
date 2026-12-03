"""
profiles/profile_2_runner.py

Weekly entrypoint for Profile 2 (Buffett): screens the full universe for
free, force-includes any currently-held Profile 2 positions (so exits
aren't missed even if they wouldn't be newly flagged), runs the paid
persona evaluation on that combined set -- giving held tickers their
actual position context (shares, entry price/date, current price,
unrealized %) so the model makes a real exit decision rather than
reasoning as if it owns nothing -- and applies BUY/SELL decisions sized
by the persona's own stated confidence, capped per position so no single
new buy can swallow most of the portfolio in one trade. Ends with the
same single commit/discard gate daily_runner.py uses.

Takes its own --scenario (e.g. profile2_fresh, profile2_holdings) via
core/portfolio.py -- these must never collide with Profile 1's
scenario_1/scenario_2 names.

On a committed run, also logs a daily snapshot (core.daily_runner.
log_daily_snapshot) and a dated vault note with every evaluated
ticker's full reasoning (core.vault_log.write_vault_log) -- never
written on a discarded test run.
"""

import argparse
import datetime
import anthropic

from core.portfolio import (
    load_portfolio, save_portfolio, held_tickers, total_invested,
    position_count, add_position, remove_position,
)
from core.price_cache import get_price_history
from core.daily_runner import load_latest_universe, log_daily_snapshot
from core.vault_log import write_vault_log
from profiles.profile_2.screener import screen_tickers
from profiles.profile_2.strategy import evaluate_ticker, load_persona

MAX_POSITIONS = 6
CASH_RESERVE_PCT = 0.25
MAX_POSITION_PCT = 0.30  # no single new position may exceed 30% of total portfolio value in one
                          # purchase -- mirrors how Buffett actually builds conviction positions over
                          # many purchases across months/years, never committing most of the capital
                          # to one name in a single trade
CONFIDENCE_WEIGHTS = {"high": 2.0, "medium": 1.0, "low": 0.0}


def parse_args():
    parser = argparse.ArgumentParser(description="Run the weekly Profile 2 (Buffett) engine.")
    parser.add_argument("--scenario", default="profile2_fresh",
                         help="Portfolio scenario name -- e.g. profile2_fresh or profile2_holdings. "
                              "Must NOT collide with Profile 1's scenario_1/scenario_2 names.")
    return parser.parse_args()


def _current_price(price_data, ticker):
    return price_data[ticker]["Close"].iloc[-1]


def run(scenario):
    client = anthropic.Anthropic()
    persona_text = load_persona()

    portfolio_state = load_portfolio(scenario)
    held = held_tickers(portfolio_state)
    print(f"Profile 2 portfolio ({scenario}): cash={portfolio_state['cash']:.2f}, "
          f"invested={total_invested(portfolio_state):.2f}, open positions={position_count(portfolio_state)}")

    universe = load_latest_universe()
    all_tickers = list(set(universe["europe"] + universe["global"]))
    sectors = universe.get("sectors", {})

    print("\nScreening universe (zero-token)...")
    flagged = screen_tickers(all_tickers)

    evaluation_set = sorted(set(flagged) | held)
    print(f"\nScreener flagged: {flagged}")
    print(f"Currently held: {sorted(held)}")

    price_data = get_price_history(evaluation_set, min_lookback_days=5)
    positions_by_ticker = {p["ticker"]: p for p in portfolio_state["positions"]}

    print(f"Evaluating {len(evaluation_set)} tickers total this cycle (paid step)...\n")

    decisions = {}
    for ticker in evaluation_set:
        holding = None
        if ticker in held:
            position = positions_by_ticker[ticker]
            current_price = _current_price(price_data, ticker)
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

    sells_executed = []
    for ticker in held:
        decision = decisions.get(ticker, {})
        if decision.get("decision") == "SELL" and decision.get("confidence") != "low":
            exit_price = _current_price(price_data, ticker)
            print(f"\nSELL {ticker} ({decision['confidence']} confidence) @ {exit_price:.2f}")
            remove_position(portfolio_state, ticker, exit_price)
            sells_executed.append(f"**{ticker}** @ {exit_price:.2f} ({decision['confidence']} confidence)")

    buy_candidates = [
        t for t in evaluation_set
        if t not in held
        and decisions.get(t, {}).get("decision") == "BUY"
        and CONFIDENCE_WEIGHTS.get(decisions[t]["confidence"], 0) > 0
    ]
    available_slots = MAX_POSITIONS - position_count(portfolio_state)
    buy_candidates = buy_candidates[:max(0, available_slots)]

    portfolio_value = portfolio_state["cash"] + total_invested(portfolio_state)

    buys_executed = []
    if buy_candidates:
        investable_cash = portfolio_state["cash"] * (1 - CASH_RESERVE_PCT)
        max_position_value = portfolio_value * MAX_POSITION_PCT
        total_weight = sum(CONFIDENCE_WEIGHTS[decisions[t]["confidence"]] for t in buy_candidates)
        today = datetime.date.today().isoformat()
        print(f"\n{len(buy_candidates)} BUY candidate(s), confidence-weighted "
              f"(capped at {MAX_POSITION_PCT:.0%} of portfolio per position):")
        for ticker in buy_candidates:
            weight = CONFIDENCE_WEIGHTS[decisions[ticker]["confidence"]]
            allocation = investable_cash * (weight / total_weight)
            if allocation > max_position_value:
                print(f"  capping {ticker} allocation from EUR {allocation:.2f} to EUR {max_position_value:.2f} (position cap)")
                allocation = max_position_value
            entry_price = _current_price(price_data, ticker)
            shares = int(allocation // entry_price)
            if shares < 1:
                print(f"  SKIP {ticker} -- allocation EUR {allocation:.2f} too small for one share @ {entry_price:.2f}")
                continue
            sector = sectors.get(ticker, "Unknown")
            print(f"  BUY {ticker} ({decisions[ticker]['confidence']} confidence) -- "
                  f"{shares} shares @ {entry_price:.2f} = EUR {shares * entry_price:.2f}")
            add_position(portfolio_state, ticker, sector, today, entry_price, shares)
            buys_executed.append(f"**{ticker}** -- {shares} shares @ {entry_price:.2f} "
                                  f"({decisions[ticker]['confidence']} confidence)")
    else:
        print("\nNo BUY candidates this cycle (none above low confidence).")

    print("\nCommit this cycle's transactions to the saved portfolio state? (y/n):")
    choice = input("> ").strip().lower()
    if choice == "y":
        save_portfolio(portfolio_state, scenario)
        log_daily_snapshot(portfolio_state, scenario)

        vault_lines = ["## Decisions"]
        for ticker in evaluation_set:
            d = decisions[ticker]
            vault_lines.append(f"### {ticker} -- {d['decision']} ({d['confidence']})")
            vault_lines.append(d["reasoning"])
            vault_lines.append("")

        vault_lines.append("## Actions taken")
        if sells_executed:
            vault_lines.append("**Sold:**")
            for line in sells_executed:
                vault_lines.append(f"- {line}")
        if buys_executed:
            vault_lines.append("**Bought:**")
            for line in buys_executed:
                vault_lines.append(f"- {line}")
        if not sells_executed and not buys_executed:
            vault_lines.append("No transactions this cycle.")

        write_vault_log(scenario, "Profile 2 (Buffett)", vault_lines, portfolio_state)
        print("Committed -- portfolio state, daily log, and vault note updated.")
    else:
        print("Discarded -- this was a test run, nothing was saved.")


if __name__ == "__main__":
    args = parse_args()
    run(args.scenario)