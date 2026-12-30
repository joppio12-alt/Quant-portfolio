"""
explore_gdelt_spikes.py -- second exploration script for the Profile 4
macro/geopolitical sleeve, still NOT part of the production module.

Last session's _explore_gdelt.py confirmed GDELT 2.0 correctly catches a
real event (the Dec 28 2026 US strike on Cuba) but that a single event
row's Goldstein score can't separate it from noise scored identically
(opinion pieces, unrelated named-entity co-occurrences). The proposed fix:
stop trusting any one row and instead look for a volume SPIKE in
conflict-coded events for a country, relative to that country's own
recent baseline.

This script uses GDELT's DAILY rollup files (one file per calendar day,
http://data.gdeltproject.org/events/YYYYMMDD.export.CSV.zip) rather than
the 15-minute files -- ~20 downloads for a 3-week window instead of ~2000,
since we're building a day-level baseline here, not an intraday one.

IMPORTANT, found via a real fetch of 2026-12-28's file: these daily files
are the OLDER 58-column GDELT 1.0-era schema, not the 61-column 2.0 schema
_explore_gdelt.py used for the 15-min files. The difference is exactly the
three per-actor/action ADM2Code (county-level) geography fields, which 1.0
never had -- confirmed field-by-field against a real downloaded row
(Ghana/Japan diplomacy article, EventRootCode '02' APPEAL, ActionGeo
'Ghana'/'GH', GoldsteinScale 3.0, all internally consistent once the
3-field shift is applied). The first fetch of this script used the wrong
(61-column) schema and silently returned zero matches on every single day,
including the 2026-12-28 Cuba strike day we already know has real
matching events -- a parsing bug, not a real null result.

STATE PERSISTENCE (this version): the original version re-pulled the full
trailing window (~20 downloads) on every single run, which is fine for a
one-off historical validation but not for a live daily scan. This version
adds a persisted rolling-baseline state file (data/profile_4_cache/
macro_state.json), mirroring spinoff_feed.py's load/save-state convention
(explicit persistence -- caller decides when to save, never automatic):
  - backfill_macro_state(): one-time (or re-runnable) full-window pull,
    same spirit as spinoff_feed's run_historical_backfill_scan -- a named
    function so a backfill doesn't happen by silent accident.
  - update_macro_state_for_day(): the live-scan path -- ONE new day's
    download, merged into existing state. This is the actual point of
    persistence: a daily run costs one download, not ~20.
State only stores the per-country-per-day AGGREGATES needed for the
baseline (event_count, total_mentions, distinct_sources, entangled flag)
-- not the sample URLs, which would make the file grow very large across
~200 countries x many days for no benefit. Sample URLs for a flagged day
are pulled from that day's rows while they're still in memory (during the
same run that fetched them), never reconstructed from persisted state.

ALSO FIXED in this version, found while generalizing from one hand-picked
country to scanning every country GDELT reports in a day's file: the
original single-country mode compared one FIPS country argument (e.g.
"CU") against BOTH the FIPS ActionGeo_CountryCode field AND the ISO3
Actor1CountryCode/Actor2CountryCode fields -- the same FIPS/ISO3 scheme
mismatch already found and fixed for the home-market gate (see
HOME_MARKET_* below), just not noticed on the country-matching side
because testing a single country masked it. This version groups each
day's events by ActionGeo_CountryCode (FIPS) ALONE -- "where did this
happen" -- which is unambiguous across every country. Actor1/Actor2
country codes (ISO3) are used only for the separate home-market-
entanglement question (is the US/Europe a PARTY to this event), never for
deciding which country bucket a day's count belongs to.

Usage (from src/):
    # one-time (or re-runnable) full-window backfill, populates state:
    python -m profiles.profile_4._explore_gdelt_spikes --mode backfill --days 21 --end 2026-12-29

    # live-scan path: fetch ONE new day, update state, report any spikes:
    python -m profiles.profile_4._explore_gdelt_spikes --mode update --day 2026-12-30

    # original ad-hoc single-country full-rescan (no state), for manual
    # investigation of one specific country across history:
    python -m profiles.profile_4._explore_gdelt_spikes --mode legacy-single --country CU --days 21 --end 2026-12-29
"""

import argparse
import csv
import io
import json
import statistics
import urllib.request
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

