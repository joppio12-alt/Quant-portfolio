"""
core/trade_log.py
A tiny, dependency-free module every runner (Profile 1/2/3/...) calls into
whenever it actually executes a trade -- a new entry, an exit, a pyramid
ADD, a TRIM/resize, or a rotation swap (logged as a paired sell+buy). This
is deliberately separate from the Obsidian vault notes (prose, for a human
to read) and from the daily equity-log CSV (one row per day, just the
portfolio's total value) -- this file is one row PER TRADE, structured,
meant to be parsed by code later (dashboard trade-history view, exit-reason
breakdown, Stage 6 report structure).

One CSV per scenario, same convention as daily_log_<scenario>.csv:
    data/trade_log_<scenario>.csv

Columns:
    date        -- ISO date the trade was committed (same date used in the
                   daily log / portfolio snapshot for that run)
    scenario    -- e.g. "scenario_1", "profile3_holdings"
    ticker
    action      -- one of: "entry", "exit", "add", "trim", "rotation_sell",
                   "rotation_buy"
    shares      -- number of shares traded in this event (always positive;
                   action already encodes direction)
    price       -- execution price per share used for this event
    reason      -- free-text, e.g. "breakout entry, ADX=28", "trailing stop
                   hit", "pyramid add, +5% since entry", "rotated out for
                   NVDA (margin 2.3)"
    shares_after -- position size AFTER this event (0 for a full exit)

Append-only. Never rewrites or dedupes existing rows (unlike the daily
equity log, there's no notion of "today's row" to replace -- every trade
is its own permanent row, even multiple trades on the same ticker same day).
"""

import csv
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"

FIELDNAMES = ["date", "scenario", "ticker", "action", "shares", "price", "reason", "shares_after"]


def trade_log_path(scenario: str) -> Path:
    return DATA_DIR / f"trade_log_{scenario}.csv"


def log_trade(scenario: str, date: str, ticker: str, action: str, shares: float,
              price: float, reason: str, shares_after: float) -> None:
    """Append one trade row. Creates the file (with header) on first use."""
    path = trade_log_path(scenario)
    is_new = not path.exists()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(path, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        if is_new:
            writer.writeheader()
        writer.writerow({
            "date": date,
            "scenario": scenario,
            "ticker": ticker,
            "action": action,
            "shares": round(shares, 4),
            "price": round(price, 4),
            "reason": reason,
            "shares_after": round(shares_after, 4),
        })


def load_trades(scenario: str) -> list:
    """Read all logged trades for a scenario, oldest first. Returns [] if
    the file doesn't exist yet (brand new scenario, or no trades fired
    since this feature was added)."""
    path = trade_log_path(scenario)
    if not path.exists():
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))