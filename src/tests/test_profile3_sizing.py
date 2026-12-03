"""
tests/test_profile3_sizing.py

Unit tests for profiles/profile_3/sizing.py. Synthetic, deterministic
data throughout. fetch_fama_french_factors is always monkeypatched --
these tests never make a real network call -- and tmp_path is used for
every regime-state file, so the real
../data/profile_3_cache/regime_state.json is never touched.

Run with: pytest tests/test_profile3_sizing.py -v
"""

import numpy as np
import pandas as pd
import pytest

import profiles.profile_3.sizing as sizing_mod
from profiles.profile_3.sizing import (
    compute_filtered_probabilities,
    estimate_factor_loadings,
    compute_regime_idiosyncratic_variances,
    build_regime_asset_covariances,
    blend_regime_covariance,
    load_regime_state,
    update_regime_state,
    hrp_weights,
    cap_weights,
)
from profiles.profile_3.gaussian_hmm import fit_gaussian_hmm


# ---------------------------------------------------------------------
# compute_filtered_probabilities
# ---------------------------------------------------------------------

def test_compute_filtered_probabilities_are_valid_distributions():
    rng = np.random.default_rng(1)
    data = rng.normal(0, 0.01, size=(200, 2))
    model = fit_gaussian_hmm(data, n_states=2, n_iter=50, random_state=1)

    filtered = compute_filtered_probabilities(model, data)

    assert filtered.shape == (200, 2)
    assert np.all(filtered >= -1e-9) and np.all(filtered <= 1 + 1e-9)
    row_sums = filtered.sum(axis=1)
    np.testing.assert_allclose(row_sums, 1.0, atol=1e-6)


# ---------------------------------------------------------------------
# estimate_factor_loadings
# ---------------------------------------------------------------------

def test_estimate_factor_loadings_recovers_known_betas():
    rng = np.random.default_rng(10)
    n = 400
    index = pd.bdate_range("2024-01-01", periods=n)
    factors = pd.DataFrame({
        "Mkt-RF": rng.normal(0.0005, 0.01, n),
        "SMB": rng.normal(0.0001, 0.005, n),
        "HML": rng.normal(0.0001, 0.005, n),
        "RF": np.full(n, 0.00003),
    }, index=index)

    true_alpha = 0.0002
    true_betas = np.array([1.2, 0.3, -0.5])
    noise = rng.normal(0, 0.001, n)
    asset_excess = true_alpha + factors[["Mkt-RF", "SMB", "HML"]].values @ true_betas + noise
    asset_return = asset_excess + factors["RF"].values
    asset_returns_df = pd.DataFrame({"X": asset_return}, index=index)

    alphas, betas, residuals = estimate_factor_loadings(asset_returns_df, factors)

    assert abs(alphas["X"] - true_alpha) < 0.001
    np.testing.assert_allclose(betas["X"].values, true_betas, atol=0.1)
    assert len(residuals) == n


# ---------------------------------------------------------------------
# compute_regime_idiosyncratic_variances
# ---------------------------------------------------------------------

def test_compute_regime_idiosyncratic_variances_falls_back_when_sparse():
    rng = np.random.default_rng(1)
    dates = pd.bdate_range("2024-01-01", periods=100)
    residuals = pd.DataFrame({"A": rng.normal(0, 0.01, 100)}, index=dates)
    regime_series = pd.Series([0] * 95 + [1] * 5, index=dates)

    variances = compute_regime_idiosyncratic_variances(residuals, regime_series, k_regimes=2, min_obs=20)

    pooled_var = residuals["A"].var()
    assert abs(variances[1]["A"] - pooled_var) < 1e-12
    assert np.isfinite(variances[0]["A"])


# ---------------------------------------------------------------------
# build_regime_asset_covariances
# ---------------------------------------------------------------------

