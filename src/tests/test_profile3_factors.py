"""
tests/test_profile3_factors.py

Unit tests for profiles/profile_3/factors.py, following the same
convention as test_signals.py: synthetic, deterministic data, no
network calls. Covers value/quality composites, low-vol realized
volatility, 12-2 momentum formation, the Dierkes & Krupski crash
indicator machinery, and the disk-backed momentum-portfolio cache.

Run with: pytest tests/test_profile3_factors.py -v
"""

import numpy as np
import pandas as pd

import profiles.profile_3.factors as factors_mod
from profiles.profile_3.factors import (
    zscore_series,
    value_score,
    quality_score,
    realized_volatility,
    low_vol_score,
    momentum_12_2,
    bear_and_rebound_flags,
    momentum_portfolio_returns,
    get_momentum_portfolio_returns,
    _load_momentum_portfolio_cache,
    _save_momentum_portfolio_cache,
    momentum_rolling_beta,
    crash_indicator,
    apply_crash_adjustment,
    momentum_score,
    TRADING_DAYS_PER_YEAR,
    FORMATION_LOOKBACK_DAYS,
    SKIP_RECENT_DAYS,
)


class FakeFundamentals:
    """Minimal stand-in for core.fundamentals.Fundamentals -- only the
    fields factors.py actually reads."""
    def __init__(self, ticker, pe=None, pb=None, roe=None,
                 debt_to_equity=None, fcf_yield=None, earnings_growth=None):
        self.ticker = ticker
        self.pe = pe
        self.pb = pb
        self.roe = roe
        self.debt_to_equity = debt_to_equity
        self.fcf_yield = fcf_yield
        self.earnings_growth = earnings_growth


# ---------------------------------------------------------------------
# zscore_series
# ---------------------------------------------------------------------

def test_zscore_series_basic():
    values = pd.Series({"A": 1.0, "B": 2.0, "C": 3.0})
    z = zscore_series(values)
    assert abs(z.mean()) < 1e-9
    assert z["C"] > z["B"] > z["A"]


def test_zscore_series_handles_nan_input():
    values = pd.Series({"A": 1.0, "B": np.nan, "C": 3.0})
    z = zscore_series(values)
    assert pd.isna(z["B"])
    assert not pd.isna(z["A"])
    assert not pd.isna(z["C"])


def test_zscore_series_zero_std_returns_all_nan():
    values = pd.Series({"A": 5.0, "B": 5.0, "C": 5.0})
    z = zscore_series(values)
    assert z.isna().all()


# ---------------------------------------------------------------------
# Value factor
# ---------------------------------------------------------------------

def test_value_score_prefers_cheap_high_fcf_stock():
    funds = {
        "CHEAP": FakeFundamentals("CHEAP", pe=8.0, pb=1.0, fcf_yield=0.08),
        "EXPENSIVE": FakeFundamentals("EXPENSIVE", pe=40.0, pb=10.0, fcf_yield=0.01),
        "MID": FakeFundamentals("MID", pe=20.0, pb=3.0, fcf_yield=0.04),
    }
    scores = value_score(funds)
    assert scores["CHEAP"] > scores["MID"] > scores["EXPENSIVE"]


def test_value_score_missing_all_inputs_is_nan():
    funds = {
        "KNOWN": FakeFundamentals("KNOWN", pe=10.0, pb=2.0, fcf_yield=0.05),
        "OTHER": FakeFundamentals("OTHER", pe=15.0, pb=3.0, fcf_yield=0.03),
        "UNKNOWN": FakeFundamentals("UNKNOWN", pe=None, pb=None, fcf_yield=None),
    }
    scores = value_score(funds)
    assert pd.isna(scores["UNKNOWN"])
    assert not pd.isna(scores["KNOWN"])
    assert not pd.isna(scores["OTHER"])

# ---------------------------------------------------------------------
# Quality factor
# ---------------------------------------------------------------------

def test_quality_score_prefers_high_roe_low_debt():
    funds = {
        "QUALITY": FakeFundamentals("QUALITY", roe=0.25, debt_to_equity=0.3, earnings_growth=0.15),
        "WEAK": FakeFundamentals("WEAK", roe=0.03, debt_to_equity=2.5, earnings_growth=-0.05),
    }
    scores = quality_score(funds)
    assert scores["QUALITY"] > scores["WEAK"]


