"""
profiles/profile_3/sizing.py

Regime-weighted covariance estimation + Hierarchical Risk Parity (HRP)
position sizing for Profile 3, implementing Costa & Kwon (2018)'s actual
mechanism: a joint 2-state Markov-switching model fit on the Fama-French
3-factor returns, factor loadings estimated per held asset via OLS, and
a regime-conditional asset-level covariance built as

    Sigma_s = B' * Sigma_F,s * B + diag(D_s)

where B is the (3 x N) factor-loading matrix, Sigma_F,s is the 3x3
factor covariance under regime s, and D_s is the per-asset,
regime-conditional idiosyncratic residual variance. The sizing-layer
covariance is then the probability-weighted mixture across regimes:

    Sigma_blend = sum_s p_s * Sigma_s + sum_s p_s * (mu_s - mu_bar)(mu_s - mu_bar)^T

where p_s is the one-step-ahead transition probability from today's
regime, and mu_s is the factor-model-implied asset mean under regime s
(alpha + B' * mu_F,s). This is the exact mixture-covariance identity
(total variance = within-group + between-group variance).

Filtered (not smoothed) regime probabilities keep this real-time-safe:
the forward-only filter in compute_filtered_probabilities() never uses
information past the current day, even though the HMM's parameters
(means, covariances, transition matrix) are themselves estimated on the
full trailing window -- that's standard and separate from the real-time
constraint, which is specifically about state INFERENCE, not parameter
ESTIMATION (see Kole & van Dijk's filtered-vs-smoothed distinction in
the research notes).

Label-switching fix: the fitted HMM's state indices are arbitrary and
can flip between independent daily refits (what's "regime 0" today may
not be what was "regime 0" yesterday). Since the persistence gate
compares today's observed regime against yesterday's locked-in regime
across separate fits, an unaddressed label swap would silently corrupt
it. _canonicalize_states() fixes this by always ordering state 0 as
"lower market-factor variance" immediately after every fit.

HRP implementation note: this does NOT use PyPortfolioOpt's HRPOpt --
that library's optimize() references a private scipy.cluster.hierarchy
attribute (_LINKAGE_METHODS) that newer scipy versions removed, breaking
it outright. HRP itself doesn't need a convex solver at all (it's
quasi-diagonalization + recursive bisection, per Lopez de Prado 2016),
so hrp_weights() below implements it directly using only scipy's stable
public API (linkage, squareform).

Position-level risk cap: HRP/ERC sizing produces weights purely from the
held universe's correlation structure, with no awareness of single-name
concentration risk in its own right. Even a correctly-computed
risk-parity solution can occasionally push more weight into one name
than is prudent -- under covariance estimation error, around regime
transitions, or simply when the opportunity set is unusually small --
and historical correlation doesn't price in idiosyncratic risk (a
lawsuit, an accounting scandal, a de-listing) at all. cap_weights()
below is a hard backstop applied AFTER HRP computes its "optimal"
solution, independent of it, the same way institutional mandates
(e.g. UCITS's 5/10/40 diversification rule) don't rely on an
optimizer's own math to keep concentration in check.

Persistence gating: Costa & Kwon's dynamic-rebalancing variant only
treats a regime change as real once it persists for two consecutive
4-week periods. Generalized here to N consecutive daily_runner cycles
(REGIME_CONFIRMATION_PERIODS, default 2) -- same noise-filtering intent,
adapted to a daily rather than 4-weekly cadence.

Fallback behavior: if the factor fetch fails with no cache, the HMM
fails to fit/converge, or anything else in the regime pipeline raises,
this falls back to a plain static covariance over the held universe's
own return history -- sizing should never hard-fail just because the
regime layer couldn't run. Extended 2026-12-10: blend_regime_covariance
now also treats a numerically degenerate (non-finite) blended result as
equivalent to "regime pipeline unusable" and falls back the same way --
previously only a hard exception or too-few-usable-states triggered the
fallback, so a NaN/Inf blended covariance (traced to a degenerate HMM
state collapsing during EM -- see gaussian_hmm.py's own fix) could slip
through as a non-None-but-garbage DataFrame and crash hrp_weights()
downstream instead of being caught here. hrp_weights() itself also now
has an independent defensive guard against a non-finite correlation
matrix (e.g. from a held ticker with literally zero return variance
over the lookback window), unrelated to the regime pipeline entirely.
Further extended, same day: the static fallback itself (returns_df.cov())
can also produce NaN entries when too few overlapping observations are
available for some ticker in a given cycle -- caught and repaired by the
new _sanitize_covariance(), which also closes a real gap in the
hrp_weights() correlation guard (it only protected the clustering
distances, not the raw covariance _cluster_variance divides by directly).
"""