def test_build_regime_asset_covariances_matches_manual_formula():
    betas = pd.DataFrame({"A": [1.0, 0.5, 0.2], "B": [0.8, -0.3, 0.1]}, index=["Mkt-RF", "SMB", "HML"])
    alphas = pd.Series({"A": 0.0001, "B": 0.0002})
    idio_variances = {
        0: pd.Series({"A": 0.001, "B": 0.002}),
        1: pd.Series({"A": 0.003, "B": 0.004}),
    }
    factor_means = {0: np.array([0.001, 0.0, 0.0]), 1: np.array([-0.002, 0.001, 0.0])}
    factor_covs = {0: np.eye(3) * 0.0001, 1: np.eye(3) * 0.0005}

    covariances, means = build_regime_asset_covariances(
        betas, alphas, idio_variances, factor_means, factor_covs, k_regimes=2,
    )

    B = betas.values
    expected_cov0 = B.T @ factor_covs[0] @ B + np.diag([0.001, 0.002])
    np.testing.assert_allclose(covariances[0].values, expected_cov0)

    expected_mean1 = alphas.values + B.T @ factor_means[1]
    np.testing.assert_allclose(means[1].values, expected_mean1)


# ---------------------------------------------------------------------
# blend_regime_covariance
# ---------------------------------------------------------------------

def test_blend_regime_covariance_matches_mixture_formula():
    tickers = ["A", "B"]
    cov0 = pd.DataFrame([[0.01, 0.0], [0.0, 0.02]], index=tickers, columns=tickers)
    cov1 = pd.DataFrame([[0.03, 0.0], [0.0, 0.04]], index=tickers, columns=tickers)
    mean0 = pd.Series({"A": 0.001, "B": -0.001})
    mean1 = pd.Series({"A": -0.002, "B": 0.002})
    state_probs = {0: 0.7, 1: 0.3}

    blended = blend_regime_covariance({0: cov0, 1: cov1}, {0: mean0, 1: mean1}, state_probs)

    mu_bar = 0.7 * mean0.values + 0.3 * mean1.values
    expected = 0.7 * cov0.values + 0.3 * cov1.values
    for mean, p in [(mean0, 0.7), (mean1, 0.3)]:
        diff = mean.values - mu_bar
        expected = expected + p * np.outer(diff, diff)

    np.testing.assert_allclose(blended.values, expected)


def test_blend_regime_covariance_returns_none_with_insufficient_states():
    cov0 = pd.DataFrame([[0.01]], index=["A"], columns=["A"])
    result = blend_regime_covariance(
        {0: cov0, 1: None}, {0: pd.Series({"A": 0.0}), 1: None}, {0: 1.0, 1: 0.0},
    )
    assert result is None


# ---------------------------------------------------------------------
# Persistence gating
# ---------------------------------------------------------------------

def test_update_regime_state_first_observation_locks_immediately(tmp_path):
    state = load_regime_state(tmp_path / "missing.json")
    new_state, changed, effective = update_regime_state(state, observed_regime=1)
    assert effective == 1
    assert changed is False
    assert new_state["locked_regime"] == 1


def test_update_regime_state_requires_confirmation_before_flipping(tmp_path):
    state = load_regime_state(tmp_path / "missing.json")
    state, _, _ = update_regime_state(state, observed_regime=0)

    state, changed, effective = update_regime_state(state, observed_regime=1, confirmation_periods=2)
    assert changed is False
    assert effective == 0

    state, changed, effective = update_regime_state(state, observed_regime=1, confirmation_periods=2)
    assert changed is True
    assert effective == 1


def test_update_regime_state_resets_pending_count_on_reversion(tmp_path):
    state = load_regime_state(tmp_path / "missing.json")
    state, _, _ = update_regime_state(state, observed_regime=0)
    state, _, _ = update_regime_state(state, observed_regime=1, confirmation_periods=3)
    state, _, effective = update_regime_state(state, observed_regime=0, confirmation_periods=3)
    assert effective == 0
    assert state["pending_regime"] is None
    assert state["pending_count"] == 0


# ---------------------------------------------------------------------
# hrp_weights
# ---------------------------------------------------------------------

def test_hrp_weights_trivial_single_ticker():
    cov = pd.DataFrame([[0.01]], index=["A"], columns=["A"])
    weights = hrp_weights(cov)
    assert weights == {"A": 1.0}


