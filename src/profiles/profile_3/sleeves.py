"""
profiles/profile_3/sleeves.py

Per-sleeve cross-sectional ranking and rebalance-clock state for
Profile 3. Each of the four factors (value, quality, momentum, low_vol)
is its own independent sleeve, per the "mixing, not integrating"
decision in claude/profile-3-quant-research.md -- ranked, selected, and
rebalanced on its own schedule, then combined at the portfolio level
with equal sleeve weight budgets.

This module decides WHICH tickers each sleeve holds and WHEN a sleeve's
holdings are allowed to change. It does NOT decide final position sizes
-- that's profiles/profile_3/sizing.py (Stage 3), which takes the
combined membership this module produces and re-weights it via
regime-aware HRP. The "naive weight" this module computes (equal weight
within a sleeve, equal budget across sleeves) is a placeholder so the
combined selection is well-defined before sizing.py exists, not the
final answer.

State persistence: like factors.py's momentum-portfolio cache, this
runs fresh every daily_runner invocation, so sleeve rebalance state
(each sleeve's last-rebalanced date and current holdings) is persisted
to disk under ../data/profile_3_cache/ -- same directory convention as
factors.py's cache, kept as a separate file since this is sleeve
membership state, not a cached computation result.
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd

from profiles.profile_3.factors import (
    value_score,
    quality_score,
    low_vol_score,
    momentum_score,
)


# ---------------------------------------------------------------------
# Sleeve configuration: rebalance cadence (calendar-day approximation of
# the trading-day decay rates in Flint & Vermaak, same convention as
# factors.py's cache staleness) and how much of the ranked universe each
# sleeve selects into.
# ---------------------------------------------------------------------

SLEEVE_NAMES = ("value", "quality", "momentum", "low_vol")

SLEEVE_CONFIGS = {
    "momentum":  {"rebalance_interval_days": 90,  "top_frac": 0.2},  # ~3 months
    "value":     {"rebalance_interval_days": 105, "top_frac": 0.2},  # ~3-4 months
    "quality":   {"rebalance_interval_days": 135, "top_frac": 0.2},  # ~4-5 months
    "low_vol":   {"rebalance_interval_days": 165, "top_frac": 0.2},  # ~5-6 months
}

# Equal-weight the surviving factors (Beck et al. 2016 convention, also
# how the design doc resolves mixing's sleeve-level combination) rather
# than fitting combination weights.
SLEEVE_WEIGHT_IN_PORTFOLIO = 1.0 / len(SLEEVE_NAMES)

SLEEVE_STATE_DIR = Path("../data/profile_3_cache")
SLEEVE_STATE_FILE = SLEEVE_STATE_DIR / "sleeve_state.json"


# ---------------------------------------------------------------------
# Sleeve state persistence
# ---------------------------------------------------------------------

def _default_sleeve_state():
    return {
        name: {"last_rebalanced": None, "holdings": {}}  # holdings: ticker -> within-sleeve weight
        for name in SLEEVE_NAMES
    }


def load_sleeve_state(path=SLEEVE_STATE_FILE):
    """Loads sleeve rebalance state from disk. Returns a fresh default
    state (every sleeve due for its first rebalance) on a missing or
    corrupted file -- never raises, since a bad state file should just
    mean "treat every sleeve as never-rebalanced," not crash the run.
    """
    path = Path(path)
    if not path.exists():
        return _default_sleeve_state()
    try:
        with open(path, "r") as f:
            raw = json.load(f)
    except (json.JSONDecodeError, OSError):
        return _default_sleeve_state()

    state = _default_sleeve_state()
    for name in SLEEVE_NAMES:
        if name in raw and isinstance(raw[name], dict):
            state[name]["last_rebalanced"] = raw[name].get("last_rebalanced")
            state[name]["holdings"] = raw[name].get("holdings", {})
    return state


def save_sleeve_state(state, path=SLEEVE_STATE_FILE):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(state, f, indent=2, default=str)


# ---------------------------------------------------------------------
# Rebalance-clock logic
# ---------------------------------------------------------------------

def sleeve_needs_rebalance(sleeve_name, state, as_of_date, force=False):
    """True if this sleeve has never been rebalanced, or its own
    rebalance_interval_days has elapsed since last_rebalanced (calendar-
    day approximation, consistent with factors.py's cache staleness
    convention -- being off by a weekend at a multi-week-to-multi-month
    cadence is immaterial).
    """
    if force:
        return True

    last_rebalanced = state[sleeve_name]["last_rebalanced"]
    if last_rebalanced is None:
        return True

    last_date = pd.Timestamp(last_rebalanced)
    as_of = pd.Timestamp(as_of_date)
    interval = SLEEVE_CONFIGS[sleeve_name]["rebalance_interval_days"]
    return (as_of - last_date).days >= interval


# ---------------------------------------------------------------------
# Sleeve membership selection
# ---------------------------------------------------------------------

def select_sleeve_members(factor_scores, top_frac):
    """Given a cross-sectional factor score Series, selects the top
    top_frac of tickers WITH A VALID (non-NaN) SCORE -- a ticker missing
    the data a factor needs is excluded from that sleeve's rank entirely,
    never defaulted in at the bottom or at average.

    Returns a dict {ticker: within_sleeve_weight}, equal-weighted across
    the selected set (this is the Stage-2 placeholder weight; Stage 3's
    HRP sizing replaces it for the final portfolio, but this needs to be
    well-defined for the mixing combination below and for anyone
    inspecting sleeve membership before Stage 3 exists).
    """
    valid_scores = factor_scores.dropna()
    if len(valid_scores) == 0:
        return {}

    n_select = max(1, int(len(valid_scores) * top_frac))
    selected = valid_scores.sort_values(ascending=False).head(n_select)
    weight = 1.0 / len(selected)
    return {ticker: weight for ticker in selected.index}


# ---------------------------------------------------------------------
# Per-sleeve score computation (dispatches to factors.py)
# ---------------------------------------------------------------------

def _compute_factor_scores(sleeve_name, fundamentals_by_ticker, price_data, market_returns,
                            momentum_kwargs=None):
    """Computes the raw cross-sectional score Series for one sleeve, plus
    an optional dict of extra diagnostics (currently only momentum
    returns one: {"crash_active": bool, "momentum_beta": float|None}).

    Returns (scores, extra_diagnostics_or_None).
    """
    if sleeve_name == "value":
        return value_score(fundamentals_by_ticker), None
    if sleeve_name == "quality":
        return quality_score(fundamentals_by_ticker), None
    if sleeve_name == "low_vol":
        return low_vol_score(price_data), None
    if sleeve_name == "momentum":
        kwargs = momentum_kwargs or {}
        scores, diagnostics = momentum_score(price_data, market_returns, **kwargs)
        return scores, diagnostics
    raise ValueError(f"Unknown sleeve: {sleeve_name}")


# ---------------------------------------------------------------------
# Main entry point: run all four sleeves for the current cycle
# ---------------------------------------------------------------------

def run_sleeves(fundamentals_by_ticker, price_data, market_returns, as_of_date,
                 state=None, force_rebalance=None, momentum_kwargs=None):
    """Runs one daily_runner cycle's worth of sleeve logic.

    For each sleeve: if it's due for rebalance (or named in
    force_rebalance), recompute its factor score across the universe and
    select new holdings; otherwise keep its existing holdings from state
    unchanged. Every sleeve's raw score is still computed and returned
    in diagnostics regardless of whether it rebalanced, since that's
    cheap and useful for monitoring -- only the HOLDINGS are gated by
    the rebalance clock, per the design doc's "recompute raw signal
    every cycle, only let target weights actually change on the sleeve's
    own interval" rule.

    state: a sleeve state dict as returned by load_sleeve_state(); if
    None, loads from the default SLEEVE_STATE_FILE path.
    force_rebalance: optional iterable of sleeve names to force-rebalance
    this cycle regardless of their clock (e.g. for testing or a manual
    override), or None.

    Returns (updated_state, diagnostics) where diagnostics is
    {sleeve_name: {"rebalanced": bool, "raw_scores": Series, "extra": dict|None}}.
    Does NOT save state to disk -- callers (daily_runner.py / tests)
    decide when to persist via save_sleeve_state(updated_state).
    """
    if state is None:
        state = load_sleeve_state()
    force_rebalance = set(force_rebalance or ())

    diagnostics = {}
    for sleeve_name in SLEEVE_NAMES:
        raw_scores, extra_diagnostics = _compute_factor_scores(
            sleeve_name, fundamentals_by_ticker, price_data, market_returns,
            momentum_kwargs=momentum_kwargs,
        )

        rebalanced = sleeve_needs_rebalance(
            sleeve_name, state, as_of_date, force=sleeve_name in force_rebalance,
        )

        if rebalanced:
            top_frac = SLEEVE_CONFIGS[sleeve_name]["top_frac"]
            new_holdings = select_sleeve_members(raw_scores, top_frac)
            state[sleeve_name]["holdings"] = new_holdings
            state[sleeve_name]["last_rebalanced"] = pd.Timestamp(as_of_date).isoformat()

        diagnostics[sleeve_name] = {
            "rebalanced": rebalanced,
            "raw_scores": raw_scores,
            "extra": extra_diagnostics,
        }

    return state, diagnostics


# ---------------------------------------------------------------------
# Combining sleeves (mixing, not integrating -- see design doc)
# ---------------------------------------------------------------------

def combine_sleeves(state):
    """Combines the four sleeves' current holdings into one naive
    pre-sizing portfolio weight per ticker, via mixing: each sleeve gets
    an equal portfolio weight budget (SLEEVE_WEIGHT_IN_PORTFOLIO), spent
    equally across that sleeve's own selected tickers. A ticker held by
    more than one sleeve simply accumulates weight from each -- this is
    mixing's core mechanic (a stock strong on one factor but mediocre
    overall still gets partial weight via its one strong sleeve, rather
    than being excluded the way an integrated composite-score cutoff
    would).

    Returns a dict {ticker: combined_naive_weight}, summing to <= 1.0
    (exactly 1.0 if every sleeve has at least one holding). This is the
    MEMBERSHIP + a placeholder weight for Stage 3 -- sizing.py takes the
    tickers with nonzero weight here as the held universe and re-derives
    their actual portfolio weights via regime-aware HRP; it is not
    expected to reuse these naive weights directly.
    """
    combined = {}
    for sleeve_name in SLEEVE_NAMES:
        holdings = state[sleeve_name]["holdings"]
        for ticker, within_sleeve_weight in holdings.items():
            contribution = SLEEVE_WEIGHT_IN_PORTFOLIO * within_sleeve_weight
            combined[ticker] = combined.get(ticker, 0.0) + contribution
    return combined