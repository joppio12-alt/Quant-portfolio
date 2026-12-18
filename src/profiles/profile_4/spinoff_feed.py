"""
profiles/profile_4/spinoff_feed.py

Free, keyless SEC EDGAR data feed for detecting newly-announced corporate
spin-offs affecting tickers in this project's universe -- the spin-off
sleeve's core data dependency (persona doc: "Corporate-action/spin-off
feed -- no current source"). Scoped to US-listed tickers only, same
reasoning and convention as profiles/profile_4/edgar_feed.py (the
merger-arb module this reuses shared infrastructure from): European-only
listings have no SEC filings and are out of scope for this sleeve.

Reuses edgar_feed.py's CIK mapping, per-ticker recent-filings fetch,
filing-text fetch/cache, rate-limiting, and full-date parsing helpers --
this module adds only spin-off-specific detection and term extraction on
top of that shared plumbing, rather than duplicating it.

Checked first, per this project's standing discipline (solve the easy/
free data problem before reaching for anything paid or LLM-based):
Alpaca's Corporate Actions API lists a spin_off event type but its docs
give no free-tier guarantee (a 403 response implies paid data
subscriptions gate some of it); BusinessQuant claims a free spin-off
filter but its own documented fields don't cover record/distribution
date or a ratio field for spin-offs specifically, and its own sample
data looks wrong (mismatched tickers, filter apparently not applied).
Neither is usable without validating every row against the primary
filing anyway, which defeats the point. SEC EDGAR full-text search
(free, structured, already built out for the merger module) is used
instead.

Detection: a NEW 8-K carrying Item 8.01 ("Other Events") whose text
contains "spin-off" / "spinoff" / "spin off". Item 8.01 is the item code
every real spin-off announcement/completion checked against this module
was filed under (Marriott/Marriott Vacations 2011, ADP/CDK Global 2014,
Honeywell/Honeywell Aerospace 2026) -- same two-part-filter discipline as
the merger module's Item 1.01 + "Agreement and Plan of Merger" phrase,
narrowing Item 8.01's many other uses down to spin-off disclosures
specifically.

Extraction, same "don't force it" discipline as extract_deal_terms():
a spin-off's distribution ratio is phrased in these filings as "<N1>
share(s) of <SpinCo> common stock for every <N2> share(s) of <Parent>
common stock" -- N1/N2 given as number WORDS ("one"/"two"/"three"...)
far more often than digits in the real filings checked, unlike merger
consideration terms, which use decimal ratios. Only this one phrasing
family is implemented so far (confirmed against two real, independent
filings); a filing using different wording simply won't match and comes
back unparsed, never guessed -- extend the pattern list once a real
historical validation run surfaces a genuine miss worth coding for,
same iterative discipline the merger module's regex went through (the
CVS/Oak Street Health reverse-triangular-merger bug, found via real
validation, not upfront guessing).

Record date and distribution date are extracted by looking for an
explicit calendar date within a short window of the phrases "record
date" / "distribution date", rather than a single rigid sentence
template -- the two real filings checked state these in genuinely
different sentence shapes (ADP: "...shareholders of record after the
market close on September 24, 2014..."; Honeywell: "...close of business
on June 15, 2026, the record date for the distribution..."). confident
is True only when exactly one distinct date is found near the phrase;
zero or disagreeing nearby dates are recorded unconfident, independently
per field (one field being ambiguous doesn't block the other).

Known limitation, acknowledged rather than silently assumed: this module
scans the PARENT ticker's own filings only (the ticker already in this
project's 587-ticker universe) -- it does not chase the spin-off
entity's own separate Form 10 registration, filed under the NEW entity's
own CIK, which doesn't exist in SEC's systems until shortly before the
spin-off completes and isn't in this project's universe until it starts
trading. This is sufficient to DETECT a spin-off and extract its terms
(every real example checked states the ratio/dates in the PARENT's own
8-K), but actually trading the spun-off entity once it lists is a
separate problem for the strategy/sizing phase: the new ticker needs to
be added to the tracked universe once known, which this module does not
do.

No LLM-assisted fallback yet, unlike the merger module -- built only if
a historical validation run shows regex-only coverage on real spin-off
filings is as thin as the merger module's was (~11% confident straight
from the announcement filing, before its own LLM fallback was added).
Per the project's own standing instruction (exhaust free extraction
before reaching for an LLM), that validation step comes first.
"""