def test_hrp_weights_two_tickers_sum_to_one():
    cov = pd.DataFrame([[0.01, 0.0], [0.0, 0.04]], index=["A", "B"], columns=["A", "B"])
    weights = hrp_weights(cov)
    assert set(weights.keys()) == {"A", "B"}
    assert abs(sum(weights.values()) - 1.0) < 1e-6
    assert all(w > 0 for w in weights.values())


# ---------------------------------------------------------------------
# cap_weights -- hard per-position risk backstop applied after HRP
# ---------------------------------------------------------------------

def test_cap_weights_leaves_already_compliant_weights_unchanged():
    weights = {"A": 0.3, "B": 0.3, "C": 0.4}
    capped = cap_weights(weights, max_weight=0.5)
    assert capped == {"A": 0.3, "B": 0.3, "C": 0.4}


def test_cap_weights_caps_overweight_name_and_redistributes_excess():
    weights = {"A": 0.6, "B": 0.2, "C": 0.2}
    capped = cap_weights(weights, max_weight=0.4)

    assert capped["A"] == pytest.approx(0.4)
    assert capped["B"] == pytest.approx(0.3)
    assert capped["C"] == pytest.approx(0.3)
    assert abs(sum(capped.values()) - 1.0) < 1e-9


def test_cap_weights_iterates_when_redistribution_creates_new_breach():
    # A is capped first; its excess alone is enough to push B over the
    # cap too, so a second iteration must catch and cap B as well.
    weights = {"A": 0.6, "B": 0.3, "C": 0.06, "D": 0.04}
    capped = cap_weights(weights, max_weight=0.3)

    assert all(w <= 0.3 + 1e-9 for w in capped.values())
    assert abs(sum(capped.values()) - 1.0) < 1e-9
    assert capped["A"] == pytest.approx(0.3)
    assert capped["B"] == pytest.approx(0.3)
    assert capped["C"] == pytest.approx(0.24)
    assert capped["D"] == pytest.approx(0.16)


def test_cap_weights_infeasible_cap_leaves_shortfall_undeployed():
    # 4 names, cap=0.1 -> max deployable = 0.4, can never reach 1.0
    weights = {"A": 0.7, "B": 0.1, "C": 0.1, "D": 0.1}
    capped = cap_weights(weights, max_weight=0.1)

    assert all(w <= 0.1 + 1e-9 for w in capped.values())
    assert sum(capped.values()) == pytest.approx(0.4)


def test_cap_weights_empty_input_returns_empty():
    assert cap_weights({}, max_weight=0.05) == {}


# ---------------------------------------------------------------------
# size_portfolio (end-to-end, factor fetch mocked)
# ---------------------------------------------------------------------

def _make_fake_factor_df(rng, n_days):
    index = pd.bdate_range("2023-01-01", periods=n_days)
    return pd.DataFrame({
        "Mkt-RF": rng.normal(0.0004, 0.008, n_days),
        "SMB": rng.normal(0.0001, 0.004, n_days),
        "HML": rng.normal(0.0001, 0.004, n_days),
        "RF": np.full(n_days, 0.00003),
    }, index=index)


def test_size_portfolio_end_to_end_with_mocked_factor_data(tmp_path, monkeypatch):
    rng = np.random.default_rng(50)
    n_days = sizing_mod.REGIME_LOOKBACK_DAYS + 50
    factor_df = _make_fake_factor_df(rng, n_days)

    monkeypatch.setattr(sizing_mod, "fetch_fama_french_factors", lambda **kwargs: factor_df)

    price_data = {}
    combined_membership = {}
    for i in range(8):
        drift = rng.uniform(-0.0003, 0.0008)
        closes = 100 * np.cumprod(1 + rng.normal(drift, 0.012, n_days))
        ticker = f"T{i}"
        price_data[ticker] = pd.DataFrame({"Close": closes}, index=factor_df.index)
        combined_membership[ticker] = 1.0 / 8

    regime_state = sizing_mod.load_regime_state(tmp_path / "regime_state.json")

    # max_position_weight=1.0 disables the cap here -- with only 8 names,
    # the default 5% cap (8*0.05=0.4 < 1.0) is mathematically infeasible
    # to fully deploy, which would break this test's sum==1.0 assertion
    # for a reason unrelated to what this test actually checks (the
    # regime/covariance pipeline). The cap itself is tested separately
    # above and in test_size_portfolio_respects_explicit_position_cap.
    weights, updated_state, diagnostics = sizing_mod.size_portfolio(
        combined_membership, price_data, regime_state=regime_state, max_position_weight=1.0,
    )

    assert len(weights) > 0
    assert abs(sum(weights.values()) - 1.0) < 1e-6
    assert set(weights.keys()).issubset(set(combined_membership.keys()))
    assert diagnostics["regime_fit_error"] is None
    assert diagnostics["observed_regime"] in (0, 1)


