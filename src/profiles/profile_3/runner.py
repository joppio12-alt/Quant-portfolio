"""
profiles/profile_3/runner.py

Entrypoint for Profile 3 (The Full In-Depth Quant). Invoked daily by the
same launcher as Profile 1 (core/run_daily.py --profiles 1 3), but as of
2026-12-14 only actually executes a full cycle once every
WEEKLY_CADENCE_DAYS -- see "Weekly cadence restored" below. Each of the
four sleeves still only actually rebalances on its own clock (see
sleeves.py); the outer runner cadence is a separate thing entirely, and
has swung twice now: originally weekly(-ish) with a staleness check,
switched to daily on 2026-12-10 (see below), switched back to weekly on
2026-12-14 once the daily switch was shown to actively hurt performance.
Follows the same standalone-runner pattern as profiles/profile_2/runner.py
-- Profile 3's flow (four factor sleeves -> regime-aware HRP sizing)
doesn't fit daily_runner.py's generic position-based abstraction
(add_entry_signal/check_exit/trading_days_held), built for Profile 1's
single-ticker trend model, so it isn't registered in PROFILE_REGISTRY.

Weekly cadence restored (2026-12-14): the 2026-12-10 switch to daily
cadence was made to match Profile 1's launcher rhythm, not because
anything in this profile's own research (claude/profile-3-quant-research.md)
called for daily resolution -- every sleeve's own rebalance clock operates
on a monthly scale (momentum ~3mo, value ~3-4mo, quality ~4-5mo, low-vol
~5-6mo), so refitting the regime/HRP sizing layer daily was always a
mismatch with what the underlying signals actually need. The
2026-12-14 cadence re-investigation (claude/development-backlog.md item 7,
claude/session-recap-2026-12-14.md) confirmed this empirically: at an
identical sizing_mode (hrp_no_trim) and cap, weekly-step backtests beat
daily-step backtests by ~1.4-1.9pp of CAGR, consistently across two
separate cap values, with no evidence of a compensating missed-opportunity
cost (weekly actually had MORE entries/exits than daily over the same
window, not fewer). Since the launcher (core/run_daily.py) still invokes
every profile's runner daily for operational simplicity, this module now
gates its own cycle: WEEKLY_CADENCE_DAYS (below) controls how many days
must have passed since the last COMMITTED cycle (tracked per-scenario in
a small JSON file, data/profile_3_cache/last_run_<scenario>.json, written
only on commit -- a discarded/test run doesn't advance the clock, same
discipline as every other piece of state here) before run() does anything
beyond printing a skip message and returning. Pass --force on the command
line to bypass the gate for a one-off manual run (testing, backfill,
investigating something) without disturbing the schedule.

Cycle, each run:
  1. Load the universe + current portfolio state, download enough price
     history to support both factor formation and the 2-year regime
     lookback (sizing.REGIME_LOOKBACK_DAYS).
  2. Fetch (disk-cached) fundamentals for every ticker the sleeves might
     need, build the blended "market" return series sleeves/sizing both
     use for the momentum crash indicator and the regime model
     (0.5*Europe + 0.5*Global benchmark daily returns -- the blend was
     an explicit choice: the universe mixes both tracks and neither
     paper's original methodology prescribes a single proxy).
  3. sleeves.run_sleeves() -- each sleeve rebalances on its own clock;
     sleeves.combine_sleeves() -- equal-budget mix across the four,
     giving the combined MEMBERSHIP (and a naive within-sleeve weight
     that sizing then overrides).
  4. sizing.size_portfolio() -- regime-aware HRP over that membership.
     This is the actual weight the portfolio sizes toward. It is
     recomputed every cycle (cheap, keeps the regime-persistence
     counter and raw HRP solution current even on a quiet day), but --
     see the rebalance-event gating below, added 2026-12-10 -- a fresh
     weights vector does NOT by itself mean existing positions get
     retraded.
  5. reflection.maybe_reflect() -- bounded sanity check against the
     Obsidian persona doc, computed BEFORE the commit prompt so a
     FLAGGED/UNAVAILABLE result is visible to the human in the loop
     deciding whether to commit. It never blocks or alters a trade by
     itself.
  6. Diff target weights against current holdings and trade the
     difference, then the same single commit/discard gate every other
     profile uses.

Rebalance-event gating for trims/top-ups (added 2026-12-10): per the
design doc (claude/profile-3-quant-research.md, "Reconciling differing
rebalance cadences") and the persona doc's own stated principles
("Respect regime, but earn the complexity" / "Trade the signal, not the
whole rebalance, at once"), the sizing layer is only supposed to
actually retrade a position when something has genuinely changed --
either a sleeve's own clock just fired (membership changed), or the
regime-persistence gate just confirmed a real regime change (Costa &
Kwon's own best-performing variant, "dynamic rebalancing," is exactly
this: only rebalance when a regime change is confirmed persistent, not
on every single-period signal flicker). Before this fix, switching this
module to run daily (instead of the old weekly-ish staleness-gated
cadence) meant sizing's regime-HMM-plus-HRP solution was being refit
AND retraded every single day regardless -- since that solution is
naturally noisy day to day on a 2-year factor-return lookback, this
produced constant small trims/top-ups of positions nothing had actually
happened to, each paying a transaction fee, which is what drove the
-10.62% CAGR backtest result on 2026-12-10 (2343 trims + 773 top-ups
against only 1597 entries and 87 exits over ~3.5 simulated years --
almost all of that churn was sizing noise, not real membership or
regime activity). A rebalance EVENT this cycle is defined as: at least
one sleeve actually rebalanced (sleeve_diagnostics[name]["rebalanced"]
is True for any sleeve), OR sizing_diagnostics["regime_changed_confirmed"]
is True. Only on such a cycle do compute_trims/compute_topup_candidates
run at all; otherwise every currently-held position is left exactly as
it is. This does not affect EXITS or brand-new ENTRIES at all -- both
are already intrinsically tied to sleeve membership changes (a ticker
can only leave or join the target set when some sleeve's own clock just
fired), so they only ever occur on a day that's already a rebalance
event by this same definition; the gating only ever suppresses
resizing of a continuing position on an otherwise-quiet day.

Trimming disabled pending a sizing redesign (added 2026-12-14): the
2026-12-10/13 selection-vs-sizing decomposition (see
claude/session-recap-2026-12-13.md) confirmed continuous risk-parity
trimming was the dominant reason live performance trailed an
identical-picks, never-resized control by ~19pp of CAGR -- and that the
2026-12-11 drift-band fix below only recovered a small fraction of that
gap, because the underlying HRP weight solution swings by MORE than the
25% band on a regular basis, not as occasional noise. Rather than guess
at another band size, trimming is switched off entirely for now
(ENABLE_TRIMMING = False) while the real cause (HRP's global resolve
reacting to any sleeve membership change, and/or daily HMM regime-refit
instability) is still unresolved. This is a deliberate, temporary
simplification, not a final design: a winner is only ever sold in full
on exit (dropped from the target membership), never sold down while
still held. Top-ups and new entries are UNCHANGED by this -- they still
go through the rebalance-event gate and the drift band below. Tracked
as a future improvement in claude/development-backlog.md; re-enable by
flipping ENABLE_TRIMMING back to True once there's an actual fix for the
weight instability, not just because this flag is inconvenient.

Rebalance drift band for trims/top-ups (added 2026-12-11): see
REBALANCE_BAND_PCT's own docstring for the full rationale and the backtest
evidence behind it. In short: even on a rebalance-event cycle (above),
compute_trims/compute_topup_candidates now only actually resize a
position once its current weight has drifted from the fresh HRP target
by more than 25% (relative) -- a position within that band is left at
its current size. This is a second, per-ticker gate layered on top of
the per-cycle rebalance-event gate, not a replacement for it.

Three trade categories come out of that diff, using core/portfolio.py's
add_position/remove_position (whole position) and add_to_position/
trim_position/resize_position (partial resize of an existing position):
  - EXITS: held, no longer in the target set -> remove_position in full.
    Always executed first, unconditionally (frees cash, auto-approved
    like every other profile's exits).
  - TRIMS: held, still in the target set, but target_shares < current
    shares -> trim_position down to the new target immediately,
    unconditionally -- reducing risk/size is never cash-negative, so
    there's no reason to gate it behind the cash-reserve/priority logic
    below. UNLESS the trim itself is too small to clear the transaction-
    cost filter, in which case the position is left at its current size
    this cycle. Only computed at all on a rebalance-event cycle (see
    above).
  - NEW ENTRIES and TOP-UPS compete for the same limited cash, so they're
    merged into one priority queue ranked by target weight, highest-
    conviction first (Arnott/Li/Linnainmaa priority-best logic), and
    filled while cash remains above the reserve floor. A candidate that
    doesn't fit is skipped (not blocking), and smaller candidates later
    in the queue are still attempted. New entries use add_position; a
    top-up on a currently-held ticker uses resize_position so its cost
    basis becomes the correct weighted-average rather than a second,
    separate lot. Top-ups are only computed at all on a rebalance-event
    cycle (see above); new entries are unaffected by the gating (see
    above) since they only ever arise on such a cycle anyway.

Every candidate trade (new entry, top-up, or trim) is also passed through
a transaction-cost filter (_passes_cost_filter) before being considered --
a flat per-trade brokerage fee against a small trade value can represent
a large, immediate, structural loss that a factor premium has no realistic
chance of recovering. Exits are deliberately exempt: dropping a name from
the target set is a strategy-fit decision, not a sizing decision, and is
always executed regardless of trade size.

Sleeve state, regime state, and the portfolio itself are all only
persisted to disk on commit -- a discarded/test run leaves no trace,
same discipline as every other profile. The one exception is the
reflection log (reflection.write_reflection_log, called inside
maybe_reflect): it's a standing audit trail of every sanity check this
profile has ever run, deliberately independent of whether that
cycle's trades were committed -- see reflection.py's docstring.

Every executed trade (exit, trim, new entry, top-up) is collected into
trade_log_entries as it's applied to portfolio_state, then -- ONLY if
the cycle is committed -- written out via core.trade_log.log_trade
inside the same `if choice == "y":` block that saves everything else.
A discarded run must leave no trace, same as save_portfolio/sleeve-
state/regime-state/log_daily_snapshot/the vault note.
"""

