"""
profiles/profile_3/factors.py

Pure factor-computation functions for Profile 3 ("Full In-Depth Quant").
No portfolio/sizing logic lives here -- this module only turns raw
fundamentals/price data into per-ticker factor scores. See
claude/profile-3-quant-research.md ("Complete Design" section) for the
full design rationale behind each factor and the crash indicator.

Four ranking factors:
  - value        (core.fundamentals: PE, PB, FCF yield)
  - quality      (core.fundamentals: ROE, debt/equity, earnings growth)
  - low_vol      (trailing 252-day realized volatility, S&P DJI methodology)
  - momentum     (12-2 cumulative return, Jegadeesh & Titman 1993),
                 with the Dierkes & Krupski (2022) crash indicator applied
                 before it enters the cross-sectional rank.

All functions are deterministic and take already-fetched data in (no
network calls here) -- fundamentals.py / price_cache.py / signals.py
own the fetching, this module only scores.

Caching: momentum_portfolio_returns() is the one expensive function in
this module -- it re-forms a winners/losers split across the whole
universe's history to build a replicated momentum-portfolio return
series for the crash indicator's beta check. Since daily_runner.py
starts a fresh Python process every run, an in-memory cache wouldn't
help -- get_momentum_portfolio_returns() below persists the result to a
small pickle file on disk and only recomputes once it's gone stale
relative to max_staleness_days, so a normal daily run just loads the
cached series instead of re-walking years of history every cycle.
momentum_score() uses the cached wrapper by default; the raw
uncached function is still available directly for tests/backtesting,
where determinism matters more than speed and a stale on-disk cache
from a previous run must never leak in.
"""

import pickle
from pathlib import Path

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------
# Cross-sectional z-scoring (shared helper -- mirrors the pattern already
# used in core.daily_runner's zscore_params/apply_zscore for Profile 1's
# rotation scoring, so Profile 3 stays consistent with that convention)
# ---------------------------------------------------------------------

def zscore_series(values):
    """Cross-sectional z-score of a pandas Series, NaN-safe.

    NaNs are ignored when computing mean/std, and any ticker with a NaN
    input value gets a NaN score back (never silently coerced to 0 --
    a missing fundamental should drop a ticker from that factor's rank,
    not pull it to "average").
    """
    mean = values.mean(skipna=True)
    std = values.std(skipna=True)
    if std is None or std == 0 or pd.isna(std):
        return pd.Series(np.nan, index=values.index)
    return (values - mean) / std


# ---------------------------------------------------------------------
# Value factor
# ---------------------------------------------------------------------

def value_score(fundamentals_by_ticker):
    """Composite value score across the universe.

    fundamentals_by_ticker: dict[str, Fundamentals] (core.fundamentals.Fundamentals)

    Combines PE, PB (both "cheaper is better", so inverted before
    z-scoring) and FCF yield ("higher is better", used as-is). Equal-
    weighted average of the three z-scores, per the "Get Your Factors
    Straight" (Beck et al. 2016) practitioner convention of equal-
    weighting surviving factor components rather than fitting weights.

    Returns a pandas Series indexed by ticker, higher = more attractively
    valued. A ticker missing all three inputs gets NaN (excluded from
    this sleeve's rank, not defaulted to average).
    """
    tickers = list(fundamentals_by_ticker.keys())

    inv_pe = pd.Series(
        {t: (1.0 / f.pe if f.pe and f.pe > 0 else np.nan) for t, f in fundamentals_by_ticker.items()},
        index=tickers,
    )
    inv_pb = pd.Series(
        {t: (1.0 / f.pb if f.pb and f.pb > 0 else np.nan) for t, f in fundamentals_by_ticker.items()},
        index=tickers,
    )
    fcf_yield = pd.Series(
        {t: f.fcf_yield for t, f in fundamentals_by_ticker.items()},
        index=tickers,
    )

    z_inv_pe = zscore_series(inv_pe)
    z_inv_pb = zscore_series(inv_pb)
    z_fcf = zscore_series(fcf_yield)

    composite = pd.concat([z_inv_pe, z_inv_pb, z_fcf], axis=1).mean(axis=1, skipna=True)
    # mean(skipna=True) across an all-NaN row still yields NaN, so a
    # ticker missing every input correctly drops out rather than scoring 0.
    all_missing = pd.concat([z_inv_pe, z_inv_pb, z_fcf], axis=1).isna().all(axis=1)
    composite[all_missing] = np.nan
    return composite


