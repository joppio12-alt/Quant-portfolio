"""
tests/test_profile3_gaussian_hmm.py

Unit tests for profiles/profile_3/gaussian_hmm.py -- the pure-NumPy/SciPy
replacement for hmmlearn's GaussianHMM (see that module's docstring for
why it exists). Synthetic, deterministic data throughout.

Run with: pytest tests/test_profile3_gaussian_hmm.py -v
"""

import numpy as np

from profiles.profile_3.gaussian_hmm import fit_gaussian_hmm, FittedGaussianHMM


def _make_two_regime_data(rng, n_obs=600, switch_every=50):
    """Alternates between a "calm" regime (small variance, near-zero
    mean) and a "turbulent" regime (larger variance, negative mean)
    every switch_every observations -- enough structure for EM to
    recover two visibly distinct states.
    """
    data = []
    regime = 0
    calm_mean, calm_cov = np.array([0.001, 0.001]), np.array([[0.0001, 0.00002], [0.00002, 0.0001]])
    turbulent_mean, turbulent_cov = np.array([-0.01, -0.005]), np.array([[0.004, 0.001], [0.001, 0.003]])

    i = 0
    while i < n_obs:
        block_len = min(switch_every, n_obs - i)
        mean, cov = (calm_mean, calm_cov) if regime == 0 else (turbulent_mean, turbulent_cov)
        data.append(rng.multivariate_normal(mean, cov, size=block_len))
        i += block_len
        regime = 1 - regime

    return np.vstack(data)


def test_fit_gaussian_hmm_returns_valid_structure():
    rng = np.random.default_rng(1)
    data = _make_two_regime_data(rng)

    model = fit_gaussian_hmm(data, n_states=2, n_iter=100, random_state=1)

    assert isinstance(model, FittedGaussianHMM)
    assert model.means_.shape == (2, 2)
    assert model.covars_.shape == (2, 2, 2)
    assert model.startprob_.shape == (2,)
    assert model.transmat_.shape == (2, 2)

    assert abs(model.startprob_.sum() - 1.0) < 1e-6
    for row in model.transmat_:
        assert abs(row.sum() - 1.0) < 1e-6


def test_fit_gaussian_hmm_covariances_are_positive_definite():
    rng = np.random.default_rng(2)
    data = _make_two_regime_data(rng)
    model = fit_gaussian_hmm(data, n_states=2, n_iter=100, random_state=2)

    for cov in model.covars_:
        eigenvalues = np.linalg.eigvalsh(cov)
        assert np.all(eigenvalues > 0)


def test_fit_gaussian_hmm_recovers_two_distinct_variance_regimes():
    # The point of this model, for sizing.py, is telling a low-variance
    # regime apart from a high-variance one -- check the fitted states
    # end up meaningfully separated, not collapsed onto one estimate.
    rng = np.random.default_rng(3)
    data = _make_two_regime_data(rng, n_obs=800, switch_every=40)
    model = fit_gaussian_hmm(data, n_states=2, n_iter=150, random_state=3)

    traces = sorted(np.trace(cov) for cov in model.covars_)
    assert traces[1] > traces[0] * 2


def test_fit_gaussian_hmm_handles_single_state():
    rng = np.random.default_rng(4)
    data = rng.normal(0, 0.01, size=(200, 2))
    model = fit_gaussian_hmm(data, n_states=1, n_iter=50, random_state=4)

    assert model.means_.shape == (1, 2)
    assert abs(model.transmat_[0, 0] - 1.0) < 1e-6


def test_fit_gaussian_hmm_is_deterministic_given_same_random_state():
    rng = np.random.default_rng(5)
    data = _make_two_regime_data(rng)

    model_a = fit_gaussian_hmm(data, n_states=2, n_iter=100, random_state=99)
    model_b = fit_gaussian_hmm(data, n_states=2, n_iter=100, random_state=99)

    np.testing.assert_array_almost_equal(model_a.means_, model_b.means_)
    np.testing.assert_array_almost_equal(model_a.transmat_, model_b.transmat_)


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])