"""
Data-loading layer for the dashboard. Pure read-only -- never calls
save_portfolio, never fetches live prices, never touches anything a
runner would touch. Reads exactly the same files the runners already
produce: the portfolio_state JSON (core.portfolio), the daily CSV log
(core.daily_runner.log_daily_snapshot), and the trade-log CSV
(core.trade_log.log_trade). No network access for any of that, so
opening the dashboard is always fast regardless of whether a profile's
last run took a while to re-pull price history.

Two exceptions, both opt-in rather than automatic for the overview
screen:
- fetch_live_prices(), used only by the scenario detail screen's own
  Refresh button.
- get_company_names(), a disk-cached ticker -> full name lookup (see
  its own docstring) -- unlike live prices, this IS safe to call
  unconditionally on every detail-screen build, since a cache hit is
  just disk I/O and a miss only ever happens once per ticker, ever.

Requires Python 3.10+ (uses the `X | None` union syntax and `dict[...]`
generics below).
"""

import csv
import datetime
import json
import math
from dataclasses import dataclass
from pathlib import Path

from core.portfolio import load_portfolio, position_count, STARTING_CASH
from core.trade_log import load_trades as _load_trade_rows
from dashboard.config import SCENARIOS

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"
VAULT_DIR = PROJECT_ROOT / "TradingVault" / "Scenarios"

COMPANY_NAMES_CACHE_FILE = DATA_DIR / "company_names_cache.json"


@dataclass
class ScenarioSnapshot:
    scenario: str
    profile_label: str
    scenario_label: str
    portfolio_state: dict
    log_rows: list          # dict rows from daily_log_<scenario>.csv, oldest first
    log_path_exists: bool

    @property
    def latest_row(self) -> dict | None:
        return self.log_rows[-1] if self.log_rows else None

    @property
    def current_total_value(self) -> float | None:
        """Mark-to-market total portfolio value as of the last logged
        day (cash + market_value of positions). None if no log exists
        yet, or the log predates the mark-to-market columns."""
        row = self.latest_row
        if row is None or row.get("market_value") in (None, ""):
            return None
        return float(row["market_value"])

    @property
    def current_unrealized_pnl(self) -> float | None:
        row = self.latest_row
        if row is None or row.get("unrealized_pnl") in (None, ""):
            return None
        return float(row["unrealized_pnl"])

    @property
    def total_return_pct(self) -> float | None:
        """Return since inception, based on STARTING_CASH vs. the
        current mark-to-market value. None if we don't have one yet."""
        value = self.current_total_value
        if value is None:
            return None
        return (value / STARTING_CASH - 1.0) * 100.0

    @property
    def open_position_count(self) -> int:
        return position_count(self.portfolio_state)

    @property
    def last_updated(self) -> str | None:
        row = self.latest_row
        return row["date"] if row else None

    def equity_curve(self) -> list[tuple[str, float]]:
        """(date, market_value) pairs, oldest first, skipping any row
        that predates the mark-to-market columns (blank market_value)."""
        curve = []
        for row in self.log_rows:
            mv = row.get("market_value")
            if mv not in (None, ""):
                curve.append((row["date"], float(mv)))
        return curve

    @property
    def max_drawdown_pct(self) -> float | None:
        """Largest peak-to-trough decline in the equity curve, as a
        negative percentage (e.g. -8.3 means an 8.3% drawdown at some
        point). None if there's not enough history yet."""
        curve = self.equity_curve()
        if len(curve) < 2:
            return None
        peak = curve[0][1]
        max_dd = 0.0
        for _, value in curve:
            if value > peak:
                peak = value
            if peak > 0:
                dd = (value - peak) / peak
                max_dd = min(max_dd, dd)
        return max_dd * 100.0


def _daily_log_path(scenario: str) -> Path:
    return DATA_DIR / f"daily_log_{scenario}.csv"


def _load_log_rows(scenario: str) -> tuple[list[dict], bool]:
    path = _daily_log_path(scenario)
    if not path.exists():
        return [], False
    with open(path, newline="") as f:
        return list(csv.DictReader(f)), True


def load_scenario(config_entry: dict) -> ScenarioSnapshot:
    scenario = config_entry["scenario"]
    portfolio_state = load_portfolio(scenario)
    log_rows, log_exists = _load_log_rows(scenario)
    return ScenarioSnapshot(
        scenario=scenario,
        profile_label=config_entry["profile_label"],
        scenario_label=config_entry["scenario_label"],
        portfolio_state=portfolio_state,
        log_rows=log_rows,
        log_path_exists=log_exists,
    )