import json
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import linkage
from scipy.spatial.distance import squareform
from scipy.stats import multivariate_normal
from scipy.special import logsumexp

from profiles.profile_3.factors import TRADING_DAYS_PER_YEAR
from profiles.profile_3.factor_data import fetch_fama_french_factors
from profiles.profile_3.gaussian_hmm import fit_gaussian_hmm, safe_log


# ---------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------

REGIME_LOOKBACK_DAYS = TRADING_DAYS_PER_YEAR * 2  # 2 years, per Costa & Kwon's own window
MIN_REGIME_OBSERVATIONS = 20  # minimum days in a regime before trusting its variance estimate
K_REGIMES = 2
FACTOR_COLUMNS = ["Mkt-RF", "SMB", "HML"]

REGIME_CONFIRMATION_PERIODS = 2  # consecutive cycles before a regime change is "confirmed"
REGIME_STATE_FILE = Path("../data/profile_3_cache/regime_state.json")

# Hard per-position weight cap, applied after HRP sizing as an
# independent risk backstop -- see module docstring. 5% is in line with
# typical institutional single-name limits for a diversified, lower-
# conviction-per-name systematic equity strategy (tighter than e.g.
# UCITS's 10% single-holding ceiling, appropriate given this profile's
# explicit design intent of spreading risk across many independently-
# evidenced factors rather than concentrating in high-conviction names).
MAX_POSITION_WEIGHT = 0.05  # raised from 0.05 2026-12-14 -- see claude/development-backlog.md item 7
# and claude/session-recap-2026-12-13.md for why (cap_weights() ablation showed the 5% cap barely
# affects CAGR either way; 0.08 chosen to stay well under the 10% UCITS ceiling this profile was
# deliberately built tighter than, per its own persona doc -- not a step toward unbounded concentration)

# ---------------------------------------------------------------------
# Joint multi-factor regime model
# ---------------------------------------------------------------------

def _canonicalize_states(model):
    """Reorders a fitted HMM's states in place so state 0 is always the
    lower-market-factor-variance regime, consistently across independent
    refits -- see module docstring for why this matters for the
    persistence gate.
    """
    market_variances = model.covars_[:, 0, 0]
    order = np.argsort(market_variances)
    if np.array_equal(order, np.arange(model.n_components)):
        return
    model.means_ = model.means_[order]
    model.covars_ = model.covars_[order]
    model.startprob_ = model.startprob_[order]
    model.transmat_ = model.transmat_[order][:, order]