GDELT_DAILY_BASE = "http://data.gdeltproject.org/events"
CACHE_DIR = Path("../data/profile_4_cache/")
MACRO_STATE_FILE = CACHE_DIR / "macro_state.json"

# Trailing window of days retained in the state file. Comfortably more
# than min_history needs, so pruning never starves the baseline. Bounds
# file growth -- the baseline never looks back further than this anyway.
MACRO_STATE_WINDOW_DAYS = 60

# Minimum trailing days required before a day is even eligible to be
# flagged -- same causal-baseline discipline as the original script.
MIN_HISTORY_DAYS = 5

# 58-field GDELT 1.0-era schema used by the daily rollup files -- verified
# field-by-field against a real downloaded row (see module docstring).
# This is the 61-column 2.0 schema with Actor1Geo_ADM2Code,
# Actor2Geo_ADM2Code, and ActionGeo_ADM2Code removed.
COLUMNS = [
    "GlobalEventID", "Day", "MonthYear", "Year", "FractionDate",
    "Actor1Code", "Actor1Name", "Actor1CountryCode", "Actor1KnownGroupCode",
    "Actor1EthnicCode", "Actor1Religion1Code", "Actor1Religion2Code",
    "Actor1Type1Code", "Actor1Type2Code", "Actor1Type3Code",
    "Actor2Code", "Actor2Name", "Actor2CountryCode", "Actor2KnownGroupCode",
    "Actor2EthnicCode", "Actor2Religion1Code", "Actor2Religion2Code",
    "Actor2Type1Code", "Actor2Type2Code", "Actor2Type3Code",
    "IsRootEvent", "EventCode", "EventBaseCode", "EventRootCode", "QuadClass",
    "GoldsteinScale", "NumMentions", "NumSources", "NumArticles", "AvgTone",
    "Actor1Geo_Type", "Actor1Geo_Fullname", "Actor1Geo_CountryCode",
    "Actor1Geo_ADM1Code", "Actor1Geo_Lat",
    "Actor1Geo_Long", "Actor1Geo_FeatureID",
    "Actor2Geo_Type", "Actor2Geo_Fullname", "Actor2Geo_CountryCode",
    "Actor2Geo_ADM1Code", "Actor2Geo_Lat",
    "Actor2Geo_Long", "Actor2Geo_FeatureID",
    "ActionGeo_Type", "ActionGeo_Fullname", "ActionGeo_CountryCode",
    "ActionGeo_ADM1Code", "ActionGeo_Lat",
    "ActionGeo_Long", "ActionGeo_FeatureID",
    "DATEADDED", "SOURCEURL",
]
assert len(COLUMNS) == 58, f"expected 58 columns for the daily-file schema, got {len(COLUMNS)}"
IDX = {name: i for i, name in enumerate(COLUMNS)}
NUM_COLUMNS = len(COLUMNS)

# The conflict/violence CAMEO root codes this sleeve cares about for now.
# 14 (PROTEST) deliberately excluded -- too frequent/routine to be a useful
# "shock" signal on its own; revisit if protest-driven events turn out to
# matter for a specific country. Central-bank/macro-surprise events are a
# separate, non-GDELT data problem, not handled by this script.
CONFLICT_ROOT_CODES = {"18", "19", "20"}  # ASSAULT, FIGHT, UNCONVENTIONAL MASS VIOLENCE