import re

import requests

from profiles.profile_4.edgar_feed import (
    CACHE_DIR,
    _MONTH_NAMES,
    _has_item,
    _is_us_listed,
    _load_json_cache,
    _parse_full_date,
    _save_json_cache,
    _snippet_around_phrase,
    fetch_filing_text,
    get_recent_filings,
    load_cik_mapping,
)

SPINOFF_STATE_FILE = CACHE_DIR / "spinoff_state.json"

SPINOFF_TRIGGER_PATTERN = re.compile(r"spin[\-\s]?off", re.IGNORECASE)

# Number WORDS as actually used in the two real filings checked (ADP:
# "one"/"three"; Honeywell: "one"/"two"), extended to a reasonable range
# beyond what's been observed so a slightly larger ratio ("one share for
# every seven shares") doesn't fall back to unconfident just because it
# wasn't in the two filings this was built against. Digits are supported
# too (e.g. "0.25 shares"), since not every real filing necessarily
# spells the number out.
WORD_TO_NUMBER = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "twenty-five": 25, "thirty": 30, "fifty": 50, "hundred": 100,
}
_NUMBER_WORD_ALTERNATION = "|".join(sorted((re.escape(w) for w in WORD_TO_NUMBER), key=len, reverse=True))
_NUMBER_TOKEN = rf"(?:\b(?:{_NUMBER_WORD_ALTERNATION})\b|\d+(?:\.\d+)?)"


def _number_token_to_float(raw: str):
    raw_lower = raw.strip().lower()
    if raw_lower in WORD_TO_NUMBER:
        return float(WORD_TO_NUMBER[raw_lower])
    try:
        return float(raw_lower)
    except ValueError:
        return None


# The one confirmed real-world phrasing family: "<N1> share(s) of <SpinCo
# name> common stock for every <N2> share(s) of <Parent name> common
# stock". Entity-name groups are kept loose (letters, &, comma, period,
# hyphen, apostrophe, space) since they're informational only -- the
# numeric ratio never depends on how cleanly a name parses.
RATIO_PATTERNS = [
    re.compile(
        rf"({_NUMBER_TOKEN})\s+shares?\s+of\s+([A-Za-z&,.\-' ]{{1,80}}?)\s+common\s+stock\s+for\s+every\s+"
        rf"({_NUMBER_TOKEN})\s+shares?\s+of\s+([A-Za-z&,.\-' ]{{1,80}}?)\s+common\s+stock",
        re.IGNORECASE,
    ),
]

_STANDALONE_FULL_DATE_PATTERN = re.compile(rf"((?:{_MONTH_NAMES})\s+\d{{1,2}},?\s+\d{{4}})", re.IGNORECASE)

RECORD_DATE_PHRASE_PATTERN = re.compile(r"record date", re.IGNORECASE)
DISTRIBUTION_DATE_PHRASE_PATTERN = re.compile(r"distribution date", re.IGNORECASE)

# Characters on each side of a "record date"/"distribution date" mention
# to search for a nearby calendar date -- wide enough to cover both real
# sentence shapes checked (date immediately before the phrase in
# Honeywell's filing; date several words away, in a different clause, in
# ADP's), narrow enough that an unrelated date elsewhere in a long filing
# doesn't get swept in.
DATE_PROXIMITY_WINDOW = 150


