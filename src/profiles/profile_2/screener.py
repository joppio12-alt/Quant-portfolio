"""
profiles/profile_2/screener.py

Zero-token pre-filter for Profile 2: ranks the full universe by a
composite value/quality score (same z-score ranking philosophy as
Profile 1's ADX/relative-strength composite), computed relative to
today's actual universe -- not fixed, hand-picked absolute thresholds.
Returns the top N ranked tickers as worth spending real tokens on for
the full persona evaluation.

N is a deliberately chosen, non-empirical number -- there's no backtest
to validate it against, same honest limitation as the rest of Profile 2
(see claude/trader-profiles/profile-2-warren-buffett.md).

Fundamentals cache (added 2026-12-15): previously fetch_fundamentals was
called fresh, every run, for the ENTIRE universe (~587 tickers), each
needing up to 4 separate yfinance network round-trips (.info,
.financials, .balance_sheet, .cashflow) -- sequential, uncached. This
made every screening pass take several minutes at best, and is almost
certainly what made a run "keep going" long enough to get cancelled
(2026-12-15). Fixed with the same disk-cache pattern Profile 3's
runner.py already uses for its own fundamentals needs (7-day staleness,
since these are quarterly-reported figures that don't change day to
day) -- scoped to its own cache file (data/profile_2_cache/
fundamentals_cache.pkl) rather than sharing Profile 3's, since the two
profiles' tickers/universes can diverge over time and there's no reason
one profile's cache hit/miss behavior should depend on the other
profile having run recently. The first run after this fix is still a
full, slow fetch -- nothing can avoid that -- every run after should be
fast, same as Profile 3's reruns already are.
"""

import math
import pickle
import statistics
import datetime
from pathlib import Path

from core.fundamentals import fetch_fundamentals

MIN_FIELDS_REQUIRED = 3  # need at least this many usable metrics to rank a ticker fairly
TOP_N = 10               # how many tickers get sent to the paid evaluation step

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
FUNDAMENTALS_CACHE_FILE = PROJECT_ROOT / "data" / "profile_2_cache" / "fundamentals_cache.pkl"
FUNDAMENTALS_CACHE_MAX_STALENESS_DAYS = 7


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


def get_fundamentals_cached(tickers, as_of_date=None, cache_path=FUNDAMENTALS_CACHE_FILE,
                             max_staleness_days=FUNDAMENTALS_CACHE_MAX_STALENESS_DAYS,
                             force_refresh=False):
    """Returns {ticker: Fundamentals}. Reuses the cache in full if it's
    fresh enough AND already covers every requested ticker; otherwise
    refetches only the tickers missing or added since the cache was
    built (a universe change shouldn't force refetching everyone),
    stamping the cache with today's date either way. Same logic as
    Profile 3's runner.py -- deliberately not shared code between the
    two, since each profile's cache is independent."""
    as_of_date = as_of_date or datetime.date.today().isoformat()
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

    if to_fetch:
        print(f"  Fetching fundamentals for {len(to_fetch)} ticker(s) "
              f"({len(tickers) - len(to_fetch)} already cached)...")
    for ticker in to_fetch:
        try:
            result[ticker] = fetch_fundamentals(ticker)
        except Exception as e:
            print(f"  Skipping fundamentals for {ticker}: {e}")

    _save_fundamentals_cache(result, as_of_date, cache_path)
    return result


def _zscores(values_by_ticker, invert=False):
    """values_by_ticker: {ticker: value or None}. Returns {ticker: zscore}
    for tickers with a finite, non-None value -- missing/NaN/inf entries
    are left out, not zero-filled, so they don't quietly skew the average."""
    present = {t: v for t, v in values_by_ticker.items()
               if v is not None and math.isfinite(v)}
    if len(present) < 2:
        return {}
    vals = list(present.values())
    mean = statistics.mean(vals)
    stdev = statistics.stdev(vals)
    if stdev == 0:
        return {t: 0.0 for t in present}
    sign = -1 if invert else 1
    return {t: sign * (v - mean) / stdev for t, v in present.items()}


def score_universe(tickers, force_refresh_fundamentals=False):
    """Fetches (cache-aware) fundamentals for every ticker, then scores
    each one by its average z-score across P/E, P/B, ROE, debt/equity,
    and FCF yield -- all relative to this universe today. P/E, P/B,
    debt/equity are inverted (lower is better) so every component's
    sign means the same thing: higher = better."""
    fundamentals_by_ticker = get_fundamentals_cached(
        tickers, force_refresh=force_refresh_fundamentals,
    )

    # Tripwire: with core/fundamentals.py's _clean() in place this should
    # never fire -- if it does, it tells us exactly which ticker/field
    # produced a bad value instead of a bare stack trace in _zscores.
    for ticker, f in fundamentals_by_ticker.items():
        for field_name, value in [("pe", f.pe), ("pb", f.pb), ("roe", f.roe),
                                   ("debt_to_equity", f.debt_to_equity),
                                   ("fcf_yield", f.fcf_yield)]:
            if value is not None and not math.isfinite(value):
                print(f"  WARNING: {ticker}.{field_name} is non-finite ({value}) -- should be impossible now")

    pe_z = _zscores({t: f.pe for t, f in fundamentals_by_ticker.items()}, invert=True)
    pb_z = _zscores({t: f.pb for t, f in fundamentals_by_ticker.items()}, invert=True)
    roe_z = _zscores({t: f.roe for t, f in fundamentals_by_ticker.items()})
    de_z = _zscores({t: f.debt_to_equity for t, f in fundamentals_by_ticker.items()}, invert=True)
    fcf_z = _zscores({t: f.fcf_yield for t, f in fundamentals_by_ticker.items()})

    scores = {}
    for ticker in tickers:
        components = [z.get(ticker) for z in (pe_z, pb_z, roe_z, de_z, fcf_z)]
        components = [c for c in components if c is not None]
        if len(components) < MIN_FIELDS_REQUIRED:
            continue  # not enough data to rank this ticker fairly
        scores[ticker] = sum(components) / len(components)

    return scores  # {ticker: composite_score}


def screen_tickers(tickers, top_n=TOP_N, force_refresh_fundamentals=False):
    scores = score_universe(tickers, force_refresh_fundamentals=force_refresh_fundamentals)
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)

    print(f"\nRanked {len(ranked)} tickers with enough data out of {len(tickers)} total\n")
    for ticker, score in ranked[:top_n]:
        print(f"  {ticker}: score={score:.3f}")

    return [ticker for ticker, _ in ranked[:top_n]]


if __name__ == "__main__":
    from core.daily_runner import load_latest_universe

    universe = load_latest_universe()
    all_tickers = list(set(universe["europe"] + universe["global"]))  # dedup (e.g. CRH appearing in both)

    flagged = screen_tickers(all_tickers)
    print(f"\nFlagged for full (paid) review: {flagged}")