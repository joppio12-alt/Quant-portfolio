"""
portfolio.py
Tracks the paper-trading portfolio state: cash, open positions, and
how much capital / how many positions sit in each sector. Supports
multiple independent scenarios via separate state files -- "zero" is
the clean-start one we're building first; a "live" one seeded with
real holdings can be added the same way later.

Position sizing operations:
- add_position / remove_position: open or fully close a position in one
  shot. Used by Profile 1 and Profile 2, which never partially resize --
  every entry is a fresh position, every exit is a full exit.
- add_to_position / trim_position / resize_position: partially grow or
  shrink an EXISTING position without closing it. Used by Profile 3,
  whose target-weight rebalancing needs to adjust a held position's size
  rather than only ever fully entering or exiting it. These update
  "entry_price" to the running weighted-average cost basis per share
  (not the original fill price) and leave "entry_date" at the position's
  original open date -- only add_position/remove_position touch
  entry_date. Profile 1's exit logic and rotation never call these, so
  its stop/ATR/holding-period calculations are unaffected.

Transaction fees: every mutator below takes an optional `fee: float =
0.0` parameter. A buy's fee is added to that position's stored "cost"
(so cost-basis/P&L accounting reflects the real amount actually spent);
a sell's fee is subtracted from the cash proceeds credited. `entry_price`
for add_position stays the raw fill price (unaffected by fee -- it's
used for stop/ATR math, which needs the real market price); for
add_to_position it's part of the weighted-average cost basis by design
(see above), so a fee naturally nudges it slightly, consistent with
that function's own documented behavior. Defaulting fee to 0.0 means
any existing caller that doesn't pass one behaves exactly as before --
this was a late addition (2026-12-10) after discovering the live
runners filtered trades by estimated fee but never actually charged it.

Valuation:
- total_invested: cost basis (what was paid, fees included where passed)
  for every open position -- never changes with the market, only with
  add/trim/remove operations.
- current_value / unrealized_pnl: mark-to-market valuation, using
  whatever price_data (ticker -> OHLC DataFrame) the caller already
  fetched. cash + total_invested() is NOT the portfolio's real value --
  it's a pure accounting identity that always equals total capital ever
  put in, regardless of market moves. cash + current_value() is the
  actual current net worth.
"""

import json
import math
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"

STARTING_CASH = 25000.0


def portfolio_file(scenario: str = "zero") -> Path:
    return DATA_DIR / f"portfolio_{scenario}.json"


def load_portfolio(scenario: str = "zero") -> dict:
    path = portfolio_file(scenario)
    if path.exists():
        with open(path) as f:
            return json.load(f)
    return {"cash": STARTING_CASH, "positions": []}


def save_portfolio(state: dict, scenario: str = "zero"):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(portfolio_file(scenario), "w") as f:
        json.dump(state, f, indent=2)


def position_count(state: dict) -> int:
    return len(state["positions"])


def sector_counts(state: dict) -> dict:
    counts = {}
    for p in state["positions"]:
        counts[p["sector"]] = counts.get(p["sector"], 0) + 1
    return counts


def sector_capital(state: dict) -> dict:
    capital = {}
    for p in state["positions"]:
        capital[p["sector"]] = capital.get(p["sector"], 0.0) + p["cost"]
    return capital


def total_invested(state: dict) -> float:
    return sum(p["cost"] for p in state["positions"])


def current_value(state: dict, price_data: dict = None) -> float:
    """Marks every open position to its most recent available closing
    price in price_data (ticker -> OHLC DataFrame with a 'Close' column,
    as fetched by core/price_cache.py) and sums the result -- the
    portfolio's actual current market value, as opposed to
    total_invested()'s cost basis. A position whose ticker is missing
    from price_data, has no rows, or whose most recent Close is NaN
    (a real gap-fill miss, not just a missing ticker) falls back to its
    own cost basis rather than crashing or silently dropping it from
    the total. With price_data=None (no live prices available this
    call), falls back entirely to cost basis -- equivalent to
    total_invested()."""
    if price_data is None:
        return total_invested(state)
    total = 0.0
    for p in state["positions"]:
        prices = price_data.get(p["ticker"])
        close = None
        if prices is not None and len(prices) > 0:
            last_close = float(prices["Close"].iloc[-1])
            if not math.isnan(last_close):
                close = last_close
        total += p["shares"] * close if close is not None else p["cost"]
    return total


def unrealized_pnl(state: dict, price_data: dict = None) -> float:
    """current_value() minus total_invested() (cost basis) for open
    positions only -- positive means positions are worth more than was
    paid for them, negative means less. Shares current_value()'s
    per-ticker cost-basis fallback, so it's always internally consistent
    with it, and is exactly 0.0 when price_data=None."""
    return current_value(state, price_data) - total_invested(state)