import argparse
import datetime
import json
import math
import pickle
from pathlib import Path

import pandas as pd

from core.portfolio import (
    load_portfolio, save_portfolio, held_tickers, total_invested,
    position_count, add_position, remove_position, resize_position,
    current_value, unrealized_pnl,
)
from core.price_cache import get_price_history, get_benchmark_history
from core.daily_runner import load_latest_universe, log_daily_snapshot, BENCHMARKS
from core.vault_log import write_vault_log
from core.fundamentals import fetch_fundamentals, Fundamentals
from core.trade_log import log_trade

from profiles.profile_3.sleeves import (
    SLEEVE_NAMES, load_sleeve_state, save_sleeve_state, run_sleeves, combine_sleeves,
)
from profiles.profile_3.sizing import (
    REGIME_LOOKBACK_DAYS, load_regime_state, save_regime_state, size_portfolio,
)
from profiles.profile_3.reflection import maybe_reflect, STATUS_OK

PROFILE_NAME = "Profile 3 (Full Quant)"
DEFAULT_SCENARIO = "profile3_fresh"

# 2 calendar years of trading history (REGIME_LOOKBACK_DAYS=504 trading
# days) needs a comfortable calendar-day buffer once weekends/holidays
# are accounted for -- 760 clears that with room to spare, matching the
# same spirit as daily_runner.BENCHMARK_LOOKBACK_DAYS=730 but padded
# since sizing's own lookback is counted in trading days, not calendar.
PRICE_LOOKBACK_DAYS = 760
BENCHMARK_LOOKBACK_DAYS_P3 = 760

