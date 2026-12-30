"""
profiles/profile_4/pead_feed.py

Post-Earnings-Announcement Drift (PEAD) sleeve -- data feed and universe
eligibility layer. See claude/profile-4-event-driven-research.md for the
full research trail; the short version: Fink's (2020) literature review
found the surviving PEAD edge concentrates in stocks that are "difficult
to arbitrage" (small, low-liquidity, low-analyst-coverage, high
transaction cost) -- NOT in large caps, where Urgunde (2025) found none.
A Dec-15-2026 engineering diagnostic sampled 15 random tickers from this
project's real 587-ticker universe and found the SMALLEST was a $16.2B
company -- strong evidence this universe (S&P 500 + Nasdaq-100 + a
European blue-chip list, see core/universe.py) might have no genuine
small-cap tail at all, but that was only a 15-ticker SAMPLE, not a full
scan -- not strong enough evidence to commit a design decision to. This
module runs the real, full-universe check.

DELIBERATE DESIGN CHOICE, worth being explicit about: eligibility here
uses ABSOLUTE thresholds (a literal market-cap/volume/analyst-coverage
ceiling), not a RELATIVE ranking within this project's own universe (e.g.
"bottom quartile by market cap"). The research doc is explicit about why
a relative approach would be the wrong fix: "a $16B company bottom-ranked
among $400B peers is still large-cap, still has real institutional
attention, still isn't the illiquid/uncovered name type the literature
tested." Reproducing Fink's documented edge requires reproducing the
conditions it was actually found in, not just picking "whichever names in
THIS universe are relatively smaller."

THRESHOLDS ARE A FIRST-PASS, NOT LITERATURE-SOURCED EXACT NUMBERS: Fink's
review describes the concentration qualitatively (small / low liquidity /
low analyst coverage), not with one universally-cited numeric cutoff.
These three values are conventional proxies for "hard to arbitrage" used
widely in the small-cap/microstructure literature, not pulled from one
specific paper's own stated threshold -- flagged here so a future
decision to tighten/loosen them is recognized as a real, visible design
choice rather than an unexamined default:
  - market cap < $2B: a common small-cap ceiling (close to the Russell
    2000's own upper bound in practice).
  - average daily volume < 500,000 shares: a common illiquidity proxy.
  - analyst coverage < 5: a common low-coverage proxy. Per
    core/fundamentals.py's own documented caveat, numberOfAnalystOpinions
    is frequently None/missing in yfinance -- a MISSING value here is
    treated as "unknown," never as automatically eligible OR automatically
    excluded. Eligibility requires BOTH market cap and avg volume to clear
    their own thresholds (the two reliably-populated fields); analyst
    coverage is tracked and reported separately as a confirming signal
    when available, not required, per fundamentals.py's own guidance to
    "fall back to size/liquidity alone if it's missing often enough."

Caching: reuses the same cache-pattern as profiles/profile_3/runner.py's
get_fundamentals_cached() (pickle file, calendar-day staleness, safe
fallback on any corrupt/missing cache) but with its OWN cache file under
CACHE_DIR, independent of Profile 3's cache -- fetching all 587 tickers'
fundamentals one at a time via yfinance is slow (expect several minutes
on a full cold run), so this should only ever be refetched when actually
needed, never silently duplicated across profiles.

UNIVERSE-EXTENSION DECISION (2026-12-30): the full-universe scan above
found ZERO eligible names -- not a threshold-tuning artifact (the real
minimum market cap across all 587 tickers is $6.0B; even stretched to
S&P 600's own real upper bound of $12.1B, only a couple of names clear
size+liquidity, and every one of those has double-digit analyst
coverage, nothing like the "neglected" names Fink's review describes).
Decision: rather than loosen the eligibility thresholds until they admit
ordinary well-covered mid-caps (abandoning the premise, not fixing a
threshold), this sleeve gets its OWN small-cap sub-universe, built from
iShares' IWM (Russell 2000) ETF's public holdings -- a real, free, no-
signup CSV export (same "scrape a public list" approach core/universe.py
already uses for S&P 500/Nasdaq-100 via Wikipedia, just a purpose-built
holdings file instead of an HTML table). Russell 2000's real current
range ($146M-$2.7B, median $1.1B per Wikipedia, 2026-12-30) actually sits
in the range Fink's review and Martineau's "NYSE 20th percentile"
definition describe, unlike this project's existing universe.

DELIBERATELY NOT a shared universe extension: this new ~1,980-ticker
small-cap list is PEAD-ONLY, loaded and validated independently of
core.daily_runner.load_latest_universe() (which Profiles 1-3 and this
project's OTHER Profile-4 sleeves all still use untouched). Keeping it
sleeve-local avoids silently changing what Profiles 1-3 can trade, and
keeps the blast radius of small-cap data-quality issues (expected to be
real and worse than this project's large-cap experience so far -- small
caps are known to have messier/sparser yfinance coverage) contained to
this one sleeve.

Usage (from src/):
    python -m profiles.profile_4.pead_feed --scan-eligibility
    python -m profiles.profile_4.pead_feed --scan-eligibility --force-refresh
    python -m profiles.profile_4.pead_feed --build-small-cap-universe
"""

