"""
core/fundamentals_history.py

Point-in-time fundamentals reconstruction for backtesting (Profile 3,
Stage 5). core/fundamentals.py's fetch_fundamentals() only ever returns
TODAY's P/E, P/B, ROE, D/E, FCF yield, earnings growth -- useless (worse
than useless: actively misleading) for a historical replay, since every
simulated day would otherwise see 2026's fundamentals applied to, say, a
2019 rebalance decision. That's look-ahead bias in its purest form.

This module fetches each ticker's full available ANNUAL statement
history (not just the latest period, which is all .info/.financials
with .iloc[0] ever gives you), then reconstructs Fundamentals objects as
they would have looked "as of" any historical date, using only
statement periods that would plausibly have been public knowledge by
that date.

Known limitation #1 (documented, not hidden): yfinance does not expose
actual filing dates, only fiscal PERIOD-END dates. Real companies file
weeks to months after a period ends, so using the period-end date
directly as "known on this date" would itself be a (smaller) look-ahead
bias. REPORTING_LAG_DAYS below is a single, conservative, uniform
assumption (90 calendar days) applied to every ticker and every period
-- it is NOT sourced from actual filing dates, since yfinance doesn't
carry that information (a paid provider like EODHD does, via its own
`filing_date` field -- a real improvement path if ever adopted).

Known limitation #2: this uses ANNUAL statements only, not quarterly --
one consistent snapshot per fiscal year rather than four higher-
resolution but more fragile ones (quarterly row labels/coverage are
less reliable across yfinance's ticker universe, and this project's
value/quality sleeves only rebalance every 105-135 days anyway, so the
loss of within-year resolution is minor in practice).

Known limitation #3: yfinance's free-tier annual statement history for
any given ticker is shallow -- typically ~4 periods. This bounds how
far back the backtest's value/quality sleeves can honestly go: expect
roughly 4-6 years of usable history from whatever date this cache is
built, not the 15-30 year range used for Profile 1's price-only
backtest. A ticker with no statement period old enough to cover an
earlier backtest date is simply excluded from value/quality ranking on
that date (same missing-data handling as value_score()/quality_score()'s
own dropna() logic) -- never defaulted to a guessed value.

Caching: a ticker's full annual statement history is fetched once and
cached to disk (statements only change quarterly, so there's no reason
to refetch on every call), same cache-aware pattern as
profiles/profile_3/runner.py's get_fundamentals_cached().
"""

import datetime
import pickle
from pathlib import Path

import pandas as pd
import yfinance as yf

from core.fundamentals import Fundamentals, _clean

REPORTING_LAG_DAYS = 90  # conservative, uniform -- see module docstring, limitation #1

FUNDAMENTALS_HISTORY_CACHE_DIR = Path("../data/profile_3_cache")
FUNDAMENTALS_HISTORY_CACHE_FILE = FUNDAMENTALS_HISTORY_CACHE_DIR / "fundamentals_history_cache.pkl"
FUNDAMENTALS_HISTORY_MAX_STALENESS_DAYS = 30  # statements only change quarterly


# ---------------------------------------------------------------------
# Raw statement history fetch (one ticker, ALL available annual periods
# -- not just the latest column .iloc[0] always grabs)
# ---------------------------------------------------------------------

def fetch_statement_history(ticker):
    """Returns {"income": DataFrame, "balance_sheet": DataFrame,
    "cashflow": DataFrame} for one ticker, each yfinance's native shape
    (rows = line items, columns = period-end Timestamps), or None if
    nothing usable could be fetched at all.
    """
    t = yf.Ticker(ticker)
    try:
        income = t.financials
        balance_sheet = t.balance_sheet
        cashflow = t.cashflow
    except Exception:
        return None

    income = income if income is not None else pd.DataFrame()
    balance_sheet = balance_sheet if balance_sheet is not None else pd.DataFrame()
    cashflow = cashflow if cashflow is not None else pd.DataFrame()

    if income.empty and balance_sheet.empty and cashflow.empty:
        return None

    return {"income": income, "balance_sheet": balance_sheet, "cashflow": cashflow}