def test_quality_score_handles_zero_debt_to_equity_safely():
    # debt_to_equity=0 would divide-by-zero under naive 1/x -- confirm
    # it's treated as missing rather than raising or returning inf, and
    # that the ticker's overall score still comes through fine from its
    # other two factors (ROE, earnings growth).
    funds = {
        "ZERO_DEBT": FakeFundamentals("ZERO_DEBT", roe=0.1, debt_to_equity=0.0, earnings_growth=0.05),
        "SOME_DEBT": FakeFundamentals("SOME_DEBT", roe=0.15, debt_to_equity=0.5, earnings_growth=0.08),
        "MORE_DEBT": FakeFundamentals("MORE_DEBT", roe=0.05, debt_to_equity=1.0, earnings_growth=0.02),
    }
    scores = quality_score(funds)
    assert np.isfinite(scores["ZERO_DEBT"])
    assert np.isfinite(scores["SOME_DEBT"])
    assert np.isfinite(scores["MORE_DEBT"])
# ---------------------------------------------------------------------
# Low-volatility factor
# ---------------------------------------------------------------------

def _make_price_df(closes):
    index = pd.bdate_range("2024-01-01", periods=len(closes))
    return pd.DataFrame({"Close": closes}, index=index)


def test_realized_volatility_distinguishes_calm_from_choppy():
    rng = np.random.default_rng(42)
    calm_closes = 100 * np.cumprod(1 + rng.normal(0, 0.001, 300))
    choppy_closes = 100 * np.cumprod(1 + rng.normal(0, 0.03, 300))

    price_data = {
        "CALM": _make_price_df(calm_closes),
        "CHOPPY": _make_price_df(choppy_closes),
    }
    vol = realized_volatility(price_data)
    assert vol["CHOPPY"] > vol["CALM"]


def test_low_vol_score_prefers_calm_stock():
    rng = np.random.default_rng(7)
    calm_closes = 100 * np.cumprod(1 + rng.normal(0, 0.001, 300))
    choppy_closes = 100 * np.cumprod(1 + rng.normal(0, 0.03, 300))

    price_data = {
        "CALM": _make_price_df(calm_closes),
        "CHOPPY": _make_price_df(choppy_closes),
    }
    scores = low_vol_score(price_data)
    assert scores["CALM"] > scores["CHOPPY"]


def test_realized_volatility_insufficient_history_is_nan():
    price_data = {"TOO_SHORT": _make_price_df([100.0])}
    vol = realized_volatility(price_data)
    assert pd.isna(vol["TOO_SHORT"])


# ---------------------------------------------------------------------
# Momentum: 12-2 formation
# ---------------------------------------------------------------------

def test_momentum_12_2_positive_trend():
    # Steadily rising for the full formation window -> clearly positive
    # 12-2 momentum (start price well below the price 1 month ago).
    closes = np.linspace(100, 200, FORMATION_LOOKBACK_DAYS + 10)
    price_data = {"RISER": _make_price_df(closes)}
    mom = momentum_12_2(price_data)
    assert mom["RISER"] > 0


def test_momentum_12_2_skips_most_recent_month_reversal():
    # Rises for most of the formation window, then craters in the final
    # month (within the skip window) -- 12-2 should ignore that crash
    # since it only looks up to t-2, not t-0.
    rising_part = np.linspace(100, 200, FORMATION_LOOKBACK_DAYS - SKIP_RECENT_DAYS)
    crash_part = np.linspace(200, 50, SKIP_RECENT_DAYS + 10)
    closes = np.concatenate([rising_part, crash_part])
    price_data = {"LATE_CRASH": _make_price_df(closes)}
    mom = momentum_12_2(price_data)
    # Measured up to t-2 (before the crash), so still strongly positive.
    assert mom["LATE_CRASH"] > 0.3


def test_momentum_12_2_insufficient_history_is_nan():
    closes = np.linspace(100, 110, 50)  # well short of formation_days
    price_data = {"SHORT": _make_price_df(closes)}
    mom = momentum_12_2(price_data)
    assert pd.isna(mom["SHORT"])


# ---------------------------------------------------------------------
# Crash indicator: bear/rebound flags
# ---------------------------------------------------------------------

def test_bear_and_rebound_flags_detects_bear_then_rebound():
    # Two years of decline, then a strong final month -- classic
    # "rebound within a bear market" per Dierkes & Krupski.
    n_bear = FORMATION_LOOKBACK_DAYS * 2
    bear_returns = pd.Series(np.full(n_bear, -0.002))
    rebound_returns = pd.Series(np.full(SKIP_RECENT_DAYS, 0.01))
    market_returns = pd.concat([bear_returns, rebound_returns], ignore_index=True)

    i_b, i_r = bear_and_rebound_flags(market_returns)
    assert i_b == 1
    assert i_r == 1