import argparse
import datetime
import io
import pickle
import time
from pathlib import Path

import pandas as pd
import requests

from core.daily_runner import load_latest_universe
from core.fundamentals import fetch_fundamentals
from core.universe import HEADERS, normalize_sector, validate_tickers

CACHE_DIR = Path("../data/profile_4_cache/")
PEAD_FUNDAMENTALS_CACHE_FILE = CACHE_DIR / "pead_fundamentals_cache.pkl"
PEAD_FUNDAMENTALS_MAX_STALENESS_DAYS = 30  # fundamentals (size/liquidity/coverage)
                                             # move slowly -- much less staleness-
                                             # sensitive than Profile 3's valuation
                                             # ratios, which use a 7-day cache window.

# See module docstring for why these are absolute, first-pass, not-
# literature-sourced-exact thresholds.
HARD_TO_ARBITRAGE_MARKET_CAP_MAX = 2_000_000_000       # $2B
HARD_TO_ARBITRAGE_AVG_VOLUME_MAX = 500_000              # shares/day
HARD_TO_ARBITRAGE_ANALYST_COVERAGE_MAX = 5              # analysts

IWM_HOLDINGS_CSV_URL = "https://www.ishares.com/us/products/239710/ishares-russell-2000-etf/latest-holdings.csv"
PEAD_UNIVERSE_SNAPSHOT_GLOB = "pead_small_cap_universe_*.json"


# ---------------------------------------------------------------------
# PEAD-only small-cap universe: fetched from iShares' IWM (Russell 2000)
# holdings CSV, validated, and snapshotted -- same two-step shape as
# core.universe.build_universe_snapshot() / load_latest_universe() (fetch
# + validate once, save a dated snapshot, load the latest snapshot on
# every ordinary run rather than re-fetching/re-validating ~2,000 tickers
# every time). See module docstring for why this is a SEPARATE universe
# from core.daily_runner.load_latest_universe(), not a shared extension.
# ---------------------------------------------------------------------

def fetch_russell2000_tickers() -> tuple:
    """Downloads iShares' IWM ETF's public holdings CSV and returns
    (tickers: list, sectors: dict) -- same return shape as
    core.universe.fetch_sp500_tickers()/fetch_nasdaq100_tickers(), just a
    purpose-built fund-holdings export instead of a Wikipedia table.

    Real structure confirmed via a live fetch (2026-12-30): 9 fund-
    summary header lines, a blank line, then the real header row
    ("Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Notional
    Value,Quantity,Price,Location,Exchange,Currency,FX Rate,Market
    Currency,Accrual Date"), then ~1,980 holdings rows, every one
    Asset Class == "Equity" in that fetch. No footer/disclaimer text was
    found after the holdings table -- but this does NOT hardcode "skip
    the first 10 lines"; it searches for the real header row by content,
    and filters to Asset Class == "Equity" defensively, so a stray non-
    equity row (not observed, but plausible in a fund holdings export)
    or a format change that adds/removes header lines doesn't silently
    corrupt the ticker list."""
    response = requests.get(IWM_HOLDINGS_CSV_URL, headers=HEADERS, timeout=30)
    response.raise_for_status()

    lines = response.text.splitlines()
    header_idx = next(
        (i for i, line in enumerate(lines) if line.strip().startswith('"Ticker"')
         or line.strip().startswith("Ticker,")),
        None,
    )
    if header_idx is None:
        raise ValueError("Could not find the holdings table's header row in the IWM CSV "
                          "(the file's format may have changed since 2026-12-30)")

    table = pd.read_csv(io.StringIO("\n".join(lines[header_idx:])), thousands=",")
    if "Asset Class" in table.columns:
        table = table[table["Asset Class"] == "Equity"]
    table = table[table["Ticker"].notna()]

    tickers = table["Ticker"].astype(str).str.strip().tolist()
    sectors = {
        ticker: normalize_sector(str(sector)) if pd.notna(sector) else "Unknown"
        for ticker, sector in zip(tickers, table.get("Sector", []))
    }
    return tickers, sectors


