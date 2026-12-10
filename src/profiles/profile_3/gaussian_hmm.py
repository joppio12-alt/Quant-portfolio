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

Degenerate-state guard (added 2026-12-10): with only a handful of
regime states fit on noisy daily factor returns, it's a real (if
infrequent) occurrence for one state to end up almost never favored
across the whole fitting window -- its total posterior weight
(gamma[:, s].sum()) collapsing toward 0. Dividing by that near-zero
total silently produced NaN/Inf means_/covars_ for that state with NO
warning (only np.log(0) warns; dividing a near-zero-but-nonzero float
doesn't), which then rode undetected through sizing.py's regime-
covariance blend (a NaN/Inf covariance is not None, so the "fell back
to static covariance" check never caught it) all the way into
hrp_weights()'s linkage() call, which eventually crashed with
"condensed distance matrix must contain only finite values" during a
long backtest replay -- the live runner likely hit the exact same
degeneracy before this fix, just hadn't yet drawn the one combination
of circumstances that turned it into a visible crash. Fixed by
reinitializing a degenerate state's parameters from the overall data
instead of dividing by near-zero -- see the M-step below.
"""

import numpy as np
from scipy.stats import multivariate_normal
from scipy.special import logsumexp

# Below this total posterior weight, a state is treated as degenerate
# for that EM iteration (see fit_gaussian_hmm's M-step) rather than
# divided into -- division by anything this close to zero is how a
# state's mean/covariance silently became NaN/Inf before this fix.
MIN_STATE_WEIGHT = 1e-8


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


def safe_log(x):
    """np.log that returns -inf (the mathematically correct log-
    probability) for an exact-zero entry instead of raising a
    RuntimeWarning. A state or transition with probability exactly 0 is
    a normal, valid occurrence in a fitted HMM (not a numerical error --
    the log-space forward/backward algorithms below and in sizing.py's
    compute_filtered_probabilities() already handle -inf entries
    correctly via logsumexp), so this only silences a spurious warning
    without changing the actual result.
    """
    x = np.asarray(x, dtype=float)
    out = np.full_like(x, -np.inf)
    return np.log(x, out=out, where=(x > 0))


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
    overall_mean = observations.mean(axis=0)
    overall_cov = np.cov(observations, rowvar=False) + cov_reg * np.eye(n_dims)
    covars = np.array([overall_cov.copy() for _ in range(n_states)])
    startprob = np.full(n_states, 1.0 / n_states)
    transmat = np.full((n_states, n_states), 1.0 / n_states)

    prev_log_likelihood = -np.inf

    for _ in range(n_iter):
        log_startprob = safe_log(startprob)
        log_transmat = safe_log(transmat)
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

        # A state whose total outgoing transition mass (xi_sum row sum)
        # is ~0 would otherwise divide 0/~0 into a NaN transition row --
        # treat it as "we learned nothing about this state's transitions
        # this iteration" and leave it uniform rather than propagating NaN.
        row_sums = xi_sum.sum(axis=1, keepdims=True)
        degenerate_rows = (row_sums.flatten() < MIN_STATE_WEIGHT)
        safe_row_sums = np.where(row_sums < MIN_STATE_WEIGHT, 1.0, row_sums)
        transmat = xi_sum / safe_row_sums
        if degenerate_rows.any():
            transmat[degenerate_rows] = 1.0 / n_states

        for s in range(n_states):
            weight = gamma[:, s]
            total_weight = weight.sum()
            if total_weight < MIN_STATE_WEIGHT:
                # Degenerate state this iteration -- essentially no
                # observation is softly assigned to it. Reinitializing
                # from the overall data keeps it numerically usable
                # (and able to recover in a later iteration) instead of
                # letting a near-zero divisor send its mean/covariance
                # to NaN or Inf, which would otherwise ride silently
                # into every downstream consumer of this fitted model.
                means[s] = overall_mean.copy()
                covars[s] = overall_cov.copy()
                continue
            means[s] = (weight[:, None] * observations).sum(axis=0) / total_weight
            diff = observations - means[s]
            weighted_cov = (weight[:, None, None] * (diff[:, :, None] * diff[:, None, :])).sum(axis=0)
            covars[s] = weighted_cov / total_weight + cov_reg * np.eye(n_dims)

        if abs(log_likelihood - prev_log_likelihood) < tol:
            break
        prev_log_likelihood = log_likelihood

    return FittedGaussianHMM(means, covars, startprob, transmat)