# ---------------------------------------------------------------------
# Quality factor
# ---------------------------------------------------------------------

def quality_score(fundamentals_by_ticker):
    """Composite quality score across the universe.

    Combines ROE ("higher is better"), debt/equity ("lower is better",
    inverted before z-scoring), and earnings growth ("higher is better").
    Equal-weighted, same convention as value_score.
    """
    tickers = list(fundamentals_by_ticker.keys())

    roe = pd.Series({t: f.roe for t, f in fundamentals_by_ticker.items()}, index=tickers)
    inv_de = pd.Series(
        {t: (1.0 / f.debt_to_equity if f.debt_to_equity and f.debt_to_equity > 0 else np.nan)
         for t, f in fundamentals_by_ticker.items()},
        index=tickers,
    )
    growth = pd.Series(
        {t: f.earnings_growth for t, f in fundamentals_by_ticker.items()}, index=tickers,
    )

    z_roe = zscore_series(roe)
    z_inv_de = zscore_series(inv_de)
    z_growth = zscore_series(growth)

    composite = pd.concat([z_roe, z_inv_de, z_growth], axis=1).mean(axis=1, skipna=True)
    all_missing = pd.concat([z_roe, z_inv_de, z_growth], axis=1).isna().all(axis=1)
    composite[all_missing] = np.nan
    return composite


# ---------------------------------------------------------------------
# Low-volatility factor (S&P Dow Jones Indices methodology)
# ---------------------------------------------------------------------

TRADING_DAYS_PER_YEAR = 252


def realized_volatility(price_data, lookback_days=TRADING_DAYS_PER_YEAR):
    """Trailing realized volatility per ticker, S&P DJI Low Volatility
    Indices methodology: std dev of daily price returns (NOT dividend-
    adjusted -- split/spin-off adjusted only) over the trailing year.

    price_data: dict[str, DataFrame] as already used elsewhere in the
    codebase (core.price_cache.get_price_history output), each with a
    "Close" column.

    Returns a pandas Series indexed by ticker, in daily-return std-dev
    units (not annualized -- annualizing is a constant scalar and
    doesn't change the cross-sectional rank, so it's left out here;
    low_vol_score() below does the "lower is better" inversion).
    """
    vols = {}
    for ticker, df in price_data.items():
        if df is None or len(df) < 2:
            vols[ticker] = np.nan
            continue
        closes = df["Close"].tail(lookback_days + 1)
        if len(closes) < 2:
            vols[ticker] = np.nan
            continue
        returns = closes.pct_change().dropna()
        vols[ticker] = returns.std() if len(returns) > 0 else np.nan
    return pd.Series(vols)


def low_vol_score(price_data, lookback_days=TRADING_DAYS_PER_YEAR):
    """Low-volatility factor score: higher score = lower realized vol
    (i.e. more attractive to this factor), via z-score of inverse vol --
    consistent with the "lower is better, invert before z-scoring"
    convention used in value_score/quality_score above.
    """
    vol = realized_volatility(price_data, lookback_days=lookback_days)
    inv_vol = vol.apply(lambda v: (1.0 / v) if v and v > 0 else np.nan)
    return zscore_series(inv_vol)


# ---------------------------------------------------------------------
# Momentum factor: 12-2 cumulative return (Jegadeesh & Titman 1993)
# ---------------------------------------------------------------------