def load_all() -> dict[str, ScenarioSnapshot]:
    """Loads every scenario listed in dashboard.config.SCENARIOS. A
    missing portfolio/log file is not an error -- load_portfolio()
    already returns a fresh empty state for an unseen scenario, and an
    empty log list is handled throughout ScenarioSnapshot -- so a
    brand-new scenario that hasn't run yet just shows up empty instead
    of crashing the dashboard."""
    return {entry["scenario"]: load_scenario(entry) for entry in SCENARIOS}


def vault_note_path(config_entry: dict, as_of: str = None) -> Path:
    as_of = as_of or datetime.date.today().isoformat()
    return VAULT_DIR / config_entry["vault_subpath"] / f"{as_of}.md"


def fetch_live_prices(tickers: list) -> dict:
    """The ONE function in this module that touches the network/price
    cache rather than just reading already-committed files -- used by
    the scenario detail screen's own Refresh, never by the overview
    screen. Returns {ticker: OHLC DataFrame}, same shape current_value()
    expects. A small min_lookback_days is enough since we only read the
    latest Close -- the shared price cache is usually already warm from
    the day's runner cycle anyway."""
    if not tickers:
        return {}
    from core.price_cache import get_price_history
    return get_price_history(tickers, min_lookback_days=5)


def latest_close(prices_df) -> float | None:
    """Most recent available close, or None if there's no usable price
    at all. Falls back to the last known valid (non-NaN) close rather
    than returning a bare NaN float on a gap-fill miss -- the detail
    screen's live-price refresh would otherwise just display "nan"
    instead of a real (if slightly stale) number."""
    if prices_df is None or len(prices_df) == 0:
        return None
    close = float(prices_df["Close"].iloc[-1])
    if math.isnan(close):
        valid = prices_df[prices_df["Close"].notna()]
        if valid.empty:
            return None
        close = float(valid["Close"].iloc[-1])
    return close


def _load_company_names_cache() -> dict:
    if not COMPANY_NAMES_CACHE_FILE.exists():
        return {}
    try:
        with open(COMPANY_NAMES_CACHE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def _save_company_names_cache(cache: dict) -> None:
    COMPANY_NAMES_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(COMPANY_NAMES_CACHE_FILE, "w") as f:
        json.dump(cache, f, indent=2, sort_keys=True)


def get_company_names(tickers: list) -> dict:
    """Ticker -> full company name, e.g. "AAPL" -> "Apple Inc.". Company
    names change essentially never, so unlike every other cache in this
    codebase (fundamentals, prices) there's no staleness check at all --
    a ticker is resolved once, ever, and reused forever after. Only a
    cache MISS touches the network (yfinance); an all-cached call is
    pure disk I/O, same speed as everything else in this module, which
    is exactly why this is safe to call unconditionally when building
    the detail screen rather than gating it behind the manual "Refresh
    prices" button the way fetch_live_prices() is.

    A ticker that can't be resolved (bad ticker, no 'longName'/
    'shortName' in yfinance's .info) is cached as the ticker itself, so
    a flaky fetch doesn't get silently retried on every single screen
    build forever -- if yfinance later starts returning a real name for
    it, delete that ticker's entry from company_names_cache.json (or
    the whole file) to force a fresh lookup."""
    cache = _load_company_names_cache()
    missing = [t for t in tickers if t not in cache]
    if missing:
        import yfinance as yf
        for ticker in missing:
            try:
                info = yf.Ticker(ticker).info
                name = info.get("longName") or info.get("shortName") or ticker
            except Exception:
                name = ticker
            cache[ticker] = name
        _save_company_names_cache(cache)
    return {t: cache[t] for t in tickers}


def load_trade_history(scenario: str, limit: int | None = None) -> list:
    """Logged trades for a scenario, NEWEST first (core.trade_log.
    load_trades returns oldest-first, append-only order -- reversed
    here since the detail screen wants recent activity at the top).
    Returns [] if nothing's been logged yet for this scenario. Pass
    `limit` to cap how many rows come back (the detail screen uses this
    to avoid rendering an ever-growing table as trade history piles up
    over months)."""
    rows = list(reversed(_load_trade_rows(scenario)))
    if limit is not None:
        rows = rows[:limit]
    return rows


if __name__ == "__main__":
    snapshots = load_all()
    for scenario, snap in snapshots.items():
        print(f"{snap.profile_label} / {snap.scenario_label} ({scenario}):")
        print(f"  Open positions: {snap.open_position_count}")
        print(f"  Current value: {snap.current_total_value}")
        print(f"  Unrealized P&L: {snap.current_unrealized_pnl}")
        print(f"  Total return: {snap.total_return_pct}")
        print(f"  Last updated: {snap.last_updated}")
        print(f"  Equity curve points: {len(snap.equity_curve())}")
        print()