def _dates_near_phrase(text: str, phrase_pattern, window: int = DATE_PROXIMITY_WINDOW) -> set:
    """Collects every DISTINCT calendar date found within `window`
    characters of any occurrence of phrase_pattern in text. Multiple
    occurrences of the phrase that all point at the same date collapse to
    one entry (a set); genuinely different nearby dates signal real
    ambiguity to the caller -- same "zero or disagreeing matches both
    mean unconfident" discipline as _distinct_matches() in edgar_feed.py."""
    found = set()
    for phrase_match in phrase_pattern.finditer(text):
        start = max(0, phrase_match.start() - window)
        end = min(len(text), phrase_match.end() + window)
        local = text[start:end]
        for date_match in _STANDALONE_FULL_DATE_PATTERN.finditer(local):
            parsed = _parse_full_date(date_match.group(1))
            if parsed is not None:
                found.add(parsed)
    return found


def extract_ratio(filing_text: str) -> dict:
    """Conservative distribution-ratio extraction. Returns:
        {
            "shares_received_per_held": float or None,
            "spinco_name_raw": str, "parent_name_raw": str,
            "confident": bool, "note": str,
        }
    shares_received_per_held is spinco shares received PER ONE parent
    share held (e.g. ADP/CDK Global's "one share...for every three
    shares" -> 1/3 ~= 0.3333). confident=True only when exactly one
    distinct ratio VALUE is found across every match -- two matches that
    happen to state the same numeric ratio in slightly different wording
    still collapse to one confident value (what sizing needs is the
    ratio, not which exact sentence named the entities); two matches
    with genuinely different ratios, or zero matches, both produce
    confident=False, never a guess at which one (if either) is right."""
    ratios = []
    names = []
    for pattern in RATIO_PATTERNS:
        for m in pattern.finditer(filing_text):
            numerator = _number_token_to_float(m.group(1))
            denominator = _number_token_to_float(m.group(3))
            if numerator is None or denominator is None or denominator == 0:
                continue
            ratios.append(round(numerator / denominator, 6))
            names.append((m.group(2).strip(), m.group(4).strip()))

    distinct_ratios = sorted(set(ratios))
    if len(distinct_ratios) == 1:
        spinco_name, parent_name = names[0]
        return {
            "shares_received_per_held": distinct_ratios[0],
            "spinco_name_raw": spinco_name, "parent_name_raw": parent_name,
            "confident": True, "note": "",
        }
    if len(distinct_ratios) > 1:
        return {
            "shares_received_per_held": None, "spinco_name_raw": "", "parent_name_raw": "",
            "confident": False, "note": f"ambiguous: distinct ratios found={distinct_ratios}",
        }
    return {
        "shares_received_per_held": None, "spinco_name_raw": "", "parent_name_raw": "",
        "confident": False, "note": "no recognized distribution-ratio pattern matched",
    }


def extract_spinoff_dates(filing_text: str) -> dict:
    """Returns confident record_date/distribution_date (ISO date strings
    or None) plus a note, via proximity search rather than one rigid
    sentence template -- see module docstring for why. Each field is
    independently confident or not; ambiguity in one never blocks the
    other from being recorded."""
    record_dates = _dates_near_phrase(filing_text, RECORD_DATE_PHRASE_PATTERN)
    distribution_dates = _dates_near_phrase(filing_text, DISTRIBUTION_DATE_PHRASE_PATTERN)

    notes = []
    record_date = None
    if len(record_dates) == 1:
        record_date = record_dates.pop().isoformat()
    elif len(record_dates) > 1:
        notes.append(f"ambiguous record-date candidates: {sorted(d.isoformat() for d in record_dates)}")

    distribution_date = None
    if len(distribution_dates) == 1:
        distribution_date = distribution_dates.pop().isoformat()
    elif len(distribution_dates) > 1:
        notes.append(f"ambiguous distribution-date candidates: "
                      f"{sorted(d.isoformat() for d in distribution_dates)}")

    return {
        "record_date": record_date, "confident_record_date": record_date is not None,
        "distribution_date": distribution_date, "confident_distribution_date": distribution_date is not None,
        "date_note": "; ".join(notes),
    }


def extract_spinoff_terms(filing_text: str) -> dict:
    """Combines extract_ratio + extract_spinoff_dates into one terms
    dict, same "every field always present, never silently assumed
    confident" convention as extract_deal_terms()."""
    return {**extract_ratio(filing_text), **extract_spinoff_dates(filing_text)}