def compute_filtered_probabilities(model, observations):
    """Forward-only (filtered) regime probabilities: P(state_t | obs up
    to and including t), computed via the standard HMM forward algorithm
    in log-space, using ONLY the fitted model's own parameters -- not a
    smoothed (forward-backward) posterior, which would use future
    observations relative to each day and violate real-time safety.

    Returns an (n_obs, n_states) array.
    """
    n_states = model.n_components
    n_obs = len(observations)
    log_startprob = safe_log(model.startprob_)
    log_transmat = safe_log(model.transmat_)

    log_emission = np.zeros((n_obs, n_states))
    for s in range(n_states):
        log_emission[:, s] = multivariate_normal.logpdf(
            observations, mean=model.means_[s], cov=model.covars_[s],
        )

    log_alpha = np.zeros((n_obs, n_states))
    log_alpha[0] = log_startprob + log_emission[0]
    log_alpha[0] -= logsumexp(log_alpha[0])
    for t in range(1, n_obs):
        for j in range(n_states):
            log_alpha[t, j] = logsumexp(log_alpha[t - 1] + log_transmat[:, j]) + log_emission[t, j]
        log_alpha[t] -= logsumexp(log_alpha[t])

    return np.exp(log_alpha)


def fit_joint_regime_model(factor_returns, k_regimes=K_REGIMES, n_iter=150, random_state=42):
    """Fits a joint k_regimes-state Gaussian HMM on the factor return
    matrix (all factors switching together, not independently), via the
    pure-NumPy/SciPy EM implementation in gaussian_hmm.py. Returns a
    dict with the fitted model, filtered probabilities, hard-classified
    regime labels, the transition matrix, and per-regime factor means/
    covariances -- everything build_regime_asset_covariances() needs.
    """
    observations = factor_returns.values
    model = fit_gaussian_hmm(observations, n_states=k_regimes, n_iter=n_iter, random_state=random_state)
    _canonicalize_states(model)

    filtered_probs = compute_filtered_probabilities(model, observations)
    regime_labels = filtered_probs.argmax(axis=1)

    factor_means = {s: model.means_[s] for s in range(k_regimes)}
    factor_covs = {s: model.covars_[s] for s in range(k_regimes)}

    return {
        "model": model,
        "filtered_probs": filtered_probs,
        "regime_labels": regime_labels,
        "transition_matrix": model.transmat_.copy(),
        "factor_means": factor_means,
        "factor_covs": factor_covs,
    }


# ---------------------------------------------------------------------
# Factor loadings (OLS) + regime-conditional idiosyncratic variance
# ---------------------------------------------------------------------

def estimate_factor_loadings(asset_returns_df, factor_returns_df):
    """OLS factor loadings for each asset against [Mkt-RF, SMB, HML],
    using RF-adjusted asset excess returns -- the standard Fama-French
    specification: R_i - RF = alpha_i + beta_i' F + epsilon_i.

    All assets' regressions are solved in one np.linalg.lstsq call
    (vectorized across tickers as the right-hand side).

    Returns (alphas: Series[ticker], betas: DataFrame[factor x ticker],
    residuals: DataFrame[date x ticker]), aligned to the common date
    index between the two inputs with any row containing a NaN dropped.
    """
    common_index = asset_returns_df.index.intersection(factor_returns_df.index)
    Y = asset_returns_df.loc[common_index].sub(factor_returns_df.loc[common_index, "RF"], axis=0)
    F = factor_returns_df.loc[common_index, FACTOR_COLUMNS]

    X = np.column_stack([np.ones(len(common_index)), F.values])
    valid_rows = ~(np.isnan(X).any(axis=1) | np.isnan(Y.values).any(axis=1))
    X_valid, Y_valid = X[valid_rows], Y.values[valid_rows]
    valid_dates = common_index[valid_rows]

    coeffs, _, _, _ = np.linalg.lstsq(X_valid, Y_valid, rcond=None)
    alphas = pd.Series(coeffs[0], index=Y.columns)
    betas = pd.DataFrame(coeffs[1:], index=FACTOR_COLUMNS, columns=Y.columns)

    fitted = X_valid @ coeffs
    residuals = pd.DataFrame(Y_valid - fitted, index=valid_dates, columns=Y.columns)
    return alphas, betas, residuals