# The "hybrid" relevance gate: a flagged spike only escalates to the (not
# yet built) LLM materiality/exposure classifier if a home market is itself
# directly entangled in the event -- an actor or the location -- rather
# than escalating every statistically-unusual country regardless of
# whether this project's own universe has any real exposure to it.
#
# Derived mechanically from core/universe.py's own ticker list, not
# invented or hand-picked: the Global track is S&P 500 + Nasdaq-100 (US),
# and the Europe track's exchange suffixes resolve to Netherlands, France,
# Germany, Spain, Italy, Belgium, Finland, and Ireland (CRH, FLUT).
#
# IMPORTANT, found via a real row from 2026-12-28's file: GDELT uses TWO
# DIFFERENT country-code schemes in the same row. ActionGeo_CountryCode
# (and the other *Geo_CountryCode fields) use FIPS 10-4 2-letter codes --
# confirmed directly against the FIPS standard, not assumed, since three
# of these differ from their ISO codes: Germany is GM (not DE), Spain is
# SP (not ES), Ireland is EI (not IE). But Actor1CountryCode/
# Actor2CountryCode use ordinary 3-letter ISO 3166-1 alpha-3 codes instead
# (confirmed against a real Cuba-strike row: Actor1Name='THE US' carried
# Actor1CountryCode='USA', while that same row's ActionGeo_CountryCode was
# 'CU'). A gate checking both fields against one code scheme would
# silently never match on the actor side -- which is exactly what the
# first version of this gate did: it reported "no home market entangled"
# on every single flagged Cuba day despite the US obviously being a party
# to all of them, because 'US' (FIPS) never equals 'USA' (ISO3).
HOME_MARKET_GEO_CODES = {  # FIPS 10-4, for *Geo_CountryCode fields
    "US",  # United States
    "NL",  # Netherlands
    "FR",  # France
    "GM",  # Germany (FIPS, not ISO "DE")
    "SP",  # Spain (FIPS, not ISO "ES")
    "IT",  # Italy
    "BE",  # Belgium
    "FI",  # Finland
    "EI",  # Ireland (FIPS, not ISO "IE")
}
HOME_MARKET_ACTOR_CODES = {  # ISO 3166-1 alpha-3, for Actor*CountryCode fields
    "USA", "NLD", "FRA", "DEU", "ESP", "ITA", "BEL", "FIN", "IRL",
}

# Known, deliberate limitation of this first version: this gate only
# catches events a home market is DIRECTLY entangled in (as an actor or
# the location). It will NOT escalate a real, market-moving third-country
# shock where no home market is tagged as an actor at all -- e.g. a
# Taiwan-China event affecting semiconductor supply chains, if US/Europe
# aren't themselves coded as parties to it. Flagged as a future extension
# (a small, separately-justified commodity/strategic-chokepoint list)
# rather than solved here -- narrow-first-then-broaden, same pattern as
# the spin-off feed's LLM-fallback gate.


def _daterange(end: datetime, days: int):
    return [end - timedelta(days=i) for i in range(days - 1, -1, -1)]


def _fetch_daily_file(day: datetime):
    fname = day.strftime("%Y%m%d") + ".export.CSV.zip"
    url = f"{GDELT_DAILY_BASE}/{fname}"
    try:
        with urllib.request.urlopen(url, timeout=60) as resp:
            raw = resp.read()
    except Exception as exc:
        print(f"  [skip] {fname}: {exc}")
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            inner = zf.namelist()[0]
            with zf.open(inner) as f:
                text = f.read().decode("utf-8", errors="replace")
    except zipfile.BadZipFile:
        print(f"  [skip] {fname}: not a valid zip")
        return None

    rows = []
    for row in csv.reader(io.StringIO(text), delimiter="\t"):
        if len(row) < NUM_COLUMNS:
            row = row + [""] * (NUM_COLUMNS - len(row))
        elif len(row) > NUM_COLUMNS:
            row = row[:NUM_COLUMNS]
        rows.append(row)
    return rows


def _is_home_market_entangled(row) -> bool:
    """True if a home market is itself an actor in this event or the
    location it happened in -- the mechanical relevance gate that decides
    whether a flagged spike is even a candidate for LLM escalation. Note
    the two different code schemes (see the HOME_MARKET_* comments above)."""
    return (
        row[IDX["ActionGeo_CountryCode"]].upper() in HOME_MARKET_GEO_CODES
        or row[IDX["Actor1CountryCode"]].upper() in HOME_MARKET_ACTOR_CODES
        or row[IDX["Actor2CountryCode"]].upper() in HOME_MARKET_ACTOR_CODES
    )