def load_spinoff_state() -> dict:
    """Returns {ticker: last_seen_accession_number}. Kept entirely
    separate from edgar_feed.py's merger-arb state (own cache file) --
    these are two independent event streams for two independent sleeves,
    and conflating their state would mean a ticker already scanned for
    one sleeve's purpose gets silently skipped for the other's."""
    return _load_json_cache(SPINOFF_STATE_FILE) or {}


def save_spinoff_state(state: dict) -> None:
    _save_json_cache(state, SPINOFF_STATE_FILE)


def scan_ticker_for_new_spinoff_filings(ticker: str, cik: int, state: dict) -> tuple:
    """Same incremental-scan shape as edgar_feed.scan_ticker_for_new_
    merger_filings: checks only NEW 8-Ks since state[ticker], filters to
    Item 8.01 + the spin-off keyword, extracts terms, never guesses.
    Returns (new_spinoffs: list of dicts, updated_state: dict).
    updated_state is NOT saved to disk here -- caller persists via
    save_spinoff_state(), same explicit-persistence convention as every
    other state file in this project."""
    state = dict(state)
    last_seen = state.get(ticker)

    filings = get_recent_filings(cik)
    new_filings = []
    for filing in filings:
        if filing["accessionNumber"] == last_seen:
            break
        new_filings.append(filing)
    if new_filings:
        state[ticker] = filings[0]["accessionNumber"]

    new_spinoffs = []
    for filing in new_filings:
        if filing["form"] != "8-K" or not _has_item(filing, "8.01"):
            continue
        try:
            text = fetch_filing_text(cik, filing["accessionNumber"], filing["primaryDocument"])
        except requests.RequestException as e:
            print(f"  Skipping {ticker} filing {filing['accessionNumber']}: fetch failed ({e})")
            continue
        if not SPINOFF_TRIGGER_PATTERN.search(text):
            continue  # Item 8.01 fired, but for something unrelated to a spin-off

        terms = extract_spinoff_terms(text)
        snippet = _snippet_around_phrase(text, "spin-off") or _snippet_around_phrase(text, "spinoff")
        new_spinoffs.append({
            "ticker": ticker, "cik": cik,
            "accession_number": filing["accessionNumber"],
            "filing_date": filing["filingDate"],
            "primary_document": filing["primaryDocument"],
            "context_snippet": snippet,
            **terms,
        })

    return new_spinoffs, state


def scan_universe_for_new_spinoffs(us_tickers: list, cik_mapping: dict = None, state: dict = None) -> tuple:
    """Main entry point: scans every given US-listed ticker for newly
    detected spin-off filings. Returns (all_new_spinoffs: list, updated_
    state: dict) -- same shape as edgar_feed.scan_universe_for_new_deals,
    minus the LLM-fallback machinery (not built yet -- see module
    docstring)."""
    if cik_mapping is None:
        cik_mapping = load_cik_mapping()
    if state is None:
        state = load_spinoff_state()
    state = dict(state)

    all_spinoffs = []
    for ticker in us_tickers:
        if not _is_us_listed(ticker):
            continue
        cik = cik_mapping.get(ticker.upper())
        if cik is None:
            continue
        spinoffs, state = scan_ticker_for_new_spinoff_filings(ticker, cik, state)
        all_spinoffs.extend(spinoffs)

    return all_spinoffs, state


def run_historical_backfill_scan(us_tickers: list, cik_mapping: dict = None,
                                  save_state_fn=save_spinoff_state) -> list:
    """Same deliberate, named full-rescan-and-persist capability as
    edgar_feed.run_historical_backfill_scan: runs scan_universe_for_new_
    spinoffs with state={} (a full historical rescan across every
    ticker's available filing history) and PERSISTS the resulting state,
    rather than leaving that as ad hoc "pass state={} and remember to
    handle it yourself" tribal knowledge."""
    spinoffs, state = scan_universe_for_new_spinoffs(us_tickers, cik_mapping=cik_mapping, state={})
    save_state_fn(state)
    return spinoffs
