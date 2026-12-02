"""
profiles/profile_2_screener.py

Zero-token pre-filter for Profile 2: ranks the full universe by a
composite value/quality score (same z-score ranking philosophy as
Profile 1's ADX/relative-strength composite), computed relative to
today's actual universe -- not fixed, hand-picked absolute thresholds.
Returns the top N ranked tickers as worth spending real tokens on for
the full persona evaluation.

N is a deliberately chosen, non-empirical number -- there's no backtest
to validate it against, same honest limitation as the rest of Profile 2
(see claude/trader-profiles/profile-2-warren-buffett.md).
"""

import math
import statistics
from core.fundamentals import fetch_fundamentals

MIN_FIELDS_REQUIRED = 3  # need at least this many usable metrics to rank a ticker fairly
TOP_N = 10               # how many tickers get sent to the paid evaluation step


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


def score_universe(tickers):
    """Fetches fundamentals for every ticker, then scores each one by
    its average z-score across P/E, P/B, ROE, debt/equity, and FCF yield
    -- all relative to this universe today. P/E, P/B, debt/equity are
    inverted (lower is better) so every component's sign means the same
    thing: higher = better."""
    fundamentals_by_ticker = {}
    for ticker in tickers:
        fundamentals_by_ticker[ticker] = fetch_fundamentals(ticker)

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


def screen_tickers(tickers, top_n=TOP_N):
    scores = score_universe(tickers)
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