CASH_RESERVE_PCT = 0.05

# Trimming disabled for now (added 2026-12-14): see this module's docstring,
# "Trimming disabled pending a sizing redesign". ENABLE_TRIMMING = False means
# compute_trims is never called at all, live -- a winner is only ever sold in
# full on exit (dropped by the target membership), never sold down while still
# held. Flip this back to True once the sizing layer's day-to-day weight
# instability (see REBALANCE_BAND_PCT below, and claude/session-recap-2026-12-13.md)
# has an actual fix, rather than re-enabling it blind.
ENABLE_TRIMMING = False

# Rebalance drift band (added 2026-12-11): per claude/profile-3-quant-research.md
# ("Reconciling differing rebalance cadences"), citing Flint & Vermaak -- a
# high-turnover factor like momentum benefits more from deviation-triggered
# rebalancing (only rebalance once drift from target exceeds a threshold)
# than from moving every position to its freshly recomputed target on every
# rebalance event. The 2026-12-10 backtest's selection-vs-sizing decomposition
# confirmed this empirically: continuously trimming every position back to its
# new HRP target the instant any sleeve rebalanced or the regime-persistence
# gate fired was, on its own, responsible for +8.75pp of CAGR lost relative to
# an identical-picks control that never resized at all (0.19% -> 8.94% when
# trimming alone was disabled) -- removing the 5% position cap instead barely
# moved the result (-0.88pp), so the cap was never the problem. 25% is the
# relative-drift half of the long-standing "5/25" institutional rebalancing
# rule (the 5-percentage-point absolute half doesn't translate sensibly to
# Profile 3's much smaller ~5%-cap position sizes, so only the relative
# component is used here) -- a standard, pre-existing convention, not a value
# swept against this backtest. This does not replace the rebalance-event
# gating above (that decides whether a cycle considers resizing at all); the
# band decides, name by name within such a cycle, whether a position's drift
# from its fresh target is large enough to be worth trading rather than noise
# from a daily covariance re-fit. Re-validated 2026-12-14 at the restored weekly
# cadence/5% cap: band=0.25 vs. band=0.0 came back within noise of each other
# (10.28% vs. 10.08% CAGR), so left unchanged.
REBALANCE_BAND_PCT = 0.25

FUNDAMENTALS_CACHE_FILE = Path("../data/profile_3_cache/fundamentals_cache.pkl")
FUNDAMENTALS_CACHE_MAX_STALENESS_DAYS = 7

# Weekly cadence gating (restored 2026-12-14 -- see module docstring,
# "Weekly cadence restored"). The launcher still invokes this module's
# run() every day; WEEKLY_CADENCE_DAYS controls how many days must have
# passed since the last COMMITTED cycle (per scenario, since
# profile3_fresh and profile3_holdings each run on their own clock) before
# a cycle actually executes rather than printing a skip message and
# returning immediately. --force bypasses this for a one-off manual run.
WEEKLY_CADENCE_DAYS = 7
LAST_RUN_DIR = Path("../data/profile_3_cache/")


def _last_run_file(scenario):
    return LAST_RUN_DIR / f"last_run_{scenario}.json"


def _load_last_run_date(scenario):
    """Returns the date.isoformat() of the last COMMITTED cycle for this
    scenario, or None if it's never been committed (or the file is
    missing/corrupt -- same fail-safe-by-running convention as the
    fundamentals cache: an unreadable state file means "run the cycle",
    never "silently skip forever")."""
    path = _last_run_file(scenario)
    if not path.exists():
        return None
    try:
        with open(path) as f:
            data = json.load(f)
        return datetime.date.fromisoformat(data["last_run_date"])
    except Exception:
        return None


def _save_last_run_date(scenario, as_of_date):
    path = _last_run_file(scenario)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump({"last_run_date": as_of_date}, f)


def parse_args():
    parser = argparse.ArgumentParser(description="Run the Profile 3 (Full In-Depth Quant) engine.")
    parser.add_argument("--scenario", default=DEFAULT_SCENARIO,
                         help=f"Portfolio scenario name. Defaults to {DEFAULT_SCENARIO!r}. "
                              "Must not collide with other profiles' scenario names.")
    parser.add_argument("--force-refresh-fundamentals", action="store_true",
                         help="Ignore the fundamentals cache and refetch every ticker from yfinance.")
    parser.add_argument("--force", action="store_true",
                         help=f"Bypass the {WEEKLY_CADENCE_DAYS}-day weekly cadence gate and run this "
                              "cycle regardless of when the last committed cycle was. Does not change "
                              "the schedule -- the next cycle's gate still measures from whichever cycle "
                              "actually gets committed, forced or not.")
    return parser.parse_args()