# ---------------------------------------------------------------------
# Disk cache -- same pattern as profiles/profile_3/runner.py's
# get_fundamentals_cached()
# ---------------------------------------------------------------------

def _load_cache(path=FUNDAMENTALS_HISTORY_CACHE_FILE):
    path = Path(path)
    if not path.exists():
        return None
    try:
        with open(path, "rb") as f:
            cache = pickle.load(f)
        if "computed_on" not in cache or "history_by_ticker" not in cache:
            return None
        return cache
    except Exception:
        return None


def _save_cache(history_by_ticker, as_of_date, path=FUNDAMENTALS_HISTORY_CACHE_FILE):
    if not history_by_ticker:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        pickle.dump({"computed_on": as_of_date, "history_by_ticker": history_by_ticker}, f)


def get_statement_history_cached(tickers, as_of_date, cache_path=FUNDAMENTALS_HISTORY_CACHE_FILE,
                                   max_staleness_days=FUNDAMENTALS_HISTORY_MAX_STALENESS_DAYS,
                                   force_refresh=False):
    """Returns {ticker: history_dict_or_None}. Reuses the cache in full
    if it's fresh enough AND already covers every requested ticker;
    otherwise refetches only the tickers missing or newly added, same
    convention as runner.py's get_fundamentals_cached().
    """
    cache = None if force_refresh else _load_cache(cache_path)
    cached_by_ticker = {}
    cache_is_fresh = False

    if cache is not None:
        computed_on = datetime.date.fromisoformat(cache["computed_on"])
        today = datetime.date.fromisoformat(as_of_date)
        cache_is_fresh = (today - computed_on).days <= max_staleness_days
        cached_by_ticker = cache["history_by_ticker"]

    result = {}
    to_fetch = []
    for ticker in tickers:
        if cache_is_fresh and ticker in cached_by_ticker:
            result[ticker] = cached_by_ticker[ticker]
        else:
            to_fetch.append(ticker)

    for ticker in to_fetch:
        try:
            result[ticker] = fetch_statement_history(ticker)
        except Exception as e:
            print(f"  Skipping statement history for {ticker}: {e}")
            result[ticker] = None

    _save_cache(result, as_of_date, cache_path)
    return result


# ---------------------------------------------------------------------
# Point-in-time reconstruction for one ticker
# ---------------------------------------------------------------------

def _row_series(df, *labels):
    """First matching row (across all periods) out of several candidate
    yfinance line-item labels, or None if none of them are present."""
    if df is None or df.empty:
        return None
    for label in labels:
        if label in df.index:
            return df.loc[label]
    return None


def _at(row, col):
    if row is None or col not in row.index:
        return None
    return _clean(row.loc[col])


def _latest_known_period(df, as_of_date, lag_days=REPORTING_LAG_DAYS):
    """The most recent statement period-end date that would plausibly
    have been known by as_of_date, applying the uniform reporting lag --
    or None if no period qualifies (empty statement, or every available
    period is still too recent relative to as_of_date).
    """
    if df is None or df.empty:
        return None
    cutoff = pd.Timestamp(as_of_date) - pd.Timedelta(days=lag_days)
    known_columns = [c for c in df.columns if pd.Timestamp(c) <= cutoff]
    if not known_columns:
        return None
    return max(known_columns)