def build_pead_small_cap_universe_snapshot(verbose: bool = True) -> dict:
    """Fetches the IWM holdings list, validates every ticker against
    yfinance (same validate_tickers() used for the shared universe --
    expect this to be slow, several thousand tickers' worth of one-at-a-
    time yfinance calls, likely slower than core.universe's own "this
    will take a few minutes" Global-track validation since this list is
    ~3-4x larger), and saves a dated snapshot under CACHE_DIR. Returns the
    snapshot dict. Mirrors core.universe.build_universe_snapshot()'s
    shape ({"date", "tickers", "sectors"}) but under this sleeve's own
    cache directory, not core/universe.py's DATA_DIR -- this universe is
    PEAD-only (see module docstring)."""
    if verbose:
        print("Fetching IWM (Russell 2000) holdings...")
    tickers, sectors = fetch_russell2000_tickers()
    if verbose:
        print(f"Got {len(tickers)} tickers from the IWM holdings file. "
              f"Validating against yfinance (this will take a while)...")
    valid, invalid = validate_tickers(tickers)
    if verbose:
        print(f"Validated: {len(valid)} valid, {len(invalid)} invalid/unresolvable.")

    snapshot = {
        "date": datetime.date.today().isoformat(),
        "tickers": sorted(valid),
        "sectors": {t: sectors.get(t, "Unknown") for t in valid},
        "invalid_count": len(invalid),
    }

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    filename = CACHE_DIR / f"pead_small_cap_universe_{snapshot['date']}.json"
    import json
    with open(filename, "w") as f:
        json.dump(snapshot, f, indent=2)
    if verbose:
        print(f"Saved snapshot to {filename}")
    return snapshot


def load_latest_pead_universe() -> dict:
    """Loads the most recently saved PEAD small-cap universe snapshot.
    Raises FileNotFoundError (with a clear message, not a confusing
    IndexError on an empty glob) if build_pead_small_cap_universe_snapshot()
    has never been run -- same "load the latest dated snapshot" pattern
    as core.daily_runner.load_latest_universe(), scoped to this sleeve's
    own cache directory."""
    import json
    files = sorted(CACHE_DIR.glob(PEAD_UNIVERSE_SNAPSHOT_GLOB))
    if not files:
        raise FileNotFoundError(
            "No PEAD small-cap universe snapshot found. Run "
            "`python -m profiles.profile_4.pead_feed --build-small-cap-universe` first."
        )
    with open(files[-1]) as f:
        return json.load(f)


# ---------------------------------------------------------------------
# Fundamentals cache (own file, same pattern as profile_3/runner.py's
# get_fundamentals_cached -- see module docstring)
# ---------------------------------------------------------------------

def _load_fundamentals_cache(path: Path = PEAD_FUNDAMENTALS_CACHE_FILE):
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


def _save_fundamentals_cache(fundamentals_by_ticker: dict, as_of_date: str,
                              path: Path = PEAD_FUNDAMENTALS_CACHE_FILE) -> None:
    if not fundamentals_by_ticker:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        pickle.dump({"computed_on": as_of_date, "fundamentals_by_ticker": fundamentals_by_ticker}, f)


