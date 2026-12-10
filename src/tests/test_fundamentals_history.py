"""
tests/test_fundamentals_history.py

Tests for core/fundamentals_history.py's point-in-time reconstruction.
Builds synthetic annual-statement DataFrames directly (matching
yfinance's native shape: rows=line items, columns=period-end
Timestamps) rather than hitting the network, so these are fully
deterministic -- same philosophy as the project's other factor/sizing
test suites.
"""

import pandas as pd
import pytest

from core.fundamentals import Fundamentals
from core.fundamentals_history import (
    REPORTING_LAG_DAYS,
    _latest_known_period,
    get_fundamentals_asof,
    build_fundamentals_by_ticker_asof,
    fetch_statement_history,
)


def _statement_df(rows: dict, periods):
    """rows: {line_item_label: [values, oldest...newest matching periods]}
    periods: list of period-end date strings, oldest first.
    Returns a DataFrame matching yfinance's native shape."""
    columns = [pd.Timestamp(p) for p in periods]
    return pd.DataFrame({col: {label: values[i] for label, values in rows.items()}
                          for i, col in enumerate(columns)})


@pytest.fixture
def sample_history():
    """Four annual periods (2021-12-31 .. 2024-12-31) for one synthetic
    ticker. EPS/net income grow year over year; equity, debt, and cash
    flow are simple fixed figures so expected ratios are easy to hand-
    check in assertions below."""
    periods = ["2021-12-31", "2022-12-31", "2023-12-31", "2024-12-31"]
    income = _statement_df({
        "Net Income": [100.0, 110.0, 121.0, 133.1],
        "Diluted EPS": [1.00, 1.10, 1.21, 1.331],
        "Diluted Average Shares": [100.0, 100.0, 100.0, 100.0],
    }, periods)
    balance_sheet = _statement_df({
        "Stockholders Equity": [500.0, 550.0, 605.0, 665.5],
        "Total Debt": [200.0, 200.0, 220.0, 220.0],
    }, periods)
    cashflow = _statement_df({
        "Operating Cash Flow": [150.0, 160.0, 170.0, 180.0],
        "Capital Expenditure": [-50.0, -55.0, -60.0, -65.0],
    }, periods)
    return {"income": income, "balance_sheet": balance_sheet, "cashflow": cashflow}


# ---------------------------------------------------------------------
# _latest_known_period
# ---------------------------------------------------------------------

def test_latest_known_period_respects_reporting_lag(sample_history):
    income = sample_history["income"]

    # Exactly at the lag boundary for the 2023-12-31 period -> known.
    as_of = pd.Timestamp("2023-12-31") + pd.Timedelta(days=REPORTING_LAG_DAYS)
    assert _latest_known_period(income, as_of.date().isoformat()) == pd.Timestamp("2023-12-31")

    # One day inside the lag -> 2023-12-31 not yet known, falls back to 2022-12-31.
    as_of_too_early = pd.Timestamp("2023-12-31") + pd.Timedelta(days=REPORTING_LAG_DAYS - 1)
    assert _latest_known_period(income, as_of_too_early.date().isoformat()) == pd.Timestamp("2022-12-31")


def test_latest_known_period_none_before_earliest_report(sample_history):
    income = sample_history["income"]
    assert _latest_known_period(income, "2020-01-01") is None


def test_latest_known_period_none_for_empty_or_missing_statement():
    assert _latest_known_period(pd.DataFrame(), "2024-01-01") is None
    assert _latest_known_period(None, "2024-01-01") is None


# ---------------------------------------------------------------------
# get_fundamentals_asof
# ---------------------------------------------------------------------

def test_get_fundamentals_asof_uses_correct_period_and_price(sample_history):
    # Well past the 2022-12-31 period's lag, but before 2023-12-31's.
    as_of = (pd.Timestamp("2022-12-31") + pd.Timedelta(days=REPORTING_LAG_DAYS + 30)).date().isoformat()
    f = get_fundamentals_asof(sample_history, as_of, price=22.0)

    assert isinstance(f, Fundamentals)
    # 2022-12-31 period: EPS=1.10, equity=550, shares=100, debt=200,
    # net_income=110, op_cf=160, capex=-55 -> FCF=105.
    assert f.pe == pytest.approx(22.0 / 1.10)
    assert f.pb == pytest.approx(22.0 / (550.0 / 100.0))
    assert f.roe == pytest.approx(110.0 / 550.0)
    assert f.debt_to_equity == pytest.approx(200.0 / 550.0)
    market_cap = 22.0 * 100.0
    assert f.fcf_yield == pytest.approx(105.0 / market_cap)
    # Prior period (2021-12-31) EPS=1.00 -> growth = (1.10-1.00)/1.00
    assert f.earnings_growth == pytest.approx(0.10)


def test_get_fundamentals_asof_without_price_leaves_price_dependent_fields_none(sample_history):
    as_of = (pd.Timestamp("2022-12-31") + pd.Timedelta(days=REPORTING_LAG_DAYS + 30)).date().isoformat()
    f = get_fundamentals_asof(sample_history, as_of, price=None)

    assert f.pe is None
    assert f.pb is None
    assert f.fcf_yield is None
    # Price-independent metrics are unaffected.
    assert f.roe == pytest.approx(110.0 / 550.0)
    assert f.debt_to_equity == pytest.approx(200.0 / 550.0)


