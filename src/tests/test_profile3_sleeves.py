"""
tests/test_profile3_sleeves.py

Unit tests for profiles/profile_3/sleeves.py. Synthetic, deterministic
data throughout -- no network calls, no real cache/state files touched
(tmp_path is used for anything that reads/writes disk, and momentum's
expensive cache is disabled via momentum_kwargs={"use_cache": False}).

Run with: pytest tests/test_profile3_sleeves.py -v
"""

import numpy as np
import pandas as pd

from profiles.profile_3.factors import FORMATION_LOOKBACK_DAYS
from profiles.profile_3.sleeves import (
    SLEEVE_NAMES,
    SLEEVE_CONFIGS,
    SLEEVE_WEIGHT_IN_PORTFOLIO,
    load_sleeve_state,
    save_sleeve_state,
    sleeve_needs_rebalance,
    select_sleeve_members,
    run_sleeves,
    combine_sleeves,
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


def _make_price_df(closes):
    index = pd.bdate_range("2024-01-01", periods=len(closes))
    return pd.DataFrame({"Close": closes}, index=index)


def _make_synthetic_universe(rng, n_tickers=15, n_days=FORMATION_LOOKBACK_DAYS + 70):
    """Builds a matched set of price_data + fundamentals_by_ticker for
    the same n_tickers, with real cross-sectional variance in every
    input so z-scoring/ranking is always well-defined."""
    price_data = {}
    fundamentals = {}
    for i in range(n_tickers):
        drift = rng.uniform(-0.0005, 0.0015)
        closes = 100 * np.cumprod(1 + rng.normal(drift, 0.01, n_days))
        ticker = f"T{i}"
        price_data[ticker] = _make_price_df(closes)
        fundamentals[ticker] = FakeFundamentals(
            ticker,
            pe=rng.uniform(5, 40),
            pb=rng.uniform(0.5, 10),
            roe=rng.uniform(0.0, 0.3),
            debt_to_equity=rng.uniform(0.1, 3.0),
            fcf_yield=rng.uniform(-0.02, 0.1),
            earnings_growth=rng.uniform(-0.1, 0.25),
        )
    market_returns = pd.Series(rng.normal(0.0003, 0.008, n_days))
    as_of_date = price_data["T0"].index.max()
    return price_data, fundamentals, market_returns, as_of_date


# ---------------------------------------------------------------------
# State persistence
# ---------------------------------------------------------------------

def test_load_sleeve_state_missing_file_returns_default(tmp_path):
    state = load_sleeve_state(tmp_path / "does_not_exist.json")
    assert set(state.keys()) == set(SLEEVE_NAMES)
    for name in SLEEVE_NAMES:
        assert state[name]["last_rebalanced"] is None
        assert state[name]["holdings"] == {}


def test_load_sleeve_state_corrupt_file_returns_default(tmp_path):
    path = tmp_path / "corrupt.json"
    path.write_text("not valid json {{{")
    state = load_sleeve_state(path)
    assert set(state.keys()) == set(SLEEVE_NAMES)
    assert state["momentum"]["last_rebalanced"] is None


def test_save_and_load_sleeve_state_round_trips(tmp_path):
    path = tmp_path / "sleeve_state.json"
    state = load_sleeve_state(path)
    state["value"]["last_rebalanced"] = "2026-01-01T00:00:00"
    state["value"]["holdings"] = {"AAPL": 0.5, "MSFT": 0.5}

    save_sleeve_state(state, path)
    reloaded = load_sleeve_state(path)

    assert reloaded["value"]["last_rebalanced"] == "2026-01-01T00:00:00"
    assert reloaded["value"]["holdings"] == {"AAPL": 0.5, "MSFT": 0.5}
    # Untouched sleeves still come back as defaults.
    assert reloaded["momentum"]["holdings"] == {}


# ---------------------------------------------------------------------
# Rebalance-clock logic
# ---------------------------------------------------------------------

def test_sleeve_needs_rebalance_true_when_never_rebalanced(tmp_path):
    state = load_sleeve_state(tmp_path / "missing.json")
    assert sleeve_needs_rebalance("momentum", state, as_of_date="2026-01-01")


def test_sleeve_needs_rebalance_false_within_interval(tmp_path):
    state = load_sleeve_state(tmp_path / "missing.json")
    state["momentum"]["last_rebalanced"] = "2026-01-01T00:00:00"
    interval = SLEEVE_CONFIGS["momentum"]["rebalance_interval_days"]
    just_inside = pd.Timestamp("2026-01-01") + pd.Timedelta(days=interval - 5)
    assert not sleeve_needs_rebalance("momentum", state, as_of_date=just_inside)


def test_sleeve_needs_rebalance_true_once_interval_elapsed(tmp_path):
    state = load_sleeve_state(tmp_path / "missing.json")
    state["momentum"]["last_rebalanced"] = "2026-01-01T00:00:00"
    interval = SLEEVE_CONFIGS["momentum"]["rebalance_interval_days"]
    past_due = pd.Timestamp("2026-01-01") + pd.Timedelta(days=interval + 5)
    assert sleeve_needs_rebalance("momentum", state, as_of_date=past_due)


def test_sleeve_needs_rebalance_force_overrides_clock(tmp_path):
    state = load_sleeve_state(tmp_path / "missing.json")
    state["momentum"]["last_rebalanced"] = pd.Timestamp("2026-01-01").isoformat()
    # Only one day later -- well within the interval -- but force=True.
    assert sleeve_needs_rebalance(
        "momentum", state, as_of_date="2026-01-02", force=True,
    )


# ---------------------------------------------------------------------
# select_sleeve_members
# ---------------------------------------------------------------------

def test_select_sleeve_members_picks_top_fraction_and_equal_weights():
    scores = pd.Series({f"T{i}": float(i) for i in range(10)})  # T9 highest
    selected = select_sleeve_members(scores, top_frac=0.3)

    assert len(selected) == 3  # 30% of 10
    assert set(selected.keys()) == {"T7", "T8", "T9"}
    assert all(abs(w - 1.0 / 3) < 1e-9 for w in selected.values())


def test_select_sleeve_members_excludes_nan_scores():
    scores = pd.Series({"A": 1.0, "B": np.nan, "C": 2.0, "D": np.nan})
    selected = select_sleeve_members(scores, top_frac=1.0)
    assert set(selected.keys()) == {"A", "C"}


def test_select_sleeve_members_all_nan_returns_empty():
    scores = pd.Series({"A": np.nan, "B": np.nan})
    selected = select_sleeve_members(scores, top_frac=0.5)
    assert selected == {}


# ---------------------------------------------------------------------
# run_sleeves (integration across all four sleeves)
# ---------------------------------------------------------------------

def test_run_sleeves_first_run_rebalances_everything(tmp_path):
    rng = np.random.default_rng(100)
    price_data, fundamentals, market_returns, as_of_date = _make_synthetic_universe(rng)

    state = load_sleeve_state(tmp_path / "missing.json")  # fresh default state
    updated_state, diagnostics = run_sleeves(
        fundamentals, price_data, market_returns, as_of_date,
        state=state, momentum_kwargs={"use_cache": False},
    )

    for name in SLEEVE_NAMES:
        assert diagnostics[name]["rebalanced"] is True
        assert len(updated_state[name]["holdings"]) > 0
        assert updated_state[name]["last_rebalanced"] is not None
        assert isinstance(diagnostics[name]["raw_scores"], pd.Series)


def test_run_sleeves_second_run_same_date_does_not_rerebalance(tmp_path):
    rng = np.random.default_rng(101)
    price_data, fundamentals, market_returns, as_of_date = _make_synthetic_universe(rng)

    state = load_sleeve_state(tmp_path / "missing.json")
    state, _ = run_sleeves(
        fundamentals, price_data, market_returns, as_of_date,
        state=state, momentum_kwargs={"use_cache": False},
    )
    holdings_after_first_run = {name: dict(state[name]["holdings"]) for name in SLEEVE_NAMES}

    # Run again on the exact same as_of_date -- no sleeve's interval has
    # elapsed, so nothing should rebalance and holdings should be identical.
    state, diagnostics = run_sleeves(
        fundamentals, price_data, market_returns, as_of_date,
        state=state, momentum_kwargs={"use_cache": False},
    )

    for name in SLEEVE_NAMES:
        assert diagnostics[name]["rebalanced"] is False
        assert state[name]["holdings"] == holdings_after_first_run[name]
        # Raw scores are still computed every cycle even when not rebalanced.
        assert isinstance(diagnostics[name]["raw_scores"], pd.Series)


def test_run_sleeves_force_rebalance_overrides_clock(tmp_path):
    rng = np.random.default_rng(102)
    price_data, fundamentals, market_returns, as_of_date = _make_synthetic_universe(rng)

    state = load_sleeve_state(tmp_path / "missing.json")
    state, _ = run_sleeves(
        fundamentals, price_data, market_returns, as_of_date,
        state=state, momentum_kwargs={"use_cache": False},
    )

    state, diagnostics = run_sleeves(
        fundamentals, price_data, market_returns, as_of_date,
        state=state, momentum_kwargs={"use_cache": False},
        force_rebalance=["value"],
    )

    assert diagnostics["value"]["rebalanced"] is True
    assert diagnostics["momentum"]["rebalanced"] is False
    assert diagnostics["quality"]["rebalanced"] is False
    assert diagnostics["low_vol"]["rebalanced"] is False


# ---------------------------------------------------------------------
# combine_sleeves
# ---------------------------------------------------------------------

def test_combine_sleeves_sums_contributions_across_sleeves():
    state = {
        "value":    {"last_rebalanced": None, "holdings": {"A": 0.5, "B": 0.5}},
        "quality":  {"last_rebalanced": None, "holdings": {"A": 1.0}},
        "momentum": {"last_rebalanced": None, "holdings": {"C": 1.0}},
        "low_vol":  {"last_rebalanced": None, "holdings": {}},
    }
    combined = combine_sleeves(state)

    expected_a = SLEEVE_WEIGHT_IN_PORTFOLIO * 0.5 + SLEEVE_WEIGHT_IN_PORTFOLIO * 1.0
    expected_b = SLEEVE_WEIGHT_IN_PORTFOLIO * 0.5
    expected_c = SLEEVE_WEIGHT_IN_PORTFOLIO * 1.0

    assert abs(combined["A"] - expected_a) < 1e-9
    assert abs(combined["B"] - expected_b) < 1e-9
    assert abs(combined["C"] - expected_c) < 1e-9


def test_combine_sleeves_sums_to_one_when_every_sleeve_fully_allocated():
    state = {
        "value":    {"last_rebalanced": None, "holdings": {"A": 1.0}},
        "quality":  {"last_rebalanced": None, "holdings": {"B": 1.0}},
        "momentum": {"last_rebalanced": None, "holdings": {"C": 1.0}},
        "low_vol":  {"last_rebalanced": None, "holdings": {"D": 1.0}},
    }
    combined = combine_sleeves(state)
    assert abs(sum(combined.values()) - 1.0) < 1e-9


def test_combine_sleeves_empty_state_returns_empty():
    state = {name: {"last_rebalanced": None, "holdings": {}} for name in SLEEVE_NAMES}
    combined = combine_sleeves(state)
    assert combined == {}


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])