# --- Transaction cost model ------------------------------------------------
# DEGIRO (NL account) per-trade flat fees, approximate, late 2026. These are
# flat-EUR, not percentage-based, which is what makes them dangerous for an
# ERC/HRP-sized portfolio: a trade sized purely by target weight can be
# economically nonsensical once a fixed cost is paid on top of it. This has
# nothing to do with the factor model itself -- it's a real execution
# constraint the sizing step has no visibility into, so it's enforced here,
# after sizing, as a trade-level gate, uniformly across all candidates (no
# per-name judgment calls, consistent with this profile's fully rules-based
# design).
EXCHANGE_FEES = {
    ".AS": 3.00,   # Euronext Amsterdam
}
DEFAULT_EXCHANGE_FEE = 4.90  # XETRA/Paris/Milan/Madrid/Brussels/Helsinki/other EU
US_EXCHANGE_FEE = 2.00       # no suffix -> NYSE/NASDAQ

MAX_FEE_RATIO = 0.015   # skip a trade if the estimated fee exceeds 1.5% of its value
MIN_TRADE_VALUE = 50.0  # and skip a trade worth less than this outright, regardless of ratio


def _estimate_fee(ticker: str) -> float:
    for suffix, fee in EXCHANGE_FEES.items():
        if ticker.endswith(suffix):
            return fee
    if "." not in ticker:
        return US_EXCHANGE_FEE
    return DEFAULT_EXCHANGE_FEE


def _passes_cost_filter(ticker: str, trade_value: float) -> bool:
    """True if a trade of this size is economical enough to place at all."""
    if trade_value < MIN_TRADE_VALUE:
        return False
    fee = _estimate_fee(ticker)
    return (fee / trade_value) <= MAX_FEE_RATIO

# ---------------------------------------------------------------------------
# Fundamentals cache -- yfinance fundamentals are slow to fetch one ticker at
# a time and change slowly (quarterly), so cache them the same way factors.py
# caches the momentum portfolio series and factor_data.py caches Fama-French:
# a pickle file, calendar-day staleness check, safe fallback on any corrupt
# or missing cache, never persisted as an empty result.
# ---------------------------------------------------------------------------

def _load_fundamentals_cache(path=FUNDAMENTALS_CACHE_FILE):
    if not path.exists():
        return None
    try:
        with open(path, "rb") as f:
            cache = pickle.load(f)
        if "computed_on" not in cache or "fundamentals_by_ticker" not in cache:
            return None
        return cache
    except Exception:
        return None


def _save_fundamentals_cache(fundamentals_by_ticker, as_of_date, path=FUNDAMENTALS_CACHE_FILE):
    if not fundamentals_by_ticker:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        pickle.dump({"computed_on": as_of_date, "fundamentals_by_ticker": fundamentals_by_ticker}, f)


def get_fundamentals_cached(tickers, as_of_date, cache_path=FUNDAMENTALS_CACHE_FILE,
                             max_staleness_days=FUNDAMENTALS_CACHE_MAX_STALENESS_DAYS,
                             force_refresh=False):
    """Returns {ticker: Fundamentals}. Reuses the cache in full if it's
    fresh enough AND already covers every requested ticker; otherwise
    refetches only the tickers missing or added since the cache was built
    (a universe change shouldn't force refetching everyone), stamping the
    cache with today's date either way."""
    cache = None if force_refresh else _load_fundamentals_cache(cache_path)
    cached_by_ticker = {}
    cache_is_fresh = False

    if cache is not None:
        computed_on = datetime.date.fromisoformat(cache["computed_on"])
        today = datetime.date.fromisoformat(as_of_date)
        cache_is_fresh = (today - computed_on).days <= max_staleness_days
        cached_by_ticker = cache["fundamentals_by_ticker"]

    result = {}
    to_fetch = []
    for ticker in tickers:
        if cache_is_fresh and ticker in cached_by_ticker:
            result[ticker] = cached_by_ticker[ticker]
        else:
            to_fetch.append(ticker)

    for ticker in to_fetch:
        try:
            result[ticker] = fetch_fundamentals(ticker)
        except Exception as e:
            print(f"  Skipping fundamentals for {ticker}: {e}")

    _save_fundamentals_cache(result, as_of_date, cache_path)
    return result


def _blended_market_returns(benchmarks: dict) -> pd.Series:
    """0.5*Europe + 0.5*Global daily returns, aligned on their common
    trading days (inner join) -- the single 'market' series the momentum
    crash indicator and the regime model both consume."""
    closes = pd.concat(
        {name: df["Close"] for name, df in benchmarks.items()},
        axis=1, join="inner",
    )
    daily_returns = closes.pct_change().dropna(how="all")
    return daily_returns.mean(axis=1)


def _current_price(price_data, ticker):
    """Returns the most recent available closing price for `ticker`, or
    None if there's no price data for it at all. Falls back to the last
    known valid (non-NaN) close -- printing a visible warning -- when
    the most recent row is missing data (e.g. a gap-fill miss in the
    price cache). This matters centrally here: every caller below
    (compute_exits, compute_new_buy_candidates, compute_trims,
    compute_topup_candidates) only guards against `price is None`, which
    does NOT catch a NaN float (NaN is not None) -- without this guard,
    a NaN close would have silently ridden through compute_exits into
    remove_position (corrupting cash to NaN on commit) or crashed the
    other three outright (int(nan) raises ValueError). Fixing it once
    here, rather than in each caller, is deliberate: every caller
    already funnels through this one function."""
    df = price_data.get(ticker)
    if df is None or len(df) == 0:
        return None
    close = float(df["Close"].iloc[-1])
    if math.isnan(close):
        valid = df[df["Close"].notna()]
        if valid.empty:
            return None
        close = float(valid["Close"].iloc[-1])
        print(f"  Warning: {ticker}'s latest close is missing/NaN -- using its last known valid "
              f"close ({close:.2f}) instead")
    return close


# ---------------------------------------------------------------------------
# Pure trade-decision logic -- deliberately separated from run()'s I/O
# (network calls, input() prompt, state mutation) so it can be unit tested
# against synthetic price_data/weights/portfolio state without touching
# yfinance or stdin. run() calls these, then applies the results.
# ---------------------------------------------------------------------------