def get_pead_fundamentals_cached(tickers: list, as_of_date: str,
                                  cache_path: Path = PEAD_FUNDAMENTALS_CACHE_FILE,
                                  max_staleness_days: int = PEAD_FUNDAMENTALS_MAX_STALENESS_DAYS,
                                  force_refresh: bool = False, verbose: bool = True) -> dict:
    """Returns {ticker: Fundamentals}. Reuses the cache in full if fresh
    enough AND already covers every requested ticker; otherwise refetches
    only the tickers missing or newly added. A per-ticker fetch failure
    (bad ticker, yfinance hiccup) is logged and that ticker is simply
    excluded from the result -- never crashes the whole scan over one bad
    ticker, same resilience convention as edgar_feed.py's full-universe
    scans."""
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

    if verbose and to_fetch:
        print(f"Fetching fundamentals for {len(to_fetch)} of {len(tickers)} tickers "
              f"(the rest came from a fresh cache)...")

    # 2026-12-30 bug fix: the first real run against the ~1,743-ticker
    # small-cap universe (3x the shared 587-ticker universe) failed
    # EVERY SINGLE fetch -- "Crumb fetch rate-limited (HTTP 429)" followed
    # by 1743/1743 failures. This is Yahoo Finance's crumb/cookie auth
    # rate-limiter: once it 429s on the crumb endpoint, yfinance caches
    # that failure and every subsequent .info call in the same process
    # fails too, cascading one early rate-limit into a total wipeout --
    # it is not "1743 bad tickers," it's one choke point hit early and
    # never recovering. The shared 587-ticker scan apparently stayed under
    # whatever request-rate/volume threshold trips this; at 3x the volume
    # it didn't. Fixed with two independent changes, both scoped to this
    # PEAD-local loop only (core/fundamentals.py, used by every other
    # profile, is left untouched -- lower blast radius, matching this
    # sleeve's existing small-cap-universe design choice):
    #   1. A small fixed delay between calls, to stay under Yahoo's
    #      rate limiter in the first place rather than only reacting
    #      after it trips.
    #   2. A retry with exponential backoff on failure, since a transient
    #      429 is recoverable a few seconds later, but the old code
    #      treated it identically to "this ticker doesn't exist."
    # If retries are STILL failing after a run of consecutive failures,
    # that means the rate-limit has not cleared (sleeping longer within
    # the same run won't reliably fix a sustained block) -- so after
    # PERSISTENT_FAILURE_STREAK_LIMIT consecutive failures (post-retry)
    # the loop stops early and reports how far it got, rather than
    # burning through the remaining tickers on a connection that isn't
    # working, and rather than silently reporting a misleading "0 missing
    # data" the way the original bug did.
    INTER_CALL_DELAY_SECONDS = 0.3
    MAX_RETRIES_PER_TICKER = 2
    RETRY_BACKOFF_SECONDS = (2, 6)
    PERSISTENT_FAILURE_STREAK_LIMIT = 25

    failed = []
    consecutive_failures = 0
    stopped_early_at = None
    for i, ticker in enumerate(to_fetch):
        fetched = False
        last_error = None
        for attempt in range(MAX_RETRIES_PER_TICKER + 1):
            if attempt > 0:
                time.sleep(RETRY_BACKOFF_SECONDS[min(attempt - 1, len(RETRY_BACKOFF_SECONDS) - 1)])
            try:
                result[ticker] = fetch_fundamentals(ticker)
                fetched = True
                break
            except Exception as e:
                last_error = str(e)
                continue

        if fetched:
            consecutive_failures = 0
        else:
            failed.append((ticker, last_error))
            consecutive_failures += 1
            if consecutive_failures >= PERSISTENT_FAILURE_STREAK_LIMIT:
                stopped_early_at = i + 1
                if verbose:
                    print(f"  [warning] {consecutive_failures} consecutive fetch failures "
                          f"after {i + 1}/{len(to_fetch)} tickers -- this looks like a "
                          f"sustained rate-limit or outage, not bad individual tickers. "
                          f"Stopping early rather than burning through the rest on a "
                          f"connection that isn't recovering. Re-run later (the fundamentals "
                          f"cache already saved below will skip everything fetched so far).")
                break

        if verbose and (i + 1) % 50 == 0:
            print(f"  ...{i + 1}/{len(to_fetch)} fetched")
        time.sleep(INTER_CALL_DELAY_SECONDS)

    if failed:
        print(f"  [warning] {len(failed)} ticker(s) failed to fetch (after up to "
              f"{MAX_RETRIES_PER_TICKER} retries each) and are excluded: "
              f"{[t for t, _ in failed[:10]]}{'...' if len(failed) > 10 else ''}")
    if stopped_early_at is not None:
        print(f"  [warning] Stopped early at {stopped_early_at}/{len(to_fetch)} -- "
              f"{len(to_fetch) - stopped_early_at} tickers were never attempted this run.")

    _save_fundamentals_cache(result, as_of_date, cache_path)
    return result