def held_tickers(state: dict) -> set:
    return {p["ticker"] for p in state["positions"]}


def _find_position(state: dict, ticker: str) -> dict:
    position = next((p for p in state["positions"] if p["ticker"] == ticker), None)
    if position is None:
        raise ValueError(f"No open position for {ticker}")
    return position


def add_position(state: dict, ticker: str, sector: str, entry_date: str,
                  entry_price: float, shares: int, stop_price: float = None,
                  track: str = None, atr_at_entry: float = None, fee: float = 0.0) -> dict:
    cost = shares * entry_price + fee
    state["positions"].append({
        "ticker": ticker,
        "sector": sector,
        "entry_date": entry_date,
        "entry_price": entry_price,
        "shares": shares,
        "cost": cost,
        "stop_price": stop_price,
        "track": track,
        "atr_at_entry": atr_at_entry,
        "highest_close": entry_price,
    })
    state["cash"] -= cost
    return state


def update_highest_close(state: dict, ticker: str, highest_close: float) -> dict:
    for p in state["positions"]:
        if p["ticker"] == ticker:
            p["highest_close"] = highest_close
    return state


def remove_position(state: dict, ticker: str, exit_price: float, fee: float = 0.0) -> dict:
    position = _find_position(state, ticker)
    proceeds = position["shares"] * exit_price - fee
    state["cash"] += proceeds
    state["positions"] = [p for p in state["positions"] if p["ticker"] != ticker]
    return state


def add_to_position(state: dict, ticker: str, additional_shares: int, price: float, fee: float = 0.0) -> dict:
    """Grows an existing position by `additional_shares` bought at `price`.
    Recomputes entry_price as the new weighted-average cost per share;
    entry_date, stop_price, track, atr_at_entry and highest_close are left
    untouched. Raises if additional_shares isn't positive or no position
    is open for ticker -- use add_position to open a brand-new position."""
    if additional_shares <= 0:
        raise ValueError(f"additional_shares must be positive, got {additional_shares}")
    position = _find_position(state, ticker)
    additional_cost = additional_shares * price + fee
    position["shares"] += additional_shares
    position["cost"] += additional_cost
    position["entry_price"] = position["cost"] / position["shares"]
    state["cash"] -= additional_cost
    return state


def trim_position(state: dict, ticker: str, shares_to_sell: int, price: float, fee: float = 0.0) -> dict:
    """Shrinks an existing position by `shares_to_sell` at `price`,
    reducing its cost basis proportionally so entry_price (the weighted-
    average cost per share) is unchanged by the trim -- the fee reduces
    cash proceeds only, never the remaining position's cost basis.
    Raises if shares_to_sell isn't positive, is >= the position's
    current shares (use remove_position for a full exit), or no
    position is open for ticker."""
    if shares_to_sell <= 0:
        raise ValueError(f"shares_to_sell must be positive, got {shares_to_sell}")
    position = _find_position(state, ticker)
    if shares_to_sell >= position["shares"]:
        raise ValueError(
            f"shares_to_sell ({shares_to_sell}) >= current shares ({position['shares']}) "
            f"for {ticker} -- use remove_position for a full exit"
        )
    avg_cost_per_share = position["cost"] / position["shares"]
    proceeds = shares_to_sell * price - fee
    position["cost"] -= shares_to_sell * avg_cost_per_share
    position["shares"] -= shares_to_sell
    state["cash"] += proceeds
    return state


def resize_position(state: dict, ticker: str, target_shares: int, price: float, fee: float = 0.0) -> dict:
    """Convenience wrapper that moves an existing position's share count
    to target_shares at `price`, choosing add_to_position, trim_position,
    or (if target_shares <= 0) remove_position as needed. A no-op if
    target_shares already equals the current share count (fee is NOT
    charged on a no-op -- nothing was actually traded). Raises if no
    position is open for ticker -- this never opens a new position."""
    position = _find_position(state, ticker)
    current_shares = position["shares"]
    target_shares = max(0, target_shares)

    if target_shares == current_shares:
        return state
    if target_shares <= 0:
        return remove_position(state, ticker, price, fee=fee)
    if target_shares > current_shares:
        return add_to_position(state, ticker, target_shares - current_shares, price, fee=fee)
    return trim_position(state, ticker, current_shares - target_shares, price, fee=fee)


if __name__ == "__main__":
    state = load_portfolio("zero")
    print("Loaded portfolio state:")
    print(f"  Cash: {state['cash']}")
    print(f"  Open positions: {position_count(state)}")
    print(f"  Sector counts: {sector_counts(state)}")
    save_portfolio(state, "zero")
    print(f"\nSaved to {portfolio_file('zero')}")