FORMATION_LOOKBACK_DAYS = 252  # ~12 months
SKIP_RECENT_DAYS = 21          # ~1 month, skipped to avoid short-term reversal


def momentum_12_2(price_data, formation_days=FORMATION_LOOKBACK_DAYS,
                   skip_days=SKIP_RECENT_DAYS):
    """Raw 12-2 momentum: cumulative return from t-12mo to t-2mo, skipping
    the most recent month. This is the RAW per-ticker signal -- the
    Dierkes & Krupski crash indicator (below) is applied to this before
    it's z-scored and enters the cross-sectional rank; z-scoring happens
    in momentum_score(), not here, since the crash adjustment needs the
    raw return magnitude.

    Returns a pandas Series indexed by ticker.
    """
    momentum = {}
    for ticker, df in price_data.items():
        if df is None or len(df) < formation_days + 1:
            momentum[ticker] = np.nan
            continue
        closes = df["Close"]
        # Window: from (formation_days) back, up to (skip_days) ago.
        # e.g. with 252/21: use closes[-252] as the start price and
        # closes[-21] as the end price, skipping the most recent 21 days.
        start_price = closes.iloc[-formation_days]
        end_price = closes.iloc[-skip_days] if skip_days > 0 else closes.iloc[-1]
        if start_price and start_price > 0:
            momentum[ticker] = (end_price / start_price) - 1.0
        else:
            momentum[ticker] = np.nan
    return pd.Series(momentum)


# ---------------------------------------------------------------------
# Dierkes & Krupski (2022) momentum crash indicator
# ---------------------------------------------------------------------

CRASH_VOL_TARGET_ANNUALIZED = 0.12  # 12% annualized vol target, per the paper


def bear_and_rebound_flags(market_returns, as_of_idx=None):
    """I_B (bear-market flag) and I_R (rebound flag), per Dierkes & Krupski.

    market_returns: a pandas Series of daily market (benchmark) returns,
    indexed chronologically (e.g. SPY), ending at "today" (or at
    as_of_idx if given, for backtesting -- never look past this point;
    this function is real-time-safe by construction since it only ever
    reads market_returns up to the given cutoff).

    I_B = 1 if the trailing 2-year cumulative market return is negative.
    I_R = 1 if I_B == 1 AND the most recent 1-month cumulative return
          is positive (a "rebound" within an ongoing bear market).

    Returns (I_B, I_R) as (0/1, 0/1).
    """
    series = market_returns if as_of_idx is None else market_returns.loc[:as_of_idx]
    if len(series) < FORMATION_LOOKBACK_DAYS * 2:
        # Not enough history for a reliable trailing-2-year read; treat
        # as "not in a bear market" rather than guessing.
        return 0, 0

    two_year_window = series.tail(FORMATION_LOOKBACK_DAYS * 2)
    two_year_cum_return = (1.0 + two_year_window).prod() - 1.0
    i_b = 1 if two_year_cum_return < 0 else 0

    if i_b == 0:
        return 0, 0

    one_month_window = series.tail(SKIP_RECENT_DAYS)
    one_month_cum_return = (1.0 + one_month_window).prod() - 1.0
    i_r = 1 if one_month_cum_return > 0 else 0

    return i_b, i_r