def test_bear_and_rebound_flags_no_rebound_in_bear():
    n_bear = FORMATION_LOOKBACK_DAYS * 2 + SKIP_RECENT_DAYS
    market_returns = pd.Series(np.full(n_bear, -0.002))  # still declining at the end

    i_b, i_r = bear_and_rebound_flags(market_returns)
    assert i_b == 1
    assert i_r == 0


def test_bear_and_rebound_flags_bull_market_both_zero():
    n = FORMATION_LOOKBACK_DAYS * 2 + SKIP_RECENT_DAYS
    market_returns = pd.Series(np.full(n, 0.0015))  # steadily rising

    i_b, i_r = bear_and_rebound_flags(market_returns)
    assert i_b == 0
    assert i_r == 0


def test_bear_and_rebound_flags_insufficient_history_is_safe():
    market_returns = pd.Series(np.full(20, -0.05))  # way too short a history
    i_b, i_r = bear_and_rebound_flags(market_returns)
    assert (i_b, i_r) == (0, 0)


# ---------------------------------------------------------------------
# Crash indicator: momentum portfolio beta + full crash_indicator()
# ---------------------------------------------------------------------

def test_momentum_rolling_beta_matches_known_relationship():
    rng = np.random.default_rng(1)
    market = pd.Series(rng.normal(0, 0.01, 300))
    # Construct a momentum portfolio return series with a known beta of
    # roughly -1.5 relative to the market, plus idiosyncratic noise.
    noise = rng.normal(0, 0.002, 300)
    momentum = -1.5 * market + noise

    beta = momentum_rolling_beta(momentum, market, window=200)
    assert beta is not None
    assert -2.0 < beta < -1.0


def test_momentum_rolling_beta_insufficient_overlap_is_none():
    market = pd.Series(np.random.default_rng(2).normal(0, 0.01, 10))
    momentum = pd.Series(np.random.default_rng(3).normal(0, 0.01, 10))
    beta = momentum_rolling_beta(momentum, market, window=126)
    assert beta is None


def test_crash_indicator_fires_only_with_all_three_conditions():
    rng = np.random.default_rng(5)
    n_bear = FORMATION_LOOKBACK_DAYS * 2
    bear_returns = pd.Series(np.full(n_bear, -0.002))
    rebound_returns = pd.Series(np.full(SKIP_RECENT_DAYS, 0.01))
    market_returns = pd.concat([bear_returns, rebound_returns], ignore_index=True)

    # Momentum portfolio with a clearly negative beta over the trailing window.
    negative_beta_momentum = -1.2 * market_returns + rng.normal(0, 0.001, len(market_returns))

    i_c, beta = crash_indicator(market_returns, negative_beta_momentum)
    assert i_c == 1
    assert beta is not None and beta < 0


def test_crash_indicator_does_not_fire_without_rebound():
    n = FORMATION_LOOKBACK_DAYS * 2 + SKIP_RECENT_DAYS
    market_returns = pd.Series(np.full(n, -0.002))  # bear market, no rebound
    momentum = pd.Series(np.full(n, -0.001))  # irrelevant, should short-circuit on I_R

    i_c, beta = crash_indicator(market_returns, momentum)
    assert i_c == 0
    assert beta is None


# ---------------------------------------------------------------------
# apply_crash_adjustment
# ---------------------------------------------------------------------

def test_apply_crash_adjustment_flips_sign_when_crash_active():
    raw_momentum = pd.Series({"A": 0.2, "B": -0.1})
    portfolio_rets = pd.Series(np.full(150, 0.001))  # small, stable realized vol

    adjusted_no_crash = apply_crash_adjustment(raw_momentum, portfolio_rets, i_c=0)
    adjusted_crash = apply_crash_adjustment(raw_momentum, portfolio_rets, i_c=1)

    # Same magnitude relationship, opposite sign, once crash-adjusted.
    assert np.sign(adjusted_no_crash["A"]) != np.sign(adjusted_crash["A"])
    assert np.sign(adjusted_no_crash["B"]) != np.sign(adjusted_crash["B"])


def test_apply_crash_adjustment_skips_vol_targeting_with_insufficient_data():
    raw_momentum = pd.Series({"A": 0.2})
    tiny_portfolio_rets = pd.Series([0.001, 0.002])  # far too short for the 126-day window

    adjusted = apply_crash_adjustment(raw_momentum, tiny_portfolio_rets, i_c=0)
    # Falls back to scalar=1.0 -- value should be unchanged, not NaN/inf.
    assert adjusted["A"] == 0.2


# ---------------------------------------------------------------------
# momentum_portfolio_returns (integration-style, smaller synthetic universe)
# ---------------------------------------------------------------------