def test_size_portfolio_respects_explicit_position_cap(tmp_path, monkeypatch):
    rng = np.random.default_rng(50)
    n_days = sizing_mod.REGIME_LOOKBACK_DAYS + 50
    factor_df = _make_fake_factor_df(rng, n_days)
    monkeypatch.setattr(sizing_mod, "fetch_fama_french_factors", lambda **kwargs: factor_df)

    price_data = {}
    combined_membership = {}
    for i in range(8):
        drift = rng.uniform(-0.0003, 0.0008)
        closes = 100 * np.cumprod(1 + rng.normal(drift, 0.012, n_days))
        ticker = f"T{i}"
        price_data[ticker] = pd.DataFrame({"Close": closes}, index=factor_df.index)
        combined_membership[ticker] = 1.0 / 8

    regime_state = sizing_mod.load_regime_state(tmp_path / "regime_state.json")

    # 8 * 0.2 = 1.6 >= 1.0, so the cap is still feasible to fully deploy
    weights, _, diagnostics = sizing_mod.size_portfolio(
        combined_membership, price_data, regime_state=regime_state, max_position_weight=0.2,
    )

    assert max(weights.values()) <= 0.2 + 1e-6
    assert abs(sum(weights.values()) - 1.0) < 1e-6
    assert diagnostics["max_position_weight"] == 0.2
    assert diagnostics["names_capped"] >= 0


def test_size_portfolio_empty_membership_returns_empty(tmp_path):
    weights, state, diagnostics = sizing_mod.size_portfolio(
        {}, {}, regime_state=sizing_mod.load_regime_state(tmp_path / "x.json"),
    )
    assert weights == {}
    assert "note" in diagnostics


def test_size_portfolio_single_ticker_returns_full_weight(tmp_path):
    rng = np.random.default_rng(1)
    index = pd.bdate_range("2024-01-01", periods=300)
    price_data = {"A": pd.DataFrame({"Close": 100 * np.cumprod(1 + rng.normal(0, 0.01, 300))}, index=index)}

    weights, state, diagnostics = sizing_mod.size_portfolio(
        {"A": 1.0}, price_data, regime_state=sizing_mod.load_regime_state(tmp_path / "x.json"),
    )
    assert weights == {"A": 1.0}


def test_size_portfolio_falls_back_to_static_covariance_on_factor_failure(tmp_path, monkeypatch):
    def failing_fetch(**kwargs):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(sizing_mod, "fetch_fama_french_factors", failing_fetch)

    rng = np.random.default_rng(60)
    n_days = 300
    index = pd.bdate_range("2024-01-01", periods=n_days)
    price_data = {}
    combined_membership = {}
    for i in range(5):
        closes = 100 * np.cumprod(1 + rng.normal(0.0002, 0.01, n_days))
        ticker = f"T{i}"
        price_data[ticker] = pd.DataFrame({"Close": closes}, index=index)
        combined_membership[ticker] = 0.2

    # max_position_weight=1.0 disables the cap -- same reasoning as the
    # end-to-end test above (5*0.05=0.25 < 1.0 is infeasible here too).
    weights, state, diagnostics = sizing_mod.size_portfolio(
        combined_membership, price_data, regime_state=sizing_mod.load_regime_state(tmp_path / "x.json"),
        max_position_weight=1.0,
    )

    assert diagnostics["used_static_fallback_covariance"] is True
    assert diagnostics["regime_fit_error"] is not None
    assert len(weights) > 0
    assert abs(sum(weights.values()) - 1.0) < 1e-6


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])