def momentum_portfolio_returns(price_data, formation_days=FORMATION_LOOKBACK_DAYS,
                                skip_days=SKIP_RECENT_DAYS, rebalance_every=21,
                                top_frac=0.3, bottom_frac=0.3):
    """Replicates a long-winners/short-losers momentum portfolio's own
    daily return series, re-forming the winner/loser split every
    `rebalance_every` trading days. This is needed for the crash
    indicator's beta check (below) -- Dierkes & Krupski's I_C flag
    depends on the MOMENTUM PORTFOLIO'S OWN beta going negative, not any
    individual stock's beta, so this has to be built from a historical
    cross-sectional ranking at each rebalance point, not computed
    per-ticker.

    This is the UNCACHED, deterministic version -- always walks the full
    history it's given. Use this directly in tests and backtesting,
    where a stale on-disk cache must never leak in. For live/daily use,
    call get_momentum_portfolio_returns() below instead.

    price_data: dict[str, DataFrame], all tickers in the universe
    (or an eligible subset), each with enough history to cover
    formation_days + the full lookback this will be called over.

    Returns a pandas Series of the momentum portfolio's daily returns,
    indexed by date, aligned across tickers' common date range.
    """
    # Build a common date index (intersection across all tickers with
    # sufficient history) so the portfolio return series is well-defined.
    frames = {t: df for t, df in price_data.items() if df is not None and len(df) >= formation_days + 1}
    if len(frames) < 10:
        return pd.Series(dtype=float)

    common_index = None
    for df in frames.values():
        idx = df.index
        common_index = idx if common_index is None else common_index.intersection(idx)
    common_index = common_index.sort_values()

    if len(common_index) < formation_days + rebalance_every:
        return pd.Series(dtype=float)

    closes = pd.DataFrame({t: df["Close"].reindex(common_index) for t, df in frames.items()})
    daily_returns = closes.pct_change()

    portfolio_returns = pd.Series(index=common_index, dtype=float)

    # Walk forward in rebalance_every-day blocks, re-forming winners/losers
    # at each block boundary using only data available up to that point.
    for start in range(formation_days, len(common_index) - 1, rebalance_every):
        formation_end_idx = start
        formation_start_idx = max(0, formation_end_idx - formation_days)
        # Skip the most recent skip_days within the formation window.
        ranking_prices = closes.iloc[formation_start_idx: formation_end_idx - skip_days]
        if len(ranking_prices) < 2:
            continue
        cum_returns = (ranking_prices.iloc[-1] / ranking_prices.iloc[0]) - 1.0
        cum_returns = cum_returns.dropna()
        if len(cum_returns) < 10:
            continue

        n_top = max(1, int(len(cum_returns) * top_frac))
        n_bottom = max(1, int(len(cum_returns) * bottom_frac))
        ranked = cum_returns.sort_values(ascending=False)
        winners = ranked.index[:n_top]
        losers = ranked.index[-n_bottom:]

        block_end = min(start + rebalance_every, len(common_index))
        block_dates = common_index[start:block_end]
        for date in block_dates:
            winner_ret = daily_returns.loc[date, winners].mean()
            loser_ret = daily_returns.loc[date, losers].mean()
            if pd.notna(winner_ret) and pd.notna(loser_ret):
                portfolio_returns.loc[date] = winner_ret - loser_ret

    return portfolio_returns.dropna()


# ---------------------------------------------------------------------
# Disk cache for momentum_portfolio_returns -- see module docstring.
#
# Deliberately a standalone, self-contained pickle cache rather than
# reusing core/price_cache.py's internal format: that module caches raw
# OHLCV price history per ticker, a different shape of data from a
# single replicated portfolio return series. If a project-wide cache
# convention emerges later, this can be pointed at it by changing
# MOMENTUM_PORTFOLIO_CACHE_FILE.
# ---------------------------------------------------------------------

# Assumes the same CWD convention as core/scan_suffixes.py (run from
# src/, with a sibling ../data directory at the project root).
MOMENTUM_PORTFOLIO_CACHE_DIR = Path("../data/profile_3_cache")
MOMENTUM_PORTFOLIO_CACHE_FILE = MOMENTUM_PORTFOLIO_CACHE_DIR / "momentum_portfolio_returns.pkl"

# How many calendar days old the cache is allowed to be before a fresh
# recompute is forced. Approximated in calendar days rather than exact
# trading days -- being off by a weekend at a multi-week cadence is
# immaterial. Defaults to roughly one rebalance_every window (21
# trading days ~ 29 calendar days); callers wiring up the momentum
# sleeve in sleeves.py can pass a longer value (e.g. matching momentum's
# full ~3-month sleeve cadence) if they want to cache even more
# aggressively.
MOMENTUM_PORTFOLIO_CACHE_MAX_STALENESS_DAYS = 7