def _day_stats(rows, country: str):
    """Legacy single-country stats (used only by --mode legacy-single).
    Returns (event_count, total_mentions, distinct_source_articles,
    sample_urls, home_market_entangled) for conflict-coded rows matching
    the target country via ActionGeo_CountryCode, Actor1CountryCode, OR
    Actor2CountryCode -- kept as-is for backward compatibility with the
    original ad-hoc single-country investigation mode. NOTE this mixes
    FIPS and ISO3 schemes depending which field matches, same as the
    original script; --mode backfill/update below use the corrected,
    location-only (FIPS) grouping instead -- see module docstring."""
    country = country.upper()
    matching = [
        r for r in rows
        if r[IDX["EventRootCode"]] in CONFLICT_ROOT_CODES
        and (
            r[IDX["ActionGeo_CountryCode"]].upper() == country
            or r[IDX["Actor1CountryCode"]].upper() == country
            or r[IDX["Actor2CountryCode"]].upper() == country
        )
    ]
    event_count = len(matching)
    total_mentions = sum(int(r[IDX["NumMentions"]] or 0) for r in matching)
    distinct_urls = sorted({r[IDX["SOURCEURL"]] for r in matching if r[IDX["SOURCEURL"]]})
    home_market_entangled = any(_is_home_market_entangled(r) for r in matching)
    return event_count, total_mentions, len(distinct_urls), distinct_urls[:6], home_market_entangled


def _day_stats_all_countries(rows):
    """Single pass over one day's raw rows -> {country_fips: {event_count,
    total_mentions, distinct_sources, home_market_entangled}}, grouped by
    ActionGeo_CountryCode (FIPS) ALONE -- the event's LOCATION. See the
    module docstring for why this is a deliberate correction over the
    original single-country mode's mixed-scheme matching. Actor1/Actor2
    country codes (ISO3) are used only inside _is_home_market_entangled,
    never for deciding which country bucket a row belongs to."""
    buckets = defaultdict(list)
    for r in rows:
        if r[IDX["EventRootCode"]] not in CONFLICT_ROOT_CODES:
            continue
        country = r[IDX["ActionGeo_CountryCode"]].upper()
        if not country:
            continue
        buckets[country].append(r)

    out = {}
    for country, matching in buckets.items():
        event_count = len(matching)
        total_mentions = sum(int(r[IDX["NumMentions"]] or 0) for r in matching)
        distinct_sources = len({r[IDX["SOURCEURL"]] for r in matching if r[IDX["SOURCEURL"]]})
        entangled = any(_is_home_market_entangled(r) for r in matching)
        out[country] = {
            "event_count": event_count,
            "total_mentions": total_mentions,
            "distinct_sources": distinct_sources,
            "home_market_entangled": entangled,
        }
    return out


def _sample_urls_for_country(rows, country: str, limit: int = 6):
    """Pulls a handful of distinct SOURCEURLs for one country's
    conflict-coded rows -- only ever called on rows still in memory from
    the SAME run's fetch, never reconstructed from persisted state (state
    deliberately doesn't store URLs -- see module docstring)."""
    country = country.upper()
    matching = [
        r for r in rows
        if r[IDX["EventRootCode"]] in CONFLICT_ROOT_CODES
        and r[IDX["ActionGeo_CountryCode"]].upper() == country
    ]
    return sorted({r[IDX["SOURCEURL"]] for r in matching if r[IDX["SOURCEURL"]]})[:limit]


# ---------------------------------------------------------------------
# State persistence
# ---------------------------------------------------------------------