# ---------------------------------------------------------------------
# Eligibility
# ---------------------------------------------------------------------

def is_hard_to_arbitrage(fundamentals) -> dict:
    """Returns {"eligible": bool, "reason": str, "market_cap": ...,
    "avg_volume": ..., "analyst_coverage": ..., "coverage_known": bool}.

    eligible requires BOTH market_cap and avg_volume to be present AND
    below their thresholds -- these are the two reliably-populated
    fields. analyst_coverage is reported but never REQUIRED (a missing
    value there doesn't exclude an otherwise-eligible ticker, per
    fundamentals.py's own documented caveat that it's frequently None) --
    when present, a coverage value at or above the threshold is recorded
    as a flag (passes_coverage_check: False) but does not override
    eligibility on its own, so this design can be revisited directly
    against the real missingness rate the scan below reports."""
    market_cap = fundamentals.market_cap
    avg_volume = fundamentals.avg_volume
    analyst_coverage = fundamentals.analyst_coverage

    if market_cap is None or avg_volume is None:
        return {
            "eligible": False, "reason": "missing market_cap or avg_volume data",
            "market_cap": market_cap, "avg_volume": avg_volume,
            "analyst_coverage": analyst_coverage, "coverage_known": analyst_coverage is not None,
            "passes_coverage_check": None,
        }

    passes_size = market_cap < HARD_TO_ARBITRAGE_MARKET_CAP_MAX
    passes_liquidity = avg_volume < HARD_TO_ARBITRAGE_AVG_VOLUME_MAX
    passes_coverage_check = (
        None if analyst_coverage is None
        else analyst_coverage < HARD_TO_ARBITRAGE_ANALYST_COVERAGE_MAX
    )

    eligible = passes_size and passes_liquidity
    if eligible:
        reason = "clears size + liquidity thresholds"
    elif not passes_size and not passes_liquidity:
        reason = "too large AND too liquid"
    elif not passes_size:
        reason = "too large"
    else:
        reason = "too liquid"

    return {
        "eligible": eligible, "reason": reason,
        "market_cap": market_cap, "avg_volume": avg_volume,
        "analyst_coverage": analyst_coverage, "coverage_known": analyst_coverage is not None,
        "passes_coverage_check": passes_coverage_check,
    }


def scan_universe_eligibility(fundamentals_by_ticker: dict) -> dict:
    """Runs is_hard_to_arbitrage across every ticker with fetched
    fundamentals. Returns a summary dict: counts (eligible, too_large,
    too_liquid, too_large_and_liquid, missing_data), the eligible
    tickers' own detail dicts, and a coverage-missingness rate among the
    tickers that DID clear size+liquidity (the real-world check on
    whether analyst_coverage is usable as a hard filter here, per
    fundamentals.py's own caveat)."""
    counts = {"eligible": 0, "too_large": 0, "too_liquid": 0,
              "too_large_and_liquid": 0, "missing_data": 0}
    eligible_detail = {}
    coverage_known_among_eligible = 0

    for ticker, fundamentals in fundamentals_by_ticker.items():
        result = is_hard_to_arbitrage(fundamentals)
        if result["eligible"]:
            counts["eligible"] += 1
            eligible_detail[ticker] = result
            if result["coverage_known"]:
                coverage_known_among_eligible += 1
        elif result["reason"] == "missing market_cap or avg_volume data":
            counts["missing_data"] += 1
        elif result["reason"] == "too large":
            counts["too_large"] += 1
        elif result["reason"] == "too liquid":
            counts["too_liquid"] += 1
        else:
            counts["too_large_and_liquid"] += 1

    return {
        "counts": counts,
        "total_scanned": len(fundamentals_by_ticker),
        "eligible_detail": eligible_detail,
        "coverage_known_among_eligible": coverage_known_among_eligible,
    }


