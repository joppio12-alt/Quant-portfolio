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
"""

import datetime

from core.signals import add_indicators
from core.price_cache import get_price_history
from core.portfolio import load_portfolio, save_portfolio, add_position
from core.daily_runner import load_latest_universe
from profiles.profile_1_trend_momentum import PROFILE_1_CONFIG

SCENARIO = "scenario_2"
REAL_CASH = 488.21

# (ticker, shares, track) -- track drives the DEGIRO fee model
# (commission + FX fee for "global", lower flat commission for
# "europe"). These reflect economic exposure, not literal listing
# venue -- e.g. Apple/Chevron/Caterpillar are held via a German/
# Tradegate venue on DEGIRO but are genuinely USD-denominated global
# holdings, so they're classified "global" here.
HOLDINGS = [
    ("AKZA.AS", 7, "europe"),
    ("GOOGL", 3, "global"),
    ("AAPL", 7, "global"),
    ("MT.AS", 17, "europe"),
    ("ASM.AS", 2, "europe"),
    ("ASML.AS", 3, "europe"),
    ("BESI.AS", 7, "europe"),
    ("CAT", 2, "global"),
    ("CVX", 3, "global"),
    ("KO", 10, "global"),
    ("CVS", 12, "global"),
    ("DBK.DE", 37, "europe"),
    ("INGA.AS", 75, "europe"),
    ("JNJ", 3, "global"),
    ("AD.AS", 20, "europe"),
    ("KPN.AS", 300, "europe"),
    ("LKFT.AS", 6, "europe"),
    ("MBG.DE", 9, "europe"),
    ("MSFT", 3, "global"),
    ("SHELL.AS", 22, "europe"),
    ("UNA.AS", 10, "europe"),
    ("WHA.AS", 50, "europe"),
]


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