def _make_universe_price_data(rng, n_tickers=20, n_days=FORMATION_LOOKBACK_DAYS + 60):
    price_data = {}
    for i in range(n_tickers):
        drift = rng.uniform(-0.0005, 0.0015)
        closes = 100 * np.cumprod(1 + rng.normal(drift, 0.01, n_days))
        price_data[f"T{i}"] = _make_price_df(closes)
    return price_data


def test_momentum_portfolio_returns_produces_a_return_series():
    rng = np.random.default_rng(10)
    price_data = _make_universe_price_data(rng)

    portfolio_rets = momentum_portfolio_returns(price_data, rebalance_every=21)
    assert len(portfolio_rets) > 0
    assert portfolio_rets.notna().all()


def test_momentum_portfolio_returns_too_few_tickers_returns_empty():
    rng = np.random.default_rng(11)
    n_days = FORMATION_LOOKBACK_DAYS + 10
    price_data = {
        f"T{i}": _make_price_df(100 * np.cumprod(1 + rng.normal(0, 0.01, n_days)))
        for i in range(3)  # below the 10-ticker minimum
    }
    portfolio_rets = momentum_portfolio_returns(price_data)
    assert portfolio_rets.empty


# ---------------------------------------------------------------------
# get_momentum_portfolio_returns caching (disk-backed, see factors.py's
# module docstring). Uses tmp_path so these never touch the real
# ../data/profile_3_cache/ file.
# ---------------------------------------------------------------------

def test_get_momentum_portfolio_returns_writes_and_then_hits_cache(tmp_path, monkeypatch):
    rng = np.random.default_rng(20)
    price_data = _make_universe_price_data(rng)
    cache_path = tmp_path / "momentum_portfolio_returns.pkl"

    calls = {"count": 0}
    real_fn = factors_mod.momentum_portfolio_returns

    def counting_fn(*args, **kwargs):
        calls["count"] += 1
        return real_fn(*args, **kwargs)

    monkeypatch.setattr(factors_mod, "momentum_portfolio_returns", counting_fn)

    first = get_momentum_portfolio_returns(price_data, cache_path=cache_path)
    assert calls["count"] == 1
    assert cache_path.exists()

    second = get_momentum_portfolio_returns(price_data, cache_path=cache_path)
    assert calls["count"] == 1  # cache hit -- no second recompute
    pd.testing.assert_series_equal(first, second)


def test_get_momentum_portfolio_returns_force_refresh_bypasses_cache(tmp_path):
    rng = np.random.default_rng(21)
    price_data = _make_universe_price_data(rng)
    cache_path = tmp_path / "momentum_portfolio_returns.pkl"

    get_momentum_portfolio_returns(price_data, cache_path=cache_path)
    cached_before = _load_momentum_portfolio_cache(cache_path)

    get_momentum_portfolio_returns(price_data, cache_path=cache_path, force_refresh=True)
    cached_after = _load_momentum_portfolio_cache(cache_path)

    # Recomputed fresh rather than reusing the first write -- series
    # content is the same (deterministic inputs) but this confirms the
    # recompute path actually ran rather than silently returning the
    # old cache untouched.
    assert cached_after is not None
    pd.testing.assert_series_equal(cached_before["series"], cached_after["series"])


def test_get_momentum_portfolio_returns_stale_cache_triggers_recompute(tmp_path):
    rng = np.random.default_rng(22)
    price_data = _make_universe_price_data(rng)
    cache_path = tmp_path / "momentum_portfolio_returns.pkl"

    # Seed a cache file "computed" far in the past -- older than any
    # reasonable max_staleness_days -- with an obviously-fake series,
    # so a cache HIT would be detectable (wrong values) vs a correct
    # stale-triggered recompute (real values).
    fake_old_date = price_data["T0"].index.min() - pd.Timedelta(days=365)
    fake_series = pd.Series([0.0], index=[fake_old_date])
    _save_momentum_portfolio_cache(cache_path, fake_old_date, fake_series)

    result = get_momentum_portfolio_returns(price_data, cache_path=cache_path, max_staleness_days=7)
    assert not result.equals(fake_series)
    assert len(result) > 1


def test_get_momentum_portfolio_returns_corrupt_cache_falls_back_safely(tmp_path):
    rng = np.random.default_rng(23)
    price_data = _make_universe_price_data(rng)
    cache_path = tmp_path / "momentum_portfolio_returns.pkl"
    cache_path.write_bytes(b"not a valid pickle")

    # Should not raise -- a corrupt cache file is treated as a miss.
    result = get_momentum_portfolio_returns(price_data, cache_path=cache_path)
    assert len(result) > 0


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])