def _run_and_print_eligibility_scan(tickers: list, label: str, force_refresh: bool,
                                     cache_path: Path = PEAD_FUNDAMENTALS_CACHE_FILE) -> dict:
    """Shared body of --scan-eligibility and --scan-small-cap-eligibility:
    fetch/cache fundamentals for `tickers`, run scan_universe_eligibility,
    print the same report shape either way. Returns the scan result dict
    (callers can inspect counts/eligible_detail further if needed)."""
    as_of_date = datetime.date.today().isoformat()
    fundamentals_by_ticker = get_pead_fundamentals_cached(
        tickers, as_of_date, cache_path=cache_path, force_refresh=force_refresh,
    )
    print(f"\nFetched fundamentals for {len(fundamentals_by_ticker)} of {len(tickers)} tickers.")

    result = scan_universe_eligibility(fundamentals_by_ticker)
    counts = result["counts"]
    total = result["total_scanned"]

    print(f"\n--- Hard-to-arbitrage eligibility ({label}, {total} tickers) ---")
    print(f"  Thresholds: market cap < ${HARD_TO_ARBITRAGE_MARKET_CAP_MAX:,}, "
          f"avg volume < {HARD_TO_ARBITRAGE_AVG_VOLUME_MAX:,} shares/day "
          f"(analyst coverage < {HARD_TO_ARBITRAGE_ANALYST_COVERAGE_MAX} tracked, not required)")
    print(f"  Eligible:              {counts['eligible']}")
    print(f"  Too large only:        {counts['too_large']}")
    print(f"  Too liquid only:       {counts['too_liquid']}")
    print(f"  Too large AND liquid:  {counts['too_large_and_liquid']}")
    print(f"  Missing data:          {counts['missing_data']}")

    if counts["eligible"] > 0:
        known = result["coverage_known_among_eligible"]
        print(f"\n  Analyst-coverage data known for {known}/{counts['eligible']} eligible tickers "
              f"({known / counts['eligible'] * 100:.0f}%) -- the rest are 'unknown coverage,' "
              f"not excluded.")
        print("\n  Eligible tickers:")
        for ticker, detail in sorted(result["eligible_detail"].items(),
                                      key=lambda kv: kv[1]["market_cap"]):
            cov = detail["analyst_coverage"]
            cov_str = f"{cov} analysts" if cov is not None else "coverage unknown"
            print(f"    {ticker:8s} market_cap=${detail['market_cap']:,.0f}  "
                  f"avg_volume={detail['avg_volume']:,.0f}  {cov_str}")
    else:
        print("\n  ZERO tickers clear both thresholds.")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                      formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scan-eligibility", action="store_true",
                         help="Run the hard-to-arbitrage eligibility scan against the SHARED "
                              "(Profiles 1-3) universe -- expected to find zero, see module docstring")
    parser.add_argument("--build-small-cap-universe", action="store_true",
                         help="Fetch + validate IWM's (Russell 2000) holdings and save a dated "
                              "snapshot. Slow (expect many minutes) -- run this once, not every cycle")
    parser.add_argument("--scan-small-cap-eligibility", action="store_true",
                         help="Run the hard-to-arbitrage eligibility scan against the PEAD-only "
                              "small-cap universe (requires --build-small-cap-universe first)")
    parser.add_argument("--force-refresh", action="store_true",
                         help="Ignore the fundamentals cache and refetch every ticker")
    args = parser.parse_args()

    if args.build_small_cap_universe:
        build_pead_small_cap_universe_snapshot()
        return

    if args.scan_small_cap_eligibility:
        pead_universe = load_latest_pead_universe()
        tickers = pead_universe["tickers"]
        print(f"PEAD small-cap universe: {len(tickers)} tickers "
              f"(snapshot dated {pead_universe['date']}, "
              f"{pead_universe.get('invalid_count', '?')} tickers dropped as unresolvable).")
        _run_and_print_eligibility_scan(
            tickers, "PEAD small-cap universe", args.force_refresh,
            cache_path=CACHE_DIR / "pead_small_cap_fundamentals_cache.pkl",
        )
        return

    if args.scan_eligibility:
        universe = load_latest_universe()
        tickers = sorted(set(universe["europe"]) | set(universe["global"]))
        print(f"Universe: {len(tickers)} tickers "
              f"({len(universe['europe'])} Europe + {len(universe['global'])} Global).")
        result = _run_and_print_eligibility_scan(tickers, "shared universe", args.force_refresh)
        if result["counts"]["eligible"] == 0:
            print("\n  Per this sleeve's own documented discipline (see "
                  "claude/profile-4-event-driven-research.md, 'Profile 4's own verdict'): "
                  "this is a real, acceptable finding on the SHARED universe, now resolved by "
                  "building a separate PEAD-only small-cap universe instead -- see "
                  "--build-small-cap-universe / --scan-small-cap-eligibility.")
        return

    parser.print_help()


if __name__ == "__main__":
    main()