def compute_exits(held, target_tickers, positions_by_ticker, price_data):
    """Tickers held but no longer in the target membership -> sell in full.
    Returns (exits, skipped_no_price)."""
    exits = []
    skipped = []
    for ticker in sorted(held - target_tickers):
        exit_price = _current_price(price_data, ticker)
        if exit_price is None:
            skipped.append(ticker)
            continue
        position = positions_by_ticker[ticker]
        exits.append({
            "ticker": ticker,
            "shares": position["shares"],
            "exit_price": exit_price,
            "proceeds": round(exit_price * position["shares"], 2),
        })
    return exits, skipped


def compute_new_buy_candidates(target_tickers, held, weights, sectors, price_data, portfolio_value):
    """Tickers newly entering the target membership (not currently held),
    sized off their full target weight. Returns (candidates, skipped),
    sorted highest target weight first. A candidate whose sizing rounds
    down to zero shares, or whose trade value isn't large enough to clear
    the transaction-cost filter, is reported in `skipped`, not silently
    dropped."""
    candidates = []
    skipped = []
    for ticker in sorted(target_tickers - held):
        price = _current_price(price_data, ticker)
        if price is None or price <= 0:
            skipped.append(f"{ticker} (no current price data)")
            continue
        weight = float(weights[ticker])
        shares = int((weight * portfolio_value) // price)
        if shares < 1:
            skipped.append(f"{ticker} (target allocation too small for one share)")
            continue
        cost = shares * price
        if not _passes_cost_filter(ticker, cost):
            skipped.append(f"{ticker} (trade value {cost:.2f} too small relative to est. fee "
                            f"{_estimate_fee(ticker):.2f} -- not cost-effective)")
            continue
        candidates.append({
            "kind": "new",
            "ticker": ticker,
            "sector": sectors.get(ticker, "Unknown"),
            "weight": weight,
            "price": price,
            "shares": shares,
            "cost": cost,
        })
    candidates.sort(key=lambda c: c["weight"], reverse=True)
    return candidates, skipped


def compute_trims(held, target_tickers, weights, price_data, positions_by_ticker, portfolio_value):
    """Held tickers still in the target membership whose target weight now
    implies FEWER shares than currently held -- trimmed down to the new
    target, UNLESS either (a) the position's current weight hasn't
    drifted from that target by more than REBALANCE_BAND_PCT (see that
    constant's docstring -- a small drift this cycle is treated as
    covariance-refit noise, not a real signal to sell a winner down), or
    (b) the trim is too small to clear the transaction-cost filter. In
    either case the position is left at its current size for this cycle.
    Returns (trims, skipped); each trim carries the ticker's new
    target_shares for resize_position to apply. `skipped` entries are
    full descriptive strings (no-price-data, within-band, or
    cost-filtered), not bare tickers.

    Caller (run()) only invokes this at all on a rebalance-event cycle --
    see this module's docstring, "Rebalance-event gating for
    trims/top-ups" -- that gate decides whether a CYCLE considers
    resizing at all; this function's own drift band is a second,
    per-ticker gate on top of that, deciding whether a given position's
    drift within such a cycle is actually worth trading.
    """
    trims = []
    skipped = []
    for ticker in sorted(held & target_tickers):
        price = _current_price(price_data, ticker)
        if price is None or price <= 0:
            skipped.append(f"{ticker} (no current price data)")
            continue
        weight = float(weights[ticker])
        current_shares = positions_by_ticker[ticker]["shares"]
        current_value_held = current_shares * price
        current_weight = (current_value_held / portfolio_value) if portfolio_value > 0 else 0.0
        target_shares = int((weight * portfolio_value) // price)
        if target_shares < current_shares:
            drift_ratio = ((current_weight - weight) / weight) if weight > 0 else float("inf")
            if drift_ratio < REBALANCE_BAND_PCT:
                skipped.append(f"{ticker} (drift {drift_ratio*100:.1f}% within the "
                                f"{REBALANCE_BAND_PCT*100:.0f}% no-trade band -- left at current size)")
                continue
            shares_sold = current_shares - target_shares
            proceeds = round(shares_sold * price, 2)
            if not _passes_cost_filter(ticker, proceeds):
                skipped.append(f"{ticker} (trim proceeds {proceeds:.2f} too small relative to est. fee "
                                f"{_estimate_fee(ticker):.2f} -- left at current size)")
                continue
            trims.append({
                "ticker": ticker,
                "price": price,
                "target_shares": target_shares,
                "shares_sold": shares_sold,
                "proceeds": proceeds,
            })
    return trims, skipped


def compute_topup_candidates(held, target_tickers, weights, price_data, positions_by_ticker, portfolio_value):
    """Held tickers still in the target membership whose target weight now
    implies MORE shares than currently held -- candidates to add to,
    competing for cash on the same priority footing as brand-new entries.
    A position whose current weight hasn't drifted below target by more
    than REBALANCE_BAND_PCT is left alone this cycle (same no-trade-band
    reasoning as compute_trims -- see that constant's docstring), as is
    one whose top-up is too small to clear the transaction-cost filter.
    Returns (candidates, skipped), sorted highest target weight first.

    Caller (run()) only invokes this at all on a rebalance-event cycle --
    see this module's docstring, "Rebalance-event gating for
    trims/top-ups" -- that gate decides whether a CYCLE considers
    resizing at all; this function's own drift band is a second,
    per-ticker gate on top of that, deciding whether a given position's
    drift within such a cycle is actually worth trading.
    """
    candidates = []
    skipped = []
    for ticker in sorted(held & target_tickers):
        price = _current_price(price_data, ticker)
        if price is None or price <= 0:
            continue
        weight = float(weights[ticker])
        current_shares = positions_by_ticker[ticker]["shares"]
        current_value_held = current_shares * price
        current_weight = (current_value_held / portfolio_value) if portfolio_value > 0 else 0.0
        target_shares = int((weight * portfolio_value) // price)
        shares_to_add = target_shares - current_shares
        if shares_to_add >= 1:
            drift_ratio = ((weight - current_weight) / weight) if weight > 0 else float("inf")
            if drift_ratio < REBALANCE_BAND_PCT:
                skipped.append(f"{ticker} (drift {drift_ratio*100:.1f}% within the "
                                f"{REBALANCE_BAND_PCT*100:.0f}% no-trade band -- left at current size)")
                continue
            cost = shares_to_add * price
            if not _passes_cost_filter(ticker, cost):
                skipped.append(f"{ticker} (top-up value {cost:.2f} too small relative to est. fee "
                                f"{_estimate_fee(ticker):.2f} -- not cost-effective)")
                continue
            candidates.append({
                "kind": "topup",
                "ticker": ticker,
                "weight": weight,
                "price": price,
                "shares": shares_to_add,
                "cost": cost,
                "target_shares": target_shares,
            })
    candidates.sort(key=lambda c: c["weight"], reverse=True)
    return candidates, skipped


def allocate_trades(candidates, portfolio_value, available_cash, cash_reserve_pct):
    """Walks a combined, priority-ordered list of 'new' and 'topup'
    candidates (each already sized, with precomputed shares/cost),
    filling each while enough cash remains above the reserve floor. A
    candidate that doesn't fit is skipped, not blocking -- smaller
    candidates later in the list are still attempted. Returns
    (to_execute, skipped_reasons); does NOT mutate any state -- the
    caller applies add_position (kind='new') or resize_position
    (kind='topup', target_shares) for each entry in to_execute, in order."""
    min_cash_reserve = cash_reserve_pct * portfolio_value
    running_cash = available_cash
    to_execute = []
    skipped = []
    for c in candidates:
        if running_cash - c["cost"] < min_cash_reserve:
            skipped.append(f"{c['ticker']} ({c['kind']}, insufficient cash under reserve floor)")
            continue
        to_execute.append(c)
        running_cash -= c["cost"]
    return to_execute, skipped


def run(scenario, force_refresh_fundamentals=False, force=False):
    as_of_date = datetime.date.today().isoformat()
    trade_log_entries = []  # collected as trades are computed; only written to disk if committed below

    # ---- Weekly cadence gate (restored 2026-12-14) ----
    # See module docstring, "Weekly cadence restored". The launcher
    # invokes this every day; most invocations should no-op here.
    last_run_date = _load_last_run_date(scenario)
    if not force and last_run_date is not None:
        days_since = (datetime.date.today() - last_run_date).days
        if days_since < WEEKLY_CADENCE_DAYS:
            print(f"Profile 3 ({scenario}): last committed cycle was {days_since} day(s) ago "
                  f"({last_run_date.isoformat()}); weekly cadence requires {WEEKLY_CADENCE_DAYS} -- "
                  "skipping this cycle. Pass --force to run anyway.")
            return

    portfolio_state = load_portfolio(scenario)
    held = held_tickers(portfolio_state)
    print(f"Profile 3 portfolio ({scenario}): cash={portfolio_state['cash']:.2f}, "
          f"invested={total_invested(portfolio_state):.2f}, open positions={position_count(portfolio_state)}")

    universe = load_latest_universe()
    all_tickers = list(set(universe["europe"] + universe["global"]))
    sectors = universe.get("sectors", {})
    download_list = sorted(set(all_tickers) | held)

    print(f"\nDownloading price history for {len(download_list)} tickers "
          f"({PRICE_LOOKBACK_DAYS}-day lookback)...")
    price_data = get_price_history(download_list, min_lookback_days=PRICE_LOOKBACK_DAYS)
    benchmarks = get_benchmark_history(BENCHMARKS, min_lookback_days=BENCHMARK_LOOKBACK_DAYS_P3)
    market_returns = _blended_market_returns(benchmarks)

    market_value_positions = current_value(portfolio_state, price_data)
    print(f"Mark-to-market: positions worth {market_value_positions:.2f} "
          f"(unrealized P&L: {unrealized_pnl(portfolio_state, price_data):+.2f}), "
          f"total portfolio value {portfolio_state['cash'] + market_value_positions:.2f}")

    print(f"Fetching fundamentals ({'forced refresh' if force_refresh_fundamentals else 'cache-aware'})...")
    fundamentals_by_ticker = get_fundamentals_cached(
        download_list, as_of_date, force_refresh=force_refresh_fundamentals,
    )

    sleeve_state = load_sleeve_state()
    regime_state = load_regime_state()

    print("\nRunning factor sleeves...")
    updated_sleeve_state, sleeve_diagnostics = run_sleeves(
        fundamentals_by_ticker, price_data, market_returns, as_of_date, state=sleeve_state,
    )
    for name in SLEEVE_NAMES:
        diag = sleeve_diagnostics[name]
        status = "rebalanced" if diag["rebalanced"] else "unchanged"
        print(f"  {name}: {status}")
        if diag["rebalanced"] and diag["extra"]:
            print(f"    extra: {diag['extra']}")

    combined = combine_sleeves(updated_sleeve_state)
    print(f"\nCombined membership: {len(combined)} ticker(s)")

    print("Sizing (regime-aware HRP)...")
    weights, updated_regime_state, sizing_diagnostics = size_portfolio(
        combined, price_data, regime_state=regime_state, as_of_date=as_of_date,
    )
    weights = pd.Series(weights, dtype=float)
    if sizing_diagnostics.get("note"):
        print(f"  note: {sizing_diagnostics['note']}")
    if sizing_diagnostics.get("used_static_fallback_covariance"):
        print("  (regime-aware covariance unavailable this cycle -- fell back to plain static covariance)")

    # ---- Rebalance-event gating for trims/top-ups (added 2026-12-10) ----
    # See this module's docstring for the full rationale. Entries/exits
    # are untouched by this -- they only ever arise on a cycle where some
    # sleeve's own clock just fired anyway, which already makes that
    # cycle a rebalance event by this same definition.
    sleeve_rebalanced_this_cycle = any(diag["rebalanced"] for diag in sleeve_diagnostics.values())
    regime_changed_this_cycle = bool(sizing_diagnostics.get("regime_changed_confirmed", False))
    rebalance_event = sleeve_rebalanced_this_cycle or regime_changed_this_cycle

    triggers = []
    if rebalance_event:
        if sleeve_rebalanced_this_cycle:
            triggers.append("sleeve membership changed")
        if regime_changed_this_cycle:
            triggers.append("regime change confirmed persistent")
        print(f"  Rebalance event this cycle ({', '.join(triggers)}) -- resizing existing positions.")
    else:
        print("  No rebalance trigger this cycle (no sleeve rebalanced, no confirmed regime change) -- "
              "existing positions left at current size; only membership-driven exits/entries apply.")

    print("\nRunning sanity-check reflection (if any sleeve rebalanced)...")
    reflection_result = maybe_reflect(
        sleeve_diagnostics, sleeve_state, updated_sleeve_state, as_of_date,
    )
    if reflection_result is None:
        print("  No sleeve rebalanced this cycle -- reflection not triggered.")
    else:
        print(f"  STATUS: {reflection_result['status']}")
        if reflection_result["status"] != STATUS_OK:
            print("  *** Reflection raised a concern -- review before committing ***")
            for concern in reflection_result.get("concerns", []):
                print(f"    - {concern}")
            print(f"  note: {reflection_result.get('note', '')}")

    # ---- Diff target weights against current holdings ----
    # Mark-to-market, not cost basis: every position's target size this
    # cycle is weight * portfolio_value, so if this were cost basis, a
    # position that's grown (or shrunk) in value since last cycle would
    # get its target size computed wrong -- not just new positions, every
    # held one, every cycle.
    portfolio_value = portfolio_state["cash"] + current_value(portfolio_state, price_data)
    positions_by_ticker = {p["ticker"]: p for p in portfolio_state["positions"]}
    target_tickers = set(weights.index)

    exits, skipped_exits = compute_exits(held, target_tickers, positions_by_ticker, price_data)
    for ticker in skipped_exits:
        print(f"  Skipping exit for {ticker}: no current price data")

    if ENABLE_TRIMMING and rebalance_event:
        trims, skipped_trims = compute_trims(
            held, target_tickers, weights, price_data, positions_by_ticker, portfolio_value,
        )
    else:
        trims, skipped_trims = [], []
    for reason in skipped_trims:
        print(f"  Skipping trim for {reason}")

    new_candidates, skipped_new = compute_new_buy_candidates(
        target_tickers, held, weights, sectors, price_data, portfolio_value,
    )
    for reason in skipped_new:
        print(f"  Skipping new buy candidate {reason}")

    if rebalance_event:
        topup_candidates, skipped_topups = compute_topup_candidates(
            held, target_tickers, weights, price_data, positions_by_ticker, portfolio_value,
        )
    else:
        topup_candidates, skipped_topups = [], []
    for reason in skipped_topups:
        print(f"  Skipping top-up candidate {reason}")

    print(f"\n{len(exits)} exit(s), {len(trims)} trim(s), {len(new_candidates)} new buy candidate(s), "
          f"{len(topup_candidates)} top-up candidate(s) (new+top-up prioritized by target weight).")

    # Exits, then trims -- both always free cash before anything is spent,
    # auto-approved same as every other profile (the single commit/discard
    # gate at the end is the actual approval point). Trims are never gated
    # by the cash reserve: shrinking a position can't make cash go negative.
    for e in exits:
        fee = _estimate_fee(e["ticker"])
        print(f"  SELL {e['ticker']}: {e['shares']} shares @ {e['exit_price']:.2f} "
              f"(proceeds ~{e['proceeds']:.2f}, fee ~{fee:.2f})")
        remove_position(portfolio_state, e["ticker"], e["exit_price"], fee=fee)
        trade_log_entries.append({
            "date": as_of_date, "ticker": e["ticker"], "action": "exit",
            "shares": e["shares"], "price": e["exit_price"],
            "reason": "exited target universe", "shares_after": 0,
        })

    for t in trims:
        fee = _estimate_fee(t["ticker"])
        print(f"  TRIM {t['ticker']}: sell {t['shares_sold']} shares @ {t['price']:.2f} "
              f"(proceeds ~{t['proceeds']:.2f}, fee ~{fee:.2f}, down to {t['target_shares']} shares)")
        resize_position(portfolio_state, t["ticker"], t["target_shares"], t["price"], fee=fee)
        trade_log_entries.append({
            "date": as_of_date, "ticker": t["ticker"], "action": "trim",
            "shares": t["shares_sold"], "price": t["price"],
            "reason": "rebalanced down to new target weight", "shares_after": t["target_shares"],
        })

    combined_candidates = sorted(new_candidates + topup_candidates, key=lambda c: c["weight"], reverse=True)
    to_execute, skipped_allocation = allocate_trades(
        combined_candidates, portfolio_value, portfolio_state["cash"], CASH_RESERVE_PCT,
    )

    buys_executed = []
    topups_executed = []
    for c in to_execute:
        if c["kind"] == "new":
            fee = _estimate_fee(c["ticker"])
            print(f"  BUY {c['ticker']} (weight={c['weight']:.3f}): {c['shares']} shares @ "
                  f"{c['price']:.2f} = {c['cost']:.2f} (fee ~{fee:.2f})")
            add_position(
                portfolio_state, ticker=c["ticker"], sector=c["sector"],
                entry_date=as_of_date, entry_price=c["price"], shares=c["shares"], fee=fee,
            )
            trade_log_entries.append({
                "date": as_of_date, "ticker": c["ticker"], "action": "entry",
                "shares": c["shares"], "price": c["price"],
                "reason": f"new entry, target weight {c['weight']:.3f}", "shares_after": c["shares"],
            })
            buys_executed.append(f"**{c['ticker']}** -- {c['shares']} shares @ {c['price']:.2f} "
                                  f"(target weight {c['weight']:.3f})")
        else:  # topup
            fee = _estimate_fee(c["ticker"])
            print(f"  TOP UP {c['ticker']} (weight={c['weight']:.3f}): +{c['shares']} shares @ "
                  f"{c['price']:.2f} = {c['cost']:.2f} (fee ~{fee:.2f}, up to {c['target_shares']} shares)")
            resize_position(portfolio_state, c["ticker"], c["target_shares"], c["price"], fee=fee)
            trade_log_entries.append({
                "date": as_of_date, "ticker": c["ticker"], "action": "add",
                "shares": c["shares"], "price": c["price"],
                "reason": f"top-up, target weight {c['weight']:.3f}", "shares_after": c["target_shares"],
            })
            topups_executed.append(f"**{c['ticker']}** -- +{c['shares']} shares @ {c['price']:.2f} "
                                    f"(now {c['target_shares']} shares, target weight {c['weight']:.3f})")

    if skipped_allocation:
        print("\nSkipped trade(s) (cash reserve floor):")
        for s in skipped_allocation:
            print(f"  {s}")

    unchanged = (held & target_tickers) - {t["ticker"] for t in trims} - {c["ticker"] for c in topup_candidates}
    if unchanged:
        print(f"\n{len(unchanged)} position(s) already at target size -- unchanged.")

    print("\nCommit this cycle's transactions to the saved portfolio state? (y/n):")
    choice = input("> ").strip().lower()
    if choice == "y":
        save_portfolio(portfolio_state, scenario)
        log_daily_snapshot(portfolio_state, scenario, as_of=as_of_date, price_data=price_data)
        save_sleeve_state(updated_sleeve_state)
        save_regime_state(updated_regime_state)
        _save_last_run_date(scenario, as_of_date)
        for entry in trade_log_entries:
            log_trade(scenario, entry["date"], entry["ticker"], entry["action"], entry["shares"],
                       entry["price"], entry["reason"], entry["shares_after"])

        vault_lines = ["## Sleeve activity"]
        for name in SLEEVE_NAMES:
            diag = sleeve_diagnostics[name]
            vault_lines.append(f"- **{name}**: {'rebalanced' if diag['rebalanced'] else 'unchanged'}"
                                + (f" -- {diag['extra']}" if diag["rebalanced"] and diag["extra"] else ""))

        vault_lines.append("\n## Sizing")
        if sizing_diagnostics.get("note"):
            vault_lines.append(f"- {sizing_diagnostics['note']}")
        if sizing_diagnostics.get("used_static_fallback_covariance"):
            vault_lines.append("- Regime-aware covariance unavailable -- used plain static covariance fallback.")
        if rebalance_event:
            vault_lines.append(f"- Rebalance event this cycle: {', '.join(triggers)} -- existing positions resized.")
        else:
            vault_lines.append("- No rebalance trigger this cycle -- existing positions left at current size.")

        vault_lines.append("\n## Reflection")
        if reflection_result is None:
            vault_lines.append("- Not triggered (no sleeve rebalanced this cycle).")
        else:
            vault_lines.append(f"- STATUS: {reflection_result['status']}")
            for concern in reflection_result.get("concerns", []):
                vault_lines.append(f"  - {concern}")
            if reflection_result.get("note"):
                vault_lines.append(f"- {reflection_result['note']}")

        vault_lines.append("\n## Actions taken")
        if exits:
            vault_lines.append("**Sold (full exit):**")
            for e in exits:
                vault_lines.append(f"- **{e['ticker']}** -- {e['shares']} shares @ {e['exit_price']:.2f}")
        if trims:
            vault_lines.append("**Trimmed:**")
            for t in trims:
                vault_lines.append(f"- **{t['ticker']}** -- sold {t['shares_sold']} shares @ {t['price']:.2f} "
                                    f"(down to {t['target_shares']} shares)")
        if buys_executed:
            vault_lines.append("**Bought (new):**")
            for line in buys_executed:
                vault_lines.append(f"- {line}")
        if topups_executed:
            vault_lines.append("**Topped up:**")
            for line in topups_executed:
                vault_lines.append(f"- {line}")
        if not exits and not trims and not buys_executed and not topups_executed:
            vault_lines.append("No transactions this cycle.")

        write_vault_log(scenario, PROFILE_NAME, vault_lines, portfolio_state, as_of=as_of_date, price_data=price_data)
        print("Committed -- portfolio state, sleeve/regime state, daily log, and vault note updated.")
    else:
        print("Discarded -- this was a test run, nothing was saved (sleeve/regime state unchanged).")


if __name__ == "__main__":
    args = parse_args()
    run(args.scenario, force_refresh_fundamentals=args.force_refresh_fundamentals, force=args.force)