def _load_momentum_portfolio_cache(cache_path):
    """Returns the cached {"computed_through": Timestamp, "series": Series}
    dict, or None on any miss/corruption. Never raises -- a bad or
    missing cache file should always fall back to a fresh computation,
    not crash the daily run.
    """
    cache_path = Path(cache_path)
    if not cache_path.exists():
        return None
    try:
        with open(cache_path, "rb") as f:
            payload = pickle.load(f)
        if "computed_through" not in payload or "series" not in payload:
            return None
        return payload
    except (pickle.PickleError, EOFError, OSError, ValueError, AttributeError):
        return None


def _save_momentum_portfolio_cache(cache_path, computed_through, series):
    cache_path = Path(cache_path)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"computed_through": computed_through, "series": series}
    with open(cache_path, "wb") as f:
        pickle.dump(payload, f)


def get_momentum_portfolio_returns(price_data, cache_path=MOMENTUM_PORTFOLIO_CACHE_FILE,
                                    max_staleness_days=MOMENTUM_PORTFOLIO_CACHE_MAX_STALENESS_DAYS,
                                    force_refresh=False, **kwargs):
    """Cache-aware wrapper around momentum_portfolio_returns(). This is
    what daily_runner.py / the momentum sleeve should call in live use.

    Behavior:
      - If a cache file exists, isn't corrupted, and was computed within
        max_staleness_days of the latest date available in price_data,
        the cached series is returned as-is -- no recomputation.
      - Otherwise (no cache, corrupted cache, stale cache, or
        force_refresh=True), momentum_portfolio_returns() is run fresh
        over the given price_data and the result is cached to disk
        before being returned.
      - An empty result (e.g. too few tickers with sufficient history)
        is never cached, so a transient data gap doesn't lock in a
        permanently-empty cache.

    kwargs are forwarded to momentum_portfolio_returns() (formation_days,
    skip_days, rebalance_every, top_frac, bottom_frac).
    """
    valid_frames = [df for df in price_data.values() if df is not None and len(df) > 0]
    if not valid_frames:
        return pd.Series(dtype=float)
    latest_available_date = max(df.index.max() for df in valid_frames)

    if not force_refresh:
        cached = _load_momentum_portfolio_cache(cache_path)
        if cached is not None:
            staleness = (latest_available_date - cached["computed_through"]).days
            if staleness < max_staleness_days:
                return cached["series"]

    series = momentum_portfolio_returns(price_data, **kwargs)
    if not series.empty:
        _save_momentum_portfolio_cache(cache_path, series.index.max(), series)
    return series


def momentum_rolling_beta(momentum_portfolio_rets, market_returns, window=126):
    """Momentum portfolio's own rolling CAPM beta vs. the market, over the
    trailing `window` trading days (~126 = ~6 months, per Dierkes &
    Krupski). Returns a float (the most recent beta), or None if there's
    not enough overlapping history.
    """
    aligned = pd.concat(
        [momentum_portfolio_rets.rename("mom"), market_returns.rename("mkt")],
        axis=1, join="inner",
    ).tail(window)
    aligned = aligned.dropna()
    if len(aligned) < window // 2:
        return None

    covariance = aligned["mom"].cov(aligned["mkt"])
    market_variance = aligned["mkt"].var()
    if not market_variance or market_variance == 0:
        return None
    return covariance / market_variance


