"""
core/seed_profile3_holdings.py

One-off script to seed Profile 3's "profile3_holdings" scenario with
the same real DEGIRO holdings used to seed Profile 1's scenario_2 and
Profile 2's profile2_holdings -- same tickers, shares, and real cash
(shared via core/real_holdings.py), entry date/price both set to today
(fresh baseline, not historical purchase data), same reasoning as
core/seed_scenario_2.py and core/seed_profile2_holdings.py.

Deliberately does NOT set stop_price/atr_at_entry -- those are
Profile 1 (ATR trailing-stop) concepts. Profile 3 manages risk through
sleeve membership + regime-aware HRP sizing, not a mechanical per-
position price stop, so those fields are left None here rather than
faked.

Note that seeding here is only the starting point: the next time
profiles/profile_3/runner.py runs against this scenario, it will
recompute sleeve membership and target weights from scratch and may
immediately want to trim, top up, or exit some of these seeded
positions to bring them in line with its own target weights -- that's
expected and correct, not a bug. Seeding just gives it a real starting
portfolio to rebalance from, instead of starting from empty cash.

Refuses to run if profile3_holdings already has open positions, same
safety check as the other two seed scripts.
"""

import datetime

from core.price_cache import get_price_history
from core.portfolio import load_portfolio, save_portfolio, add_position
from core.daily_runner import load_latest_universe
from core.real_holdings import REAL_CASH, HOLDINGS

SCENARIO = "profile3_holdings"


def main():
    existing = load_portfolio(SCENARIO)
    if existing["positions"]:
        print(f"Refusing to seed -- {SCENARIO} already has {len(existing['positions'])} "
              f"open position(s). Delete data/portfolio_{SCENARIO}.json first if you "
              f"really want to reseed from scratch.")
        return

    universe = load_latest_universe()
    sectors = universe.get("sectors", {})

    tickers = [h[0] for h in HOLDINGS]
    price_data = get_price_history(tickers, min_lookback_days=5)

    today_str = datetime.date.today().isoformat()

    rows = []
    total_cost = 0.0
    for ticker, shares, track in HOLDINGS:
        prices = price_data.get(ticker)
        if prices is None or prices.empty:
            print(f"  Skipping {ticker}: no usable price data")
            continue
        close = round(float(prices["Close"].iloc[-1]), 2)
        sector = sectors.get(ticker, "Unknown")
        cost = shares * close
        total_cost += cost
        rows.append((ticker, sector, close, shares, track, cost))

    starting_cash = REAL_CASH + total_cost
    state = {"cash": starting_cash, "positions": []}
    for ticker, sector, close, shares, track, cost in rows:
        state = add_position(
            state,
            ticker=ticker,
            sector=sector,
            entry_date=today_str,
            entry_price=close,
            shares=shares,
            track=track,
            # stop_price and atr_at_entry intentionally omitted -- no
            # Profile 3 equivalent, left as None rather than faked.
        )
        print(f"  Seeded {ticker}: {shares} @ {close} ({track}, {sector})")

    save_portfolio(state, SCENARIO)
    print(f"\nSeeded {SCENARIO}: cash={state['cash']:.2f}, "
          f"{len(state['positions'])} position(s), "
          f"total invested={sum(p['cost'] for p in state['positions']):.2f}")


if __name__ == "__main__":
    main()