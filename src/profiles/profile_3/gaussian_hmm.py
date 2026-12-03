"""
profiles/profile_3/gaussian_hmm.py

A minimal, dependency-light multivariate Gaussian Hidden Markov Model
(Baum-Welch / EM fitting + forward-backward inference), written in pure
NumPy/SciPy.

Why this exists instead of using hmmlearn: hmmlearn ships a compiled C
extension (_hmmc) with no prebuilt wheel available for this project's
Python version on Windows, requiring the Microsoft C++ Build Tools to
compile from source. Rather than taking on that heavyweight toolchain
dependency just to get joint multivariate regime-switching, this
implements the same algorithm directly -- a standard Gaussian HMM with
full covariance per state, fit via EM/Baum-Welch -- using only NumPy and
SciPy, both of which this project already depends on with working wheels.

This is intentionally narrow: fixed Gaussian emissions with full
covariance, no missing-data handling, no multi-sequence fitting. That's
exactly what profiles/profile_3/sizing.py's joint factor-regime model
needs and nothing more.
"""

import numpy as np
from scipy.stats import multivariate_normal
from scipy.special import logsumexp


class FittedGaussianHMM:
    """Plain container for a fitted model's parameters, named to match
    hmmlearn's own attribute conventions (means_, covars_, startprob_,
    transmat_, n_components, covariance_type) so sizing.py's
    _canonicalize_states() and compute_filtered_probabilities() work
    unchanged regardless of which HMM implementation produced the fit.
    """
    def __init__(self, means, covars, startprob, transmat):
        self.means_ = means          # shape (k, d)
        self.covars_ = covars        # shape (k, d, d)
        self.startprob_ = startprob  # shape (k,)
        self.transmat_ = transmat    # shape (k, k), transmat_[i, j] = P(j at t+1 | i at t)
        self.n_components = len(startprob)
        self.covariance_type = "full"


def _log_emission_matrix(observations, means, covars):
    n_obs = len(observations)
    n_states = len(means)
    log_emission = np.zeros((n_obs, n_states))
    for s in range(n_states):
        log_emission[:, s] = multivariate_normal.logpdf(observations, mean=means[s], cov=covars[s])
    return log_emission


def _forward(log_startprob, log_transmat, log_emission):
    n_obs, n_states = log_emission.shape
    log_alpha = np.zeros((n_obs, n_states))
    log_alpha[0] = log_startprob + log_emission[0]
    for t in range(1, n_obs):
        for j in range(n_states):
            log_alpha[t, j] = logsumexp(log_alpha[t - 1] + log_transmat[:, j]) + log_emission[t, j]
    return log_alpha


def _backward(log_transmat, log_emission):
    n_obs, n_states = log_emission.shape
    log_beta = np.zeros((n_obs, n_states))
    log_beta[-1] = 0.0
    for t in range(n_obs - 2, -1, -1):
        for i in range(n_states):
            log_beta[t, i] = logsumexp(log_transmat[i, :] + log_emission[t + 1] + log_beta[t + 1])
    return log_beta


def fit_gaussian_hmm(observations, n_states=2, n_iter=150, tol=1e-6,
                      random_state=42, cov_reg=1e-6):
    """Fits a Gaussian HMM with full covariance via EM/Baum-Welch.

    observations: (n_obs, n_dims) array.
    cov_reg: small value added to each state's covariance diagonal every
    M-step, to avoid a state collapsing onto a singular (numerically
    unstable) covariance estimate when very few observations are
    soft-assigned to it.

    Returns a FittedGaussianHMM. Convergence is based on the change in
    total log-likelihood between iterations falling below tol, or
    n_iter being reached, whichever comes first -- this does not raise
    on non-convergence (a not-fully-converged fit is still usable;
    callers in sizing.py wrap this in a try/except regardless and fall
    back to a static covariance on any genuine failure).
    """
    rng = np.random.default_rng(random_state)
    observations = np.asarray(observations, dtype=float)
    n_obs, n_dims = observations.shape

    init_idx = rng.choice(n_obs, size=n_states, replace=False)
    means = observations[init_idx].copy()
    overall_cov = np.cov(observations, rowvar=False) + cov_reg * np.eye(n_dims)
    covars = np.array([overall_cov.copy() for _ in range(n_states)])
    startprob = np.full(n_states, 1.0 / n_states)
    transmat = np.full((n_states, n_states), 1.0 / n_states)

    prev_log_likelihood = -np.inf

    for _ in range(n_iter):
        log_startprob = np.log(startprob)
        log_transmat = np.log(transmat)
        log_emission = _log_emission_matrix(observations, means, covars)

        log_alpha = _forward(log_startprob, log_transmat, log_emission)
        log_beta = _backward(log_transmat, log_emission)

        log_likelihood = logsumexp(log_alpha[-1])

        log_gamma = log_alpha + log_beta
        log_gamma -= logsumexp(log_gamma, axis=1, keepdims=True)
        gamma = np.exp(log_gamma)

        log_xi_sum = np.full((n_states, n_states), -np.inf)
        for t in range(n_obs - 1):
            log_xi_t = (
                log_alpha[t][:, None] + log_transmat
                + log_emission[t + 1][None, :] + log_beta[t + 1][None, :]
            )
            log_xi_t -= logsumexp(log_xi_t)
            log_xi_sum = np.logaddexp(log_xi_sum, log_xi_t)
        xi_sum = np.exp(log_xi_sum)

        startprob = gamma[0] / gamma[0].sum()
        transmat = xi_sum / xi_sum.sum(axis=1, keepdims=True)

        for s in range(n_states):
            weight = gamma[:, s]
            total_weight = weight.sum()
            means[s] = (weight[:, None] * observations).sum(axis=0) / total_weight
            diff = observations - means[s]
            weighted_cov = (weight[:, None, None] * (diff[:, :, None] * diff[:, None, :])).sum(axis=0)
            covars[s] = weighted_cov / total_weight + cov_reg * np.eye(n_dims)

        if abs(log_likelihood - prev_log_likelihood) < tol:
            break
        prev_log_likelihood = log_likelihood

    return FittedGaussianHMM(means, covars, startprob, transmat)