def crash_indicator(market_returns, momentum_portfolio_rets, as_of_idx=None):
    """Full Dierkes & Krupski (2022) crash indicator, I_C.

    I_C = 1 only if: bear market (I_B) AND rebound within it (I_R) AND
    the momentum portfolio's own rolling beta has gone negative.

    Returns (i_c, beta) -- i_c is 0/1, beta is the rolling beta used
    (or None if beta couldn't be computed, in which case i_c is forced
    to 0 -- a crash flag should never fire on missing data).
    """
    i_b, i_r = bear_and_rebound_flags(market_returns, as_of_idx=as_of_idx)
    if i_r == 0:
        return 0, None

    beta = momentum_rolling_beta(momentum_portfolio_rets, market_returns)
    if beta is None:
        return 0, None

    i_c = 1 if beta < 0 else 0
    return i_c, beta


def apply_crash_adjustment(raw_momentum, momentum_portfolio_rets, i_c,
                            target_vol=CRASH_VOL_TARGET_ANNUALIZED, window=126):
    """Dierkes & Krupski's position rule:
        r_MOM,CI = (sigma_target^2 / sigma_hat^2) * (-1)^I_C * r_MOM

    Applied here to the per-ticker raw momentum SCORES (not realized
    portfolio returns) as a scaling + optional sign flip, before
    z-scoring: when I_C == 0, momentum is variance-scaled and kept
    long-winners/short-losers as normal (which cross-sectional ranking
    already does implicitly); when I_C == 1, the signal's sign flips --
    effectively ranking in favor of prior losers over prior winners.

    raw_momentum: pandas Series of per-ticker 12-2 raw returns (output
    of momentum_12_2()).
    momentum_portfolio_rets: the replicated portfolio return series
    (output of momentum_portfolio_returns() / get_momentum_portfolio_returns()),
    used only to estimate the realized variance for the vol-targeting
    scalar.

    Returns the adjusted raw momentum Series (still needs zscore_series()
    applied afterward to become the actual ranking input).
    """
    recent = momentum_portfolio_rets.tail(window)
    if len(recent) < window // 2:
        # Not enough data to estimate realized variance safely -- skip
        # vol targeting rather than scale by a noisy estimate, but still
        # apply the sign flip if I_C fired (that part is a hard rule).
        scalar = 1.0
    else:
        annualized_var = (recent.var() * TRADING_DAYS_PER_YEAR)
        scalar = (target_vol ** 2) / annualized_var if annualized_var and annualized_var > 0 else 1.0

    sign = -1.0 if i_c == 1 else 1.0
    return raw_momentum * scalar * sign


def momentum_score(price_data, market_returns, formation_days=FORMATION_LOOKBACK_DAYS,
                    skip_days=SKIP_RECENT_DAYS, use_cache=True,
                    cache_path=MOMENTUM_PORTFOLIO_CACHE_FILE,
                    max_staleness_days=MOMENTUM_PORTFOLIO_CACHE_MAX_STALENESS_DAYS,
                    force_refresh=False):
    """End-to-end momentum factor score: raw 12-2 momentum -> crash
    indicator check -> variance-scaled/sign-adjusted -> cross-sectional
    z-score. This is the function sleeves.py should call for the
    momentum sleeve's ranking input.

    use_cache=True (the default, intended for live/daily use) routes the
    expensive momentum_portfolio_returns() step through the disk cache
    described above. Pass use_cache=False for tests and backtesting,
    where determinism matters more than speed and a stale on-disk cache
    from a previous run or a previous backtest date must never leak in.
    """
    raw = momentum_12_2(price_data, formation_days=formation_days, skip_days=skip_days)

    if use_cache:
        portfolio_rets = get_momentum_portfolio_returns(
            price_data, cache_path=cache_path, max_staleness_days=max_staleness_days,
            force_refresh=force_refresh, formation_days=formation_days, skip_days=skip_days,
        )
    else:
        portfolio_rets = momentum_portfolio_returns(
            price_data, formation_days=formation_days, skip_days=skip_days,
        )

    i_c, beta = crash_indicator(market_returns, portfolio_rets)
    adjusted = apply_crash_adjustment(raw, portfolio_rets, i_c)
    return zscore_series(adjusted), {"crash_active": bool(i_c), "momentum_beta": beta}