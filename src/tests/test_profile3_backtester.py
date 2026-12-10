"""
tests/test_profile3_backtester.py

Focused tests for the new pure logic in profiles/profile_3/backtester.py
-- rebalance-date selection and the periodicity-aware Sharpe calc. The
rest of the module (replay_profile3) is mostly reused, already-tested
live functions (run_sleeves, size_portfolio, runner.py's compute_*)
wired together with day-by-day truncation, which is best validated by
actually running a backtest rather than mocking the whole chain here.
"""

import pandas as pd
import pytest

from profiles.profile_3.backtester import (
    _rebalance_dates, _periods_per_year, _sharpe_profile3,
)


@pytest.fixture
def three_week_calendar():
    # 15 consecutive business days spanning 3 ISO weeks.
    return pd.bdate_range("2024-01-01", periods=15)  # Mon 2024-01-01 .. Fri 2024-01-19


def test_rebalance_dates_daily_returns_every_trading_day(three_week_calendar):
    dates = _rebalance_dates(three_week_calendar, start_date=pd.Timestamp("2024-01-01").date(),
                              end_date=pd.Timestamp("2024-01-19").date(), step="daily")
    assert len(dates) == 15


def test_rebalance_dates_weekly_returns_one_per_calendar_week(three_week_calendar):
    dates = _rebalance_dates(three_week_calendar, start_date=pd.Timestamp("2024-01-01").date(),
                              end_date=pd.Timestamp("2024-01-19").date(), step="weekly")
    # 2024-01-01 (Mon) through 2024-01-19 (Fri) spans ISO weeks 1, 2, 3.
    assert len(dates) == 3
    assert list(dates.date) == [pd.Timestamp("2024-01-01").date(),
                                 pd.Timestamp("2024-01-08").date(),
                                 pd.Timestamp("2024-01-15").date()]


def test_rebalance_dates_respects_start_and_end_bounds(three_week_calendar):
    dates = _rebalance_dates(three_week_calendar, start_date=pd.Timestamp("2024-01-10").date(),
                              end_date=pd.Timestamp("2024-01-12").date(), step="daily")
    assert all(pd.Timestamp("2024-01-10").date() <= d.date() <= pd.Timestamp("2024-01-12").date()
               for d in dates)


def test_rebalance_dates_rejects_unknown_step(three_week_calendar):
    with pytest.raises(ValueError):
        _rebalance_dates(three_week_calendar, start_date=pd.Timestamp("2024-01-01").date(),
                          end_date=pd.Timestamp("2024-01-19").date(), step="monthly")


def test_periods_per_year():
    assert _periods_per_year("daily") == 252
    assert _periods_per_year("weekly") == 52


def test_sharpe_profile3_zero_on_zero_variance():
    assert _sharpe_profile3([0.01, 0.01, 0.01], periods_per_year=52) == 0.0


def test_sharpe_profile3_annualizes_by_given_periods_per_year():
    returns = [0.02, -0.01, 0.015, -0.005, 0.01]
    weekly = _sharpe_profile3(returns, periods_per_year=52)
    daily = _sharpe_profile3(returns, periods_per_year=252)
    # Same return series, different annualization factor -- daily must
    # scale up by sqrt(252/52), not equal the weekly figure.
    assert daily == pytest.approx(weekly * (252 / 52) ** 0.5)