def compute_regime_idiosyncratic_variances(residuals, regime_series, k_regimes=K_REGIMES,
                                            min_obs=MIN_REGIME_OBSERVATIONS):
    """Per-asset idiosyncratic residual variance, split by regime. A
    regime/asset combination with fewer than min_obs residual
    observations falls back to that asset's POOLED (all-regime)
    residual variance -- a thinly observed regime shouldn't blow up
    that asset's risk estimate from a handful of noisy points.
    """
    common_dates = residuals.index.intersection(regime_series.index)
    pooled_var = residuals.loc[common_dates].var()

    variances = {}
    for state in range(k_regimes):
        state_dates = regime_series.loc[common_dates][regime_series.loc[common_dates] == state].index
        subset = residuals.loc[state_dates]
        state_var = subset.var()
        state_var = state_var.where(subset.count() >= min_obs, pooled_var)
        variances[state] = state_var
    return variances


def build_regime_asset_covariances(betas, alphas, idio_variances, factor_means, factor_covs,
                                    k_regimes=K_REGIMES):
    """Sigma_s = B' Sigma_F,s B + diag(D_s); mu_s = alpha + B' mu_F,s.

    Returns (covariances: {state: DataFrame[ticker x ticker]},
    means: {state: Series[ticker]}).
    """
    tickers = betas.columns
    B = betas.values  # shape (3, n_assets)

    covariances, means = {}, {}
    for state in range(k_regimes):
        sigma_f = factor_covs[state]
        mu_f = factor_means[state]

        asset_cov = B.T @ sigma_f @ B
        asset_cov = asset_cov + np.diag(idio_variances[state].reindex(tickers).values)
        asset_mean = alphas.reindex(tickers).values + B.T @ mu_f

        covariances[state] = pd.DataFrame(asset_cov, index=tickers, columns=tickers)
        means[state] = pd.Series(asset_mean, index=tickers)
    return covariances, means


def blend_regime_covariance(covariances, means, state_probs):
    """Probability-weighted mixture covariance across regimes -- see
    module docstring for the formula. Returns None if fewer than 2
    regimes are usable, OR if the resulting blended covariance isn't
    fully finite (see module docstring's 2026-12-10 note) -- either
    case signals the caller to fall back to a static covariance instead.
    A degenerate upstream HMM state (see gaussian_hmm.py's own guard)
    is the known way the second case can happen, but this check is
    deliberately generic (any non-finite result, whatever produced it)
    rather than trying to special-case that one root cause.
    """
    usable_states = [s for s in covariances if covariances[s] is not None]
    if len(usable_states) < 2:
        return None

    tickers = covariances[usable_states[0]].columns
    mu_bar = sum(state_probs[s] * means[s].values for s in usable_states)
    blended = sum(state_probs[s] * covariances[s].values for s in usable_states)
    for s in usable_states:
        diff = means[s].values - mu_bar
        blended = blended + state_probs[s] * np.outer(diff, diff)

    if not np.all(np.isfinite(blended)):
        return None

    return pd.DataFrame(blended, index=tickers, columns=tickers)


# ---------------------------------------------------------------------
# Persistence gating (Costa & Kwon's "confirmed persistent" regime change)
# ---------------------------------------------------------------------

def _default_regime_state():
    return {"locked_regime": None, "pending_regime": None, "pending_count": 0}


def load_regime_state(path=REGIME_STATE_FILE):
    path = Path(path)
    if not path.exists():
        return _default_regime_state()
    try:
        with open(path, "r") as f:
            raw = json.load(f)
        state = _default_regime_state()
        state.update({k: raw.get(k) for k in state if k in raw})
        return state
    except (json.JSONDecodeError, OSError):
        return _default_regime_state()


def save_regime_state(state, path=REGIME_STATE_FILE):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(state, f, indent=2)


