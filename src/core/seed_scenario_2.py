"""
core/seed_scenario_2.py

One-off script to seed "scenario_2" with your actual real DEGIRO
holdings as of today. Entry date and entry price are both set to
today (not your real historical purchase price/date) -- this treats
today as a fresh, clean baseline for tracking going forward, per your
own call that the original purchase conditions don't matter for this
scenario. Refuses to run if scenario_2 already has open positions, so
it can't silently double-seed or clobber a scenario you've already
started running.

Real holdings data lives in core/real_holdings.py (shared with
core/seed_profile2_holdings.py) -- update that one file if your real
holdings change, not here.
"""

import datetime

from core.signals import add_indicators
from core.price_cache import get_price_history
from core.portfolio import load_portfolio, save_portfolio, add_position
from core.daily_runner import load_latest_universe
from core.real_holdings import REAL_CASH, HOLDINGS
from profiles.profile_1_trend_momentum import PROFILE_1_CONFIG

SCENARIO = "scenario_2"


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
    price_data = get_price_history(tickers, min_lookback_days=185)

    today_str = datetime.date.today().isoformat()
    atr_mult = PROFILE_1_CONFIG["atr_stop_multiplier"]

    rows = []
    total_cost = 0.0
    for ticker, shares, track in HOLDINGS:
        prices = price_data.get(ticker)
        if prices is None or len(prices) < 60:
            print(f"  Skipping {ticker}: no usable price data")
            continue
        df = add_indicators(prices)
        today = df.iloc[-1]
        close = round(float(today["Close"]), 2)
        atr14 = float(today["atr14"])
        stop_price = round(close - atr_mult * atr14, 2)
        sector = sectors.get(ticker, "Unknown")
        cost = shares * close
        total_cost += cost
        rows.append((ticker, sector, close, shares, stop_price, track, atr14, cost))

    starting_cash = REAL_CASH + total_cost
    state = {"cash": starting_cash, "positions": []}
    for ticker, sector, close, shares, stop_price, track, atr14, cost in rows:
        state = add_position(
            state,
            ticker=ticker,
            sector=sector,
            entry_date=today_str,
            entry_price=close,
            shares=shares,
            stop_price=stop_price,
            track=track,
            atr_at_entry=atr14,
        )
        print(f"  Seeded {ticker}: {shares} @ {close} (stop {stop_price}, {track}, {sector})")

    save_portfolio(state, SCENARIO)
    print(f"\nSeeded {SCENARIO}: cash={state['cash']:.2f}, "
          f"{len(state['positions'])} position(s), "
          f"total invested={sum(p['cost'] for p in state['positions']):.2f}")


if __name__ == "__main__":
    main()