def get_fundamentals_asof(history, as_of_date, price=None, lag_days=REPORTING_LAG_DAYS):
    """Reconstructs a Fundamentals object for one ticker as it would
    have looked "as of" as_of_date, from that ticker's full annual
    statement history (as returned by fetch_statement_history()).

    price: the ticker's close price on/near as_of_date. Required for
    the price-dependent metrics (PE, PB, FCF yield) -- if left None,
    those three come back None but ROE/debt_to_equity/earnings_growth
    are unaffected.

    Returns None if no annual period qualifies as "known" by as_of_date
    at all (missing/empty history, or as_of_date predates this ticker's
    earliest cached annual report).

    The returned Fundamentals' .ticker field is left as None -- callers
    (see build_fundamentals_by_ticker_asof below) set it, since this
    function only sees the raw history dict, not the ticker string.
    """
    if not history:
        return None

    income = history.get("income")
    balance_sheet = history.get("balance_sheet")
    cashflow = history.get("cashflow")

    period = _latest_known_period(income, as_of_date, lag_days=lag_days)
    if period is None:
        return None

    cutoff = pd.Timestamp(as_of_date) - pd.Timedelta(days=lag_days)
    prior_periods = [c for c in income.columns if pd.Timestamp(c) <= cutoff and c < period]
    prior_period = max(prior_periods) if prior_periods else None

    net_income_row = _row_series(income, "Net Income")
    eps_row = _row_series(income, "Diluted EPS", "Basic EPS")
    shares_row = _row_series(income, "Diluted Average Shares", "Basic Average Shares")

    equity_row = _row_series(balance_sheet, "Stockholders Equity", "Total Stockholders Equity")
    debt_row = _row_series(balance_sheet, "Total Debt")
    if debt_row is None:
        long_term = _row_series(balance_sheet, "Long Term Debt")
        current_debt = _row_series(balance_sheet, "Current Debt", "Short Long Term Debt")
        if long_term is not None or current_debt is not None:
            base_index = balance_sheet.columns if balance_sheet is not None else []
            combined = pd.Series(0.0, index=base_index)
            if long_term is not None:
                combined = combined.add(long_term, fill_value=0.0)
            if current_debt is not None:
                combined = combined.add(current_debt, fill_value=0.0)
            debt_row = combined

    op_cf_row = _row_series(cashflow, "Operating Cash Flow")
    capex_row = _row_series(cashflow, "Capital Expenditure")

    net_income = _at(net_income_row, period)
    eps = _at(eps_row, period)
    shares = _at(shares_row, period)
    equity = _at(equity_row, period)
    debt = _at(debt_row, period)
    op_cf = _at(op_cf_row, period)
    capex = _at(capex_row, period)

    roe = (net_income / equity) if (net_income is not None and equity) else None
    debt_to_equity = (debt / equity) if (debt is not None and equity) else None
    free_cashflow = (op_cf + capex) if (op_cf is not None and capex is not None) else None

    eps_prior = _at(eps_row, prior_period) if prior_period is not None else None
    earnings_growth = None
    if eps is not None and eps_prior:
        earnings_growth = (eps - eps_prior) / abs(eps_prior)

    pe = pb = fcf_yield = None
    if price is not None and price > 0:
        if eps is not None and eps > 0:
            pe = price / eps
        if shares is not None and shares > 0 and equity is not None:
            book_value_per_share = equity / shares
            if book_value_per_share > 0:
                pb = price / book_value_per_share
        if shares is not None and shares > 0 and free_cashflow is not None:
            market_cap = price * shares
            if market_cap > 0:
                fcf_yield = free_cashflow / market_cap

    return Fundamentals(
        ticker=None, pe=pe, pb=pb, roe=roe,
        debt_to_equity=debt_to_equity, fcf_yield=fcf_yield,
        earnings_growth=earnings_growth,
    )


# ---------------------------------------------------------------------
# Universe-level convenience: one call per backtest day
# ---------------------------------------------------------------------

def build_fundamentals_by_ticker_asof(history_by_ticker, as_of_date, price_data,
                                       lag_days=REPORTING_LAG_DAYS):
    """For every ticker with a usable statement history AND price data
    reaching back to or before as_of_date, reconstructs a point-in-time
    Fundamentals snapshot. A ticker with no statement history, no
    qualifying period yet, or no price data on/before as_of_date is
    simply left out of the result -- never defaulted.

    Returns dict[ticker, Fundamentals], suitable to pass directly into
    profiles.profile_3.factors.value_score()/quality_score() exactly as
    the live runner does.
    """
    result = {}
    as_of = pd.Timestamp(as_of_date)
    for ticker, history in history_by_ticker.items():
        if not history:
            continue
        price = None
        df = price_data.get(ticker)
        if df is not None and len(df) > 0:
            eligible = df[df.index <= as_of]
            if len(eligible) > 0:
                price = float(eligible["Close"].iloc[-1])
        fundamentals = get_fundamentals_asof(history, as_of_date, price=price, lag_days=lag_days)
        if fundamentals is not None:
            fundamentals.ticker = ticker
            result[ticker] = fundamentals
    return result