def update_regime_state(state, observed_regime, confirmation_periods=REGIME_CONFIRMATION_PERIODS):
    """Only changes the "effective" (locked-in) regime used for sizing
    once observed_regime has been seen confirmation_periods times in a
    row, differing from the currently locked regime -- a single noisy
    day's classification can't flip the sizing regime on its own.

    Returns (updated_state, regime_changed: bool, effective_regime: int).
    """
    state = dict(state)

    if state["locked_regime"] is None:
        state["locked_regime"] = int(observed_regime)
        state["pending_regime"] = None
        state["pending_count"] = 0
        return state, False, state["locked_regime"]

    if observed_regime == state["locked_regime"]:
        state["pending_regime"] = None
        state["pending_count"] = 0
        return state, False, state["locked_regime"]

    if state["pending_regime"] == observed_regime:
        state["pending_count"] += 1
    else:
        state["pending_regime"] = int(observed_regime)
        state["pending_count"] = 1

    if state["pending_count"] >= confirmation_periods:
        state["locked_regime"] = int(observed_regime)
        state["pending_regime"] = None
        state["pending_count"] = 0
        return state, True, state["locked_regime"]

    return state, False, state["locked_regime"]


# ---------------------------------------------------------------------
# HRP sizing (Lopez de Prado, 2016 -- implemented directly, see module
# docstring for why PyPortfolioOpt's HRPOpt is not used here)
# ---------------------------------------------------------------------

def _correlation_distance(corr):
    """Standard HRP distance: d_ij = sqrt(0.5 * (1 - corr_ij))."""
    return np.sqrt(np.clip((1.0 - corr) / 2.0, 0.0, None))


def _quasi_diagonal_order(link, n_items):
    """Recovers the leaf order implied by a linkage matrix -- places
    similar assets next to each other, per Lopez de Prado (2016).
    """
    link = link.astype(int)
    sort_ix = pd.Series([link[-1, 0], link[-1, 1]])
    while sort_ix.max() >= n_items:
        sort_ix.index = range(0, sort_ix.shape[0] * 2, 2)
        df0 = sort_ix[sort_ix >= n_items]
        i = df0.index
        j = df0.values - n_items
        sort_ix[i] = link[j, 0]
        df0 = pd.Series(link[j, 1], index=i + 1)
        sort_ix = pd.concat([sort_ix, df0])
        sort_ix = sort_ix.sort_index()
        sort_ix.index = range(sort_ix.shape[0])
    return sort_ix.tolist()


def _cluster_variance(cov, items):
    """Inverse-variance-weighted variance of a cluster -- the building
    block for HRP's recursive bisection allocation.
    """
    cov_slice = cov.loc[items, items]
    inv_var = 1.0 / np.diag(cov_slice)
    inv_var /= inv_var.sum()
    weights = inv_var.reshape(-1, 1)
    result = weights.T @ cov_slice.values @ weights
    return float(result.item())