def _load_json_cache(path: Path):
    if not path.exists():
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def _save_json_cache(data, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


def load_macro_state() -> dict:
    """{"daily_country_stats": {date_str: {country_fips: {event_count,
    total_mentions, distinct_sources, home_market_entangled}}}}. Same
    explicit-persistence convention as spinoff_feed.load_spinoff_state /
    edgar_feed.load_edgar_state -- caller decides when to save via
    save_macro_state(), nothing here saves automatically."""
    return _load_json_cache(MACRO_STATE_FILE) or {"daily_country_stats": {}}


def save_macro_state(state: dict) -> None:
    _save_json_cache(state, MACRO_STATE_FILE)


def _prune_state(state: dict, window_days: int = MACRO_STATE_WINDOW_DAYS) -> None:
    """Keeps only the most recent window_days entries in
    daily_country_stats, in place. Bounds file growth -- the baseline
    never looks back further than this anyway."""
    days = sorted(state["daily_country_stats"].keys())
    if len(days) > window_days:
        for old_day in days[:-window_days]:
            del state["daily_country_stats"][old_day]


def backfill_macro_state(end: datetime, days: int) -> dict:
    """One-time (or re-runnable) full-window pull -- populates state from
    scratch for the given trailing window. Mirrors spinoff_feed.py's
    run_historical_backfill_scan: a named, explicit function so a backfill
    doesn't happen by silent accident. Returns the updated state; caller
    persists it via save_macro_state() (not done here, same explicit-
    persistence convention as every other state file in this project)."""
    state = load_macro_state()
    for day in _daterange(end, days):
        key = day.strftime("%Y-%m-%d")
        rows = _fetch_daily_file(day)
        if rows is None:
            continue
        day_stats = _day_stats_all_countries(rows)
        state["daily_country_stats"][key] = day_stats
        print(f"  backfilled {key}: {len(day_stats)} countries with conflict-coded events")
    _prune_state(state)
    return state


def update_macro_state_for_day(day: datetime):
    """Incremental step for a live daily scan: fetch ONE new day's file,
    merge its per-country stats into the persisted state, prune anything
    older than MACRO_STATE_WINDOW_DAYS. Returns (state, rows) -- rows is
    returned too (not just stored) so the caller can pull sample URLs for
    any day-of flags without a second fetch. Caller persists state via
    save_macro_state()."""
    state = load_macro_state()
    key = day.strftime("%Y-%m-%d")
    rows = _fetch_daily_file(day)
    if rows is None:
        print(f"  [skip] could not fetch {key}'s file -- state left unchanged for this day")
        return state, None
    state["daily_country_stats"][key] = _day_stats_all_countries(rows)
    _prune_state(state)
    return state, rows


def flag_spikes(state: dict, as_of: str, zscore: float = 2.5, min_history: int = MIN_HISTORY_DAYS):
    """Returns a list of (country, z, event_count, distinct_sources,
    home_market_entangled) for every country whose as_of-day distinct-
    source-article count is a causal spike (z >= zscore against ONLY the
    days strictly before as_of that are present in state), with at least
    min_history prior days available. A country absent from a prior day's
    stats (no conflict-coded events that day at all) counts as a real 0
    for that day, not missing data. Same causal-baseline discipline as the
    original single-country script -- this is the generalization of that
    logic across however many countries a given day's file contains."""
    if as_of not in state["daily_country_stats"]:
        return []
    days = sorted(d for d in state["daily_country_stats"] if d <= as_of)
    prior_days = [d for d in days if d < as_of]

    flags = []
    for country, today in state["daily_country_stats"][as_of].items():
        prior_counts = [
            state["daily_country_stats"][d].get(country, {}).get("distinct_sources", 0)
            for d in prior_days
        ]
        if len(prior_counts) < min_history:
            continue
        mean = statistics.mean(prior_counts)
        stdev = statistics.pstdev(prior_counts) or 1e-9
        z = (today["distinct_sources"] - mean) / stdev
        if z >= zscore:
            flags.append((country, z, today["event_count"], today["distinct_sources"],
                          today["home_market_entangled"]))
    return sorted(flags, key=lambda t: -t[1])


# ---------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------

def _print_flags(flags, as_of: str, rows=None):
    if not flags:
        print(f"  {as_of}: no spikes flagged.")
        return
    for country, z, event_count, sources, entangled in flags:
        tag = ("SPIKE -- home-market entangled, WOULD ESCALATE to LLM"
               if entangled else "spike, but no home market entangled -- logged, not escalated")
        print(f"  {as_of} {country}: events={event_count:4d} sources={sources:4d} z={z:6.2f}  <<< {tag}")
        if rows is not None:
            for url in _sample_urls_for_country(rows, country):
                print(f"      {url}")


def run_backfill(args):
    end = datetime.strptime(args.end, "%Y-%m-%d")
    print(f"Backfilling {args.days} days ending {end.date()} across ALL countries "
          f"into {MACRO_STATE_FILE}...")
    state = backfill_macro_state(end, args.days)
    save_macro_state(state)
    print(f"\nSaved state: {len(state['daily_country_stats'])} days retained.")

    print("\n--- Spike detection across the backfilled window (causal, all countries) ---")
    for day_key in sorted(state["daily_country_stats"].keys()):
        flags = flag_spikes(state, as_of=day_key, zscore=args.zscore)
        if flags:
            _print_flags(flags, day_key)  # no rows in memory for interior backfill days -- URLs omitted


def run_update(args):
    day = datetime.strptime(args.day, "%Y-%m-%d") if args.day else datetime.utcnow() - timedelta(days=1)
    print(f"Updating macro state for {day.date()} (one download)...")
    state, rows = update_macro_state_for_day(day)
    save_macro_state(state)
    key = day.strftime("%Y-%m-%d")
    print(f"Saved state: {len(state['daily_country_stats'])} days retained.")

    print(f"\n--- Spike detection for {key} (causal, all countries) ---")
    flags = flag_spikes(state, as_of=key, zscore=args.zscore)
    _print_flags(flags, key, rows=rows)


def run_legacy_single(args):
    """Original ad-hoc single-country, full-rescan mode (no state) --
    kept for manual investigation of one specific country's history."""
    end = datetime.strptime(args.end, "%Y-%m-%d")
    days = _daterange(end, args.days)

    print(f"Pulling {len(days)} daily GDELT files for {days[0].date()} "
          f"to {days[-1].date()}, tracking country={args.country!r}...")

    daily = {}
    for day in days:
        rows = _fetch_daily_file(day)
        if rows is None:
            continue
        ec, mentions, sources, sample_urls, entangled = _day_stats(rows, args.country)
        daily[day.date()] = (ec, mentions, sources, sample_urls, entangled)
        print(f"  {day.date()}: {ec} conflict-coded events, "
              f"{mentions} total mentions, {sources} distinct source articles")

    if len(daily) < 3:
        print("\nNot enough days fetched to compute a baseline -- stopping.")
        return

    print("\n--- Spike detection (distinct-source-article count vs. CAUSAL trailing baseline) ---")
    print("(each day is compared only against the days strictly BEFORE it -- "
          "never days after, since a live scan wouldn't have those yet either)")
    dates = sorted(daily.keys())
    source_counts = {d: daily[d][2] for d in dates}

    for i, d in enumerate(dates):
        prior = [source_counts[dates[j]] for j in range(i)]
        if len(prior) < MIN_HISTORY_DAYS:
            print(f"  {d}: sources={source_counts[d]:4d}  "
                  f"(only {len(prior)} prior day(s) available -- "
                  f"not enough trailing history to judge yet)")
            continue
        mean = statistics.mean(prior)
        stdev = statistics.pstdev(prior) or 1e-9
        z = (source_counts[d] - mean) / stdev
        is_spike = z >= args.zscore
        entangled = daily[d][4]
        if is_spike and entangled:
            flag = " <<< SPIKE -- home-market entangled, WOULD ESCALATE to LLM"
        elif is_spike:
            flag = " <<< spike, but no home market entangled -- logged, not escalated"
        else:
            flag = ""
        print(f"  {d}: sources={source_counts[d]:4d}  "
              f"trailing_mean({len(prior)}d prior)={mean:6.1f}  z={z:5.2f}{flag}")
        if is_spike:
            for url in daily[d][3]:
                print(f"      {url}")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                      formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["backfill", "update", "legacy-single"],
                         default="legacy-single",
                         help="backfill: full-window pull into state (all countries); "
                              "update: one-day incremental pull using/updating state (all countries); "
                              "legacy-single: original ad-hoc single-country full-rescan, no state")
    parser.add_argument("--country", default="CU",
                         help="[legacy-single only] FIPS 2-letter country code to track (default CU = Cuba)")
    parser.add_argument("--days", type=int, default=21,
                         help="[backfill/legacy-single] how many trailing days to pull, ending at --end")
    parser.add_argument("--end", default="2026-12-29",
                         help="[backfill/legacy-single] last day of the window, YYYY-MM-DD")
    parser.add_argument("--day", default=None,
                         help="[update only] the single day to fetch, YYYY-MM-DD "
                              "(default: yesterday, UTC)")
    parser.add_argument("--zscore", type=float, default=2.5,
                         help="Flag a day as a spike if its distinct-source-article count "
                              "is this many standard deviations above the CAUSAL trailing "
                              "mean of days strictly before it (default 2.5)")
    args = parser.parse_args()

    if args.mode == "backfill":
        run_backfill(args)
    elif args.mode == "update":
        run_update(args)
    else:
        run_legacy_single(args)


if __name__ == "__main__":
    main()
