"""
explore_gdelt.py -- one-off diagnostic script, NOT part of the production
spinoff/edgar_feed-style modules yet.

Purpose: pull real GDELT 2.0 event files for a known, real, dated event
(the Dec 28 2026 US strike on Cuba) and show what the actual detected
events look like -- same discipline as reading real SEC 8-Ks before
writing any merger/spin-off regex. Run this from your own machine (it
needs real internet access this sandbox doesn't have), look at the
printed output, and paste it back so the macro feed's detection logic
can be designed around real data rather than assumptions.

Usage (from src/):
    python -m profiles.profile_4._explore_gdelt
    python -m profiles.profile_4._explore_gdelt --start 2026-12-28T02:00:00 --hours 6
    python -m profiles.profile_4._explore_gdelt --start 2026-12-28T02:00:00 --hours 6 --country CU
"""

import argparse
import csv
import io
import sys
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone

GDELT_BASE = "http://data.gdeltproject.org/gdeltv2"

# Full 61-field GDELT 2.0 event table column order (verified against the
# official codebook + the community-corrected header -- the codebook PDF
# itself omits Actor1Type1Code, which several practitioners have flagged).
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
    "Actor1Geo_ADM1Code", "Actor1Geo_ADM2Code", "Actor1Geo_Lat",
    "Actor1Geo_Long", "Actor1Geo_FeatureID",
    "Actor2Geo_Type", "Actor2Geo_Fullname", "Actor2Geo_CountryCode",
    "Actor2Geo_ADM1Code", "Actor2Geo_ADM2Code", "Actor2Geo_Lat",
    "Actor2Geo_Long", "Actor2Geo_FeatureID",
    "ActionGeo_Type", "ActionGeo_Fullname", "ActionGeo_CountryCode",
    "ActionGeo_ADM1Code", "ActionGeo_ADM2Code", "ActionGeo_Lat",
    "ActionGeo_Long", "ActionGeo_FeatureID",
    "DATEADDED", "SOURCEURL",
]
assert len(COLUMNS) == 61, f"expected 61 columns, got {len(COLUMNS)}"


def _slot_times(start: datetime, hours: float):
    """Every 15-minute GDELT 2.0 file timestamp covering [start, start+hours)."""
    end = start + timedelta(hours=hours)
    t = start
    while t < end:
        yield t
        t += timedelta(minutes=15)


def _fetch_one_file(ts: datetime):
    """Download + unzip one 15-minute GDELT 2.0 export file. Returns list of
    rows (each a list of 61 string fields), or None if the file doesn't exist
    (GDELT occasionally has gaps) or fails to fetch."""
    fname = ts.strftime("%Y%m%d%H%M%S") + ".export.CSV.zip"
    url = f"{GDELT_BASE}/{fname}"
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            raw = resp.read()
    except Exception as exc:
        print(f"  [skip] {fname}: {exc}")
        return None

    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            inner_name = zf.namelist()[0]
            with zf.open(inner_name) as f:
                text = f.read().decode("utf-8", errors="replace")
    except zipfile.BadZipFile:
        print(f"  [skip] {fname}: not a valid zip (file may not exist yet)")
        return None

    rows = []
    reader = csv.reader(io.StringIO(text), delimiter="\t")
    for row in reader:
        if len(row) != 61:
            # Real GDELT rows are sometimes short a trailing empty field;
            # pad/truncate defensively rather than crash on one bad row.
            if len(row) < 61:
                row = row + [""] * (61 - len(row))
            else:
                row = row[:61]
        rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--start", default="2026-12-28T02:00:00",
        help="UTC start time, ISO format, e.g. 2026-12-28T02:00:00 "
             "(default: a few hours before the Cuba strike's reported "
             "market reaction at ~07:48 UTC on 2026-12-28)",
    )
    parser.add_argument(
        "--hours", type=float, default=6.0,
        help="How many hours of 15-min files to pull starting at --start "
             "(default 6.0 = 24 files)",
    )
    parser.add_argument(
        "--country", default="CU",
        help="ActionGeo_CountryCode / Actor1CountryCode / Actor2CountryCode "
             "to filter for (FIPS 2-letter, GDELT uses FIPS not ISO -- "
             "Cuba is 'CU' in FIPS same as ISO here, but e.g. Austria is "
             "'AU' in FIPS not 'AT'). Pass '' to disable country filtering.",
    )
    parser.add_argument(
        "--min-mentions", type=int, default=0,
        help="Only print events with at least this many NumMentions "
             "(crude noise filter for exploration; 0 = show everything)",
    )
    args = parser.parse_args()

    start = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
    slots = list(_slot_times(start, args.hours))
    print(f"Pulling {len(slots)} GDELT 2.0 15-min files from {start} "
          f"to {start + timedelta(hours=args.hours)} (UTC)...")

    all_rows = []
    for i, ts in enumerate(slots):
        rows = _fetch_one_file(ts)
        if rows:
            all_rows.extend(rows)
        if (i + 1) % 8 == 0:
            print(f"  ...{i + 1}/{len(slots)} files fetched, "
                  f"{len(all_rows)} total rows so far")

    print(f"\nTotal raw events across the window: {len(all_rows)}")

    idx = {name: i for i, name in enumerate(COLUMNS)}

    def matches_country(row):
        if not args.country:
            return True
        c = args.country.upper()
        return (
            row[idx["ActionGeo_CountryCode"]].upper() == c
            or row[idx["Actor1CountryCode"]].upper() == c
            or row[idx["Actor2CountryCode"]].upper() == c
        )

    filtered = [
        row for row in all_rows
        if matches_country(row)
        and int(row[idx["NumMentions"]] or 0) >= args.min_mentions
    ]
    print(f"Events matching country={args.country!r} and "
          f"NumMentions>={args.min_mentions}: {len(filtered)}")

    # Sort by GoldsteinScale ascending (most conflictual/escalatory first)
    def goldstein(row):
        try:
            return float(row[idx["GoldsteinScale"]])
        except ValueError:
            return 0.0

    filtered.sort(key=goldstein)

    print("\n--- Most escalatory (lowest Goldstein scale) events ---")
    for row in filtered[:15]:
        print(
            f"  Day={row[idx['Day']]} "
            f"EventCode={row[idx['EventCode']]} "
            f"EventRootCode={row[idx['EventRootCode']]} "
            f"QuadClass={row[idx['QuadClass']]} "
            f"Goldstein={row[idx['GoldsteinScale']]} "
            f"AvgTone={row[idx['AvgTone']]} "
            f"NumMentions={row[idx['NumMentions']]} "
            f"Actor1={row[idx['Actor1Name']]!r} "
            f"Actor2={row[idx['Actor2Name']]!r} "
            f"ActionGeo={row[idx['ActionGeo_Fullname']]!r}"
        )
        print(f"    SOURCEURL={row[idx['SOURCEURL']]}")

    print("\n--- Most-mentioned events (highest NumMentions) ---")
    by_mentions = sorted(
        filtered, key=lambda r: int(r[idx["NumMentions"]] or 0), reverse=True
    )
    for row in by_mentions[:15]:
        print(
            f"  Day={row[idx['Day']]} "
            f"EventCode={row[idx['EventCode']]} "
            f"Goldstein={row[idx['GoldsteinScale']]} "
            f"NumMentions={row[idx['NumMentions']]} "
            f"Actor1={row[idx['Actor1Name']]!r} "
            f"Actor2={row[idx['Actor2Name']]!r}"
        )
        print(f"    SOURCEURL={row[idx['SOURCEURL']]}")


if __name__ == "__main__":
    main()