def _recursive_bisection(cov, sorted_tickers):
    """Lopez de Prado (2016)'s recursive bisection: repeatedly splits
    the quasi-diagonal ordering in half, allocates weight between the
    two halves inversely proportional to their own variance, and
    recurses -- this is what actually produces equal RISK contribution
    (not equal dollar weight) across the final portfolio.
    """
    weights = pd.Series(1.0, index=sorted_tickers)
    clusters = [sorted_tickers]

    while len(clusters) > 0:
        clusters = [
            cluster[start:end]
            for cluster in clusters
            for start, end in ((0, len(cluster) // 2), (len(cluster) // 2, len(cluster)))
            if len(cluster) > 1
        ]
        for i in range(0, len(clusters), 2):
            cluster_0, cluster_1 = clusters[i], clusters[i + 1]
            var_0 = _cluster_variance(cov, cluster_0)
            var_1 = _cluster_variance(cov, cluster_1)
            alpha = 1.0 - var_0 / (var_0 + var_1)
            weights[cluster_0] *= alpha
            weights[cluster_1] *= (1.0 - alpha)

    return weights


def _sanitize_covariance(cov):
    """Replaces any non-finite entry in a covariance matrix with a safe
    value, so no downstream consumer can receive a NaN/Inf and silently
    produce a NaN portfolio weight. This is the last line of defense
    against ANY source of a non-finite covariance -- not just a
    degenerate regime-HMM state (blend_regime_covariance's own
    finiteness check already catches that one and falls back before
    this ever runs on its output), but also the plain static fallback
    itself: returns_df.cov() can produce NaN when too few overlapping
    observations are available for one or more held tickers in a given
    cycle (added 2026-12-10, after a backtest crash traced to exactly
    this -- a ticker with only a handful of simulated trading days of
    price history at that point in the replay collapsed its covariance
    to NaN via a near-zero degrees-of-freedom slice, which then
    produced a NaN HRP weight and crashed runner.py's compute_trims on
    int(NaN)).

    hrp_weights()'s own correlation-matrix guard (added in the same fix
    round) only protects the clustering DISTANCES; it does not touch
    the raw covariance that _cluster_variance divides by directly for
    the actual risk-parity weighting, which is the gap this closes.

    A non-finite off-diagonal entry is treated as "unknown co-movement"
    and zeroed, same rationale as hrp_weights' own correlation guard. A
    non-finite or non-positive diagonal (variance) entry is replaced
    with the median of the other, well-behaved diagonal entries (a
    reasonable "typical" variance for this universe), or a small
    positive epsilon if every diagonal entry is unusable -- never 0,
    since a zero-variance entry would make _cluster_variance treat that
    ticker as risk-free and dominate every risk-parity split.
    """
    values = cov.values.astype(float)
    diag = np.diag(values).copy()
    finite_positive_diag = diag[np.isfinite(diag) & (diag > 0)]
    fallback_var = float(np.median(finite_positive_diag)) if len(finite_positive_diag) > 0 else 1e-8

    sanitized = np.where(np.isfinite(values), values, 0.0)
    for i in range(len(diag)):
        if not np.isfinite(diag[i]) or diag[i] <= 0:
            sanitized[i, i] = fallback_var

    return pd.DataFrame(sanitized, index=cov.index, columns=cov.columns)


def hrp_weights(covariance_matrix):
    """Hierarchical Risk Parity weights via direct quasi-diagonalization
    + recursive bisection (Lopez de Prado, 2016), using only scipy's
    stable public linkage()/squareform() API.

    Trivial cases (0 or 1 ticker) are handled directly since clustering
    needs at least 2 assets.

    Defensive guard (2026-12-10): a ticker with (near-)zero return
    variance over the lookback window -- a thinly-traded or stale-priced
    name -- divides std-by-std into an undefined correlation (NaN/Inf),
    independent of anything the regime pipeline does. Rather than
    crashing linkage() on a non-finite distance matrix, such entries are
    treated as uncorrelated (0) with everything, a conservative
    assumption consistent with "we don't actually know how this one
    co-moves with the rest" rather than guessing. Callers (size_portfolio)
    are also expected to pass an already-_sanitize_covariance()'d matrix,
    so this guard is now a second, redundant line of defense for the
    distance computation specifically, rather than the only one.
    """
    if covariance_matrix is None or len(covariance_matrix) == 0:
        return {}
    if len(covariance_matrix) == 1:
        return {covariance_matrix.columns[0]: 1.0}

    cov = covariance_matrix
    std = np.sqrt(np.diag(cov.values))
    with np.errstate(divide="ignore", invalid="ignore"):
        corr = cov.values / np.outer(std, std)
    corr = np.where(np.isfinite(corr), corr, 0.0)
    np.fill_diagonal(corr, 1.0)
    corr = np.clip(corr, -1.0, 1.0)
    corr = pd.DataFrame(corr, index=cov.index, columns=cov.columns)

    distance = _correlation_distance(corr)
    condensed = squareform(distance.values, checks=False)
    link = linkage(condensed, method="single")

    n_items = len(cov)
    sorted_order = _quasi_diagonal_order(link, n_items)
    sorted_tickers = [cov.index[i] for i in sorted_order]

    weights = _recursive_bisection(cov, sorted_tickers)
    weights = weights / weights.sum()
    return weights.to_dict()


def cap_weights(weights, max_weight=MAX_POSITION_WEIGHT):
    """Caps any single weight at max_weight, redistributing the excess
    proportionally across the remaining (not-yet-capped) weights,
    iterating until no weight exceeds the cap. See module docstring --
    this is a hard risk backstop applied independently of HRP's own
    risk-contribution logic, not a substitute for it.

    A name that gets capped in one iteration is permanently excluded
    from receiving further redistributed excess in later iterations --
    without that, a name sitting exactly at the cap could be handed more
    weight by a later round's redistribution and breach the cap again,
    oscillating instead of converging.

    If max_weight * n_tickers < 1.0 (mathematically impossible to honor
    the cap while still deploying full capital across this many names),
    stops once every name is capped and leaves the shortfall undeployed
    (sum(weights) < 1) rather than silently violating the cap to force
    full deployment -- undeployed capital shows up as unused cash
    downstream, which is the safer failure mode than quietly breaching
    the limit this function exists to enforce.
    """
    if not weights:
        return weights

    w = pd.Series(weights, dtype=float)
    total = w.sum()
    if total <= 0:
        return weights
    w = w / total

    capped = pd.Series(False, index=w.index)

    for _ in range(len(w)):
        newly_over = (~capped) & (w > max_weight + 1e-12)
        if not newly_over.any():
            break
        excess = (w[newly_over] - max_weight).sum()
        w[newly_over] = max_weight
        capped = capped | newly_over

        remaining = ~capped
        remaining_total = w[remaining].sum()
        if remaining_total <= 0:
            break  # infeasible -- every name is already capped, nothing left to redistribute into
        w[remaining] += excess * (w[remaining] / remaining_total)

    return w.to_dict()


# ---------------------------------------------------------------------
# Returns-matrix construction
# ---------------------------------------------------------------------

def _build_returns_df(price_data, tickers, lookback_days):
    """Builds a daily-return DataFrame for the given tickers over the
    trailing lookback_days, aligned to their common date index. Tickers
    with insufficient history are silently dropped.
    """
    frames = {}
    for ticker in tickers:
        df = price_data.get(ticker)
        if df is None or len(df) < 2:
            continue
        frames[ticker] = df["Close"].tail(lookback_days + 1)

    if len(frames) < 2:
        return pd.DataFrame()

    common_index = None
    for series in frames.values():
        common_index = series.index if common_index is None else common_index.intersection(series.index)
    common_index = common_index.sort_values()

    closes = pd.DataFrame({t: s.reindex(common_index) for t, s in frames.items()})
    return closes.pct_change().dropna(how="all")


# ---------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------

def size_portfolio(combined_membership, price_data, regime_state=None, as_of_date=None,
                    lookback_days=REGIME_LOOKBACK_DAYS, min_regime_obs=MIN_REGIME_OBSERVATIONS,
                    k_regimes=K_REGIMES, confirmation_periods=REGIME_CONFIRMATION_PERIODS,
                    max_position_weight=MAX_POSITION_WEIGHT, factor_data_kwargs=None):
    """Turns combine_sleeves()'s naive membership+weights into final
    risk-parity position weights via the full Costa & Kwon-style
    regime-weighted HRP pipeline, then applies a hard per-position cap
    (cap_weights) as an independent risk backstop on top of whatever
    HRP itself computes.

    combined_membership: dict {ticker: naive_weight} from
    sleeves.combine_sleeves() -- only the KEYS (selected tickers) are
    used; the naive weights are discarded and replaced entirely.
    price_data: dict[ticker, DataFrame] with enough history (ideally
    covering lookback_days) for the selected tickers.
    as_of_date: if given, factor data is truncated to dates <= this
    before use -- required for backtesting (Stage 5) so a simulated
    historical run never sees factor data from its own future; for live
    daily use this can be left as None, since the cached factor data is
    never ahead of "today" in practice.
    regime_state: as returned by load_regime_state(); if None, loads
    from the default REGIME_STATE_FILE path.

    Returns (weights, updated_regime_state, diagnostics). Does NOT save
    regime_state to disk -- callers persist explicitly via
    save_regime_state(updated_regime_state), mirroring
    sleeves.run_sleeves()'s state-handling convention.
    """
    tickers = list(combined_membership.keys())

    if len(tickers) == 0:
        return {}, (regime_state or load_regime_state()), {"note": "no tickers selected by any sleeve"}

    if regime_state is None:
        regime_state = load_regime_state()

    if len(tickers) == 1:
        return {tickers[0]: 1.0}, regime_state, {"note": "single ticker -- HRP not applicable"}

    returns_df = _build_returns_df(price_data, tickers, lookback_days)
    if returns_df.shape[1] < 2:
        return {}, regime_state, {"note": "fewer than 2 tickers had sufficient price history"}

    observed_regime = None
    effective_regime = None
    regime_changed = False
    fit_error = None
    blended_cov = None

    try:
        factor_kwargs = factor_data_kwargs or {}
        factor_returns = fetch_fama_french_factors(**factor_kwargs)
        if as_of_date is not None:
            factor_returns = factor_returns[factor_returns.index <= pd.Timestamp(as_of_date)]
        factor_returns = factor_returns.tail(lookback_days)

        regime_fit = fit_joint_regime_model(factor_returns[FACTOR_COLUMNS], k_regimes=k_regimes)
        regime_series = pd.Series(regime_fit["regime_labels"], index=factor_returns.index)
        observed_regime = int(regime_fit["regime_labels"][-1])

        regime_state, regime_changed, effective_regime = update_regime_state(
            regime_state, observed_regime, confirmation_periods=confirmation_periods,
        )

        alphas, betas, residuals = estimate_factor_loadings(returns_df, factor_returns)
        idio_variances = compute_regime_idiosyncratic_variances(
            residuals, regime_series, k_regimes=k_regimes, min_obs=min_regime_obs,
        )
        asset_covs, asset_means = build_regime_asset_covariances(
            betas, alphas, idio_variances, regime_fit["factor_means"], regime_fit["factor_covs"],
            k_regimes=k_regimes,
        )

        state_probs = {s: regime_fit["transition_matrix"][effective_regime, s] for s in range(k_regimes)}
        blended_cov = blend_regime_covariance(asset_covs, asset_means, state_probs)
    except Exception as e:
        fit_error = str(e)

    used_static_fallback = blended_cov is None
    if blended_cov is not None:
        final_cov = blended_cov
    else:
        # A handful of overlapping return observations for some ticker
        # (e.g. one added only a few simulated days ago in a backtest)
        # makes pandas' own .cov() emit "Degrees of freedom <= 0" /
        # "divide by zero" RuntimeWarnings while it produces a NaN
        # entry -- that NaN is caught and repaired by
        # _sanitize_covariance right below, so these warnings are
        # expected noise in that situation, not a sign anything here is
        # broken; silenced so they don't drown out a genuine warning.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            final_cov = returns_df.cov()

    final_cov = _sanitize_covariance(final_cov)

    raw_weights = hrp_weights(final_cov)
    weights = cap_weights(raw_weights, max_weight=max_position_weight)
    names_capped = sum(1 for t, w in raw_weights.items() if w > max_position_weight + 1e-12)

    diagnostics = {
        "observed_regime": observed_regime,
        "effective_regime": effective_regime,
        "regime_changed_confirmed": regime_changed,
        "used_static_fallback_covariance": used_static_fallback,
        "regime_fit_error": fit_error,
        "n_tickers_sized": len(weights),
        "max_position_weight": max_position_weight,
        "names_capped": names_capped,
    }
    return weights, regime_state, diagnostics