def test_get_fundamentals_asof_none_when_date_predates_history(sample_history):
    assert get_fundamentals_asof(sample_history, "2020-01-01", price=10.0) is None


def test_get_fundamentals_asof_none_for_empty_history():
    assert get_fundamentals_asof(None, "2024-01-01", price=10.0) is None
    assert get_fundamentals_asof({"income": pd.DataFrame(), "balance_sheet": pd.DataFrame(),
                                   "cashflow": pd.DataFrame()}, "2024-01-01", price=10.0) is None


def test_get_fundamentals_asof_first_period_has_no_prior_growth(sample_history):
    # as_of right at the earliest (2021-12-31) period's lag boundary --
    # no prior period exists, so earnings_growth must be None, not an error.
    as_of = (pd.Timestamp("2021-12-31") + pd.Timedelta(days=REPORTING_LAG_DAYS)).date().isoformat()
    f = get_fundamentals_asof(sample_history, as_of, price=10.0)
    assert f.earnings_growth is None
    assert f.roe == pytest.approx(100.0 / 500.0)


# ---------------------------------------------------------------------
# build_fundamentals_by_ticker_asof
# ---------------------------------------------------------------------

def _price_df(dates, closes):
    return pd.DataFrame({"Close": closes}, index=pd.to_datetime(dates))


def test_build_fundamentals_by_ticker_asof_uses_latest_price_on_or_before_date(sample_history):
    history_by_ticker = {"AAA": sample_history}
    price_data = {
        "AAA": _price_df(
            ["2023-06-01", "2023-06-02", "2023-06-05"],
            [20.0, 21.0, 999.0],  # 999.0 is AFTER as_of_date and must never be used
        ),
    }
    as_of = "2023-06-02"  # well past 2022-12-31's lag, before 2023-06-05
    result = build_fundamentals_by_ticker_asof(history_by_ticker, as_of, price_data)

    assert "AAA" in result
    f = result["AAA"]
    assert f.ticker == "AAA"
    # price used should be 21.0 (2023-06-02's own close), not 999.0 from a later date.
    assert f.pe == pytest.approx(21.0 / 1.10)


def test_build_fundamentals_by_ticker_asof_excludes_missing_history_but_keeps_tickers_without_price(sample_history):
    history_by_ticker = {
        "AAA": sample_history,
        "BBB": None,  # fetch failure -- must be skipped, not crash
        "CCC": sample_history,
    }
    price_data = {
        "AAA": _price_df(["2023-06-01"], [20.0]),
        # CCC's price history starts AFTER as_of_date -> no eligible price,
        # but it still has statement history, so it's included with
        # price-dependent fields left None (not excluded outright).
        "CCC": _price_df(["2030-01-01"], [50.0]),
    }
    as_of = "2023-06-02"
    result = build_fundamentals_by_ticker_asof(history_by_ticker, as_of, price_data)

    assert set(result.keys()) == {"AAA", "CCC"}
    assert result["AAA"].pe is not None
    assert result["CCC"].pe is None
    assert result["CCC"].roe is not None


def test_build_fundamentals_by_ticker_asof_excludes_date_too_early_for_any_ticker(sample_history):
    history_by_ticker = {"AAA": sample_history}
    price_data = {"AAA": _price_df(["2019-01-01"], [15.0])}
    result = build_fundamentals_by_ticker_asof(history_by_ticker, "2020-01-01", price_data)
    assert result == {}


# ---------------------------------------------------------------------
# fetch_statement_history (network boundary -- monkeypatched, no real calls)
# ---------------------------------------------------------------------

class _FakeTicker:
    def __init__(self, ticker, financials=None, balance_sheet=None, cashflow=None, raise_error=False):
        self._financials = financials
        self._balance_sheet = balance_sheet
        self._cashflow = cashflow
        self._raise_error = raise_error

    @property
    def financials(self):
        if self._raise_error:
            raise RuntimeError("network error")
        return self._financials

    @property
    def balance_sheet(self):
        return self._balance_sheet

    @property
    def cashflow(self):
        return self._cashflow


def test_fetch_statement_history_returns_none_on_all_empty(monkeypatch):
    import core.fundamentals_history as fh

    monkeypatch.setattr(fh.yf, "Ticker", lambda ticker: _FakeTicker(
        ticker, financials=pd.DataFrame(), balance_sheet=pd.DataFrame(), cashflow=pd.DataFrame(),
    ))
    assert fetch_statement_history("NOPE") is None


def test_fetch_statement_history_returns_none_on_exception(monkeypatch):
    import core.fundamentals_history as fh

    monkeypatch.setattr(fh.yf, "Ticker", lambda ticker: _FakeTicker(ticker, raise_error=True))
    assert fetch_statement_history("ERR") is None


def test_fetch_statement_history_returns_data_when_available(sample_history, monkeypatch):
    import core.fundamentals_history as fh

    monkeypatch.setattr(fh.yf, "Ticker", lambda ticker: _FakeTicker(
        ticker, financials=sample_history["income"],
        balance_sheet=sample_history["balance_sheet"],
        cashflow=sample_history["cashflow"],
    ))
    result = fetch_statement_history("AAA")
    assert result is not None
    assert list(result["income"].columns) == list(sample_history["income"].columns)