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

Record date and distribution date are extracted in two tiers. First, a
tight check for a date directly tagged by its own "(the "Record Date")"
-style defined-term parenthetical -- SEC's standard convention, and the
literal style Honeywell's real 2026 8-K uses for BOTH dates, back to
back ("...on June 15, 2026 (the "Record Date")... on June 29, 2026 (the
"Distribution Date")."). This tier exists because a pure proximity
search (the second tier) was tried first during development and failed
on exactly this real filing: both adjacent dates landed inside the same
search window for either phrase, so the record date and the distribution
date each got a second, "disagreeing" candidate and were both reported
ambiguous -- discovered by fetching and reading the actual filing text
after a smoke-test run on live data showed 0% record-date confidence
across every real spin-off found, not from the hand-built fixtures
alone. Only when the tight defined-term tag isn't found does extraction
fall back to the original proximity window (a short window of the
phrases "record date" / "distribution date"), which is what still
handles ADP's older, less formal phrasing ("...shareholders of record
after the market close on September 24, 2014..." -- no parenthetical tag
at all). confident is True only when exactly one distinct date is found
(by either tier); zero or disagreeing dates are recorded unconfident,
independently per field (one field being ambiguous doesn't block the
other).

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

LLM-assisted fallback added 2026-12-18, after (not before) a real
full-universe backfill validated the regex pipeline and surfaced two
genuine bugs that got fixed first (the record/distribution-date
adjacency bug, the possessive-apostrophe ratio gap). With those fixed,
the real addressable rate was still only ~12% confident ratio / ~4%
confident on all three fields across 169 real detected filings -- the
same order of magnitude as the merger module's own ~11% pre-LLM rate,
which was that module's own trigger for building this. See the
"LLM-assisted extraction fallback" section above should_attempt_llm_
extraction() for the full design (reuses edgar_feed.py's model choice,
and a stricter gate than the merger module's: only attempted for
filings that plausibly ARE a substantive terms disclosure, since real
validation showed most detected "spin-off"-keyword filings are
incidental mentions -- bios, boilerplate dividend clauses, risk
factors -- that would never yield real terms no matter how good the
model is).
"""

import json
import re

import requests

from profiles.profile_4.edgar_feed import (
    CACHE_DIR,
    LLM_EXTRACTION_MAX_TOKENS,
    LLM_EXTRACTION_MODEL,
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
#
# An optional possessive suffix is tolerated between the name and
# "common stock" ("<Name>'s common stock", not just "<Name> common
# stock") -- found via real historical validation: Illumina's actual
# GRAIL spin-off COMPLETION 8-K (2024-06-24) phrases it as "one share of
# GRAIL's common stock for every six shares of the Company's common
# stock", where the apostrophe arrives as the HTML entity &#8217;s (not
# decoded by _strip_html) sitting directly against "common stock" --
# the un-possessed pattern can't bridge '#'/digits inside that entity at
# all, so this filing was silently unmatched even though the SAME deal's
# original announcement filing (2024-06-03) matched fine and gives an
# independent, already-confirmed ratio (1/6) to check this fix against.
_POSSESSIVE_SUFFIX = r"(?:&#8217;s|&#8216;s|['\u2019]s)?"
RATIO_PATTERNS = [
    re.compile(
        rf"({_NUMBER_TOKEN})\s+shares?\s+of\s+([A-Za-z&,.\-' ]{{1,80}}?){_POSSESSIVE_SUFFIX}\s+common\s+stock\s+"
        rf"for\s+every\s+"
        rf"({_NUMBER_TOKEN})\s+shares?\s+of\s+([A-Za-z&,.\-' ]{{1,80}}?){_POSSESSIVE_SUFFIX}\s+common\s+stock",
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
    mean unconfident" discipline as _distinct_matches() in edgar_feed.py.

    This is the FALLBACK path (see _dates_with_defined_term_label, tried
    first) -- it's intentionally loose, which is exactly what makes it
    unsafe to rely on alone: real filings checked against this module
    (e.g. Honeywell's actual 2026 8-K, fetched and read directly off
    EDGAR) state the record date and the distribution date in two
    back-to-back sentences, each tagging ITS OWN date with its own
    defined-term parenthetical -- "...on June 15, 2026 (the "Record
    Date")... on June 29, 2026 (the "Distribution Date")." Both dates
    land inside the same window either phrase is searched from, so a
    pure proximity search finds two candidates for each phrase and
    reports both record date AND distribution date as ambiguous, even
    though each date is unambiguously tagged right there in the text.
    _dates_with_defined_term_label catches that case; this function
    only runs when that one comes up empty (e.g. ADP's older, less
    formal phrasing, which has no such parenthetical tag)."""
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


# How far after a date to look for its own "(the "Record Date")"-style
# defined-term tag -- wide enough for a short qualifier in between (e.g.
# "(New York City time)"), narrow enough to not cross into the next
# sentence's own parenthetical.
_DEFINED_TERM_WINDOW = 80

_PAREN_DEFINED_TERM_PATTERN = re.compile(r"\(\s*the\s+(.{0,60}?)\)", re.IGNORECASE)


def _dates_with_defined_term_label(text: str, label_pattern) -> set:
    """Finds dates that are directly tagged by their OWN defined-term
    parenthetical right after them -- e.g. '...on June 15, 2026 (the
    "Record Date")' -- the standard SEC defined-term convention, and the
    literal style confirmed in Honeywell's real 2026 8-K (fetched and
    read directly off EDGAR while diagnosing a false-ambiguous result
    from _dates_near_phrase alone). Checked FIRST, before that wider
    fallback: this tight binding is what correctly tells apart two dates
    that sit right next to each other in adjacent sentences, each
    defining its own term, which a pure "any nearby date" search cannot
    do. A sentence boundary ('.') between the date and the next '('
    means the parenthetical belongs to a later, unrelated sentence, not
    this date, so that date is skipped here (not flagged, just not
    matched) -- the fallback or a genuine-ambiguity result still applies
    to it as before."""
    found = set()
    for date_match in _STANDALONE_FULL_DATE_PATTERN.finditer(text):
        tail = text[date_match.end(): date_match.end() + _DEFINED_TERM_WINDOW]
        paren_start = tail.find("(")
        if paren_start == -1 or "." in tail[:paren_start]:
            continue
        paren_match = _PAREN_DEFINED_TERM_PATTERN.match(tail[paren_start:])
        if paren_match and label_pattern.search(paren_match.group(1)):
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
    record_dates = _dates_with_defined_term_label(filing_text, RECORD_DATE_PHRASE_PATTERN)
    if not record_dates:
        record_dates = _dates_near_phrase(filing_text, RECORD_DATE_PHRASE_PATTERN)
    distribution_dates = _dates_with_defined_term_label(filing_text, DISTRIBUTION_DATE_PHRASE_PATTERN)
    if not distribution_dates:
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


# ---------------------------------------------------------------------
# LLM-assisted extraction fallback (added 2026-12-18)
# ---------------------------------------------------------------------
#
# Per the project's own standing instruction (exhaust free extraction
# before reaching for an LLM), this was deliberately deferred until a
# real full-universe backfill validated the regex pipeline AND fixed
# the real bugs that surfaced (the record/distribution-date adjacency
# bug, the possessive-apostrophe ratio-phrasing gap -- see this file's
# own history and claude/profile-4-event-driven-research.md). With
# those fixed first, the real addressable rate was still only ~12%
# confident ratio and ~4% confident on all three fields across 169
# real detected spin-off-related 8-Ks -- the same order of magnitude as
# merger-arb's own ~11% pre-LLM rate, which was that module's own
# trigger for building this. Reuses edgar_feed.py's model choice
# (LLM_EXTRACTION_MODEL -- confirmed available on this account) and
# max_tokens cap rather than re-guessing a model id, same "don't
# duplicate shared plumbing" discipline as the rest of this module.
#
# should_attempt_llm_extraction() went through two versions. The first
# tried to control cost by pre-filtering to filings that mention "record
# date"/"distribution date"/"distribution ratio" somewhere (reasoning:
# the real full-universe scan showed most detected 8.01+"spin-off"
# filings are NOT substantive terms disclosures at all -- board-member
# bios, generic dividend-protection boilerplate, risk factors,
# notes-offering filings that only reference a past spin-off in
# passing). Measured directly, that version only reached 30 of 140
# unparsed filings (the rest were screened out before the model ever
# saw them), and produced a much smaller improvement (7 -> 15 of 169
# confident on all three fields) than the merger module's own LLM
# fallback (76 -> 185 of 518) -- a real, measured gap, not a guess.
# Loosened to match the merger module's own gate exactly (attempt
# whenever unconfident, full stop): this model is the cheap/fast tier
# with a bounded snippet and token cap, the scan-wide max_llm_calls cap
# is the real safety valve, and the model's own self-reported confidence
# already does the filtering the keyword pre-filter was trying to do by
# hand -- see should_attempt_llm_extraction's own docstring for the
# measured before/after.
#
# Scope note: only attempted when the RATIO is unconfident (the
# economically primary field for sizing) -- a filing with a confident
# ratio but an ambiguous date (e.g. two real cases found in the
# full-universe backfill: DOC's 2016-10-13 filing, GE's 2023-01-04
# filing, both already cross-confirmed from a second independent
# filing for the same deal) does not get its own LLM attempt. This
# keeps the call budget focused on the field that actually blocks using
# a detection at all, rather than spending tokens chasing every
# possible date ambiguity -- extend this if date-only gaps turn out to
# matter once this feeds into runner/sizing logic.

LLM_SPINOFF_SNIPPET_CHARS = 4000

LLM_SPINOFF_SYSTEM_PROMPT = (
    "You extract structured spin-off distribution facts from a snippet "
    "of an SEC Form 8-K's Item 8.01 section. Respond with ONLY a single "
    "JSON object and nothing else -- no markdown code fence, no "
    "explanation -- matching exactly this shape:\n"
    '{"shares_received_per_held": <number or null>, '
    '"record_date": "<YYYY-MM-DD> or null", '
    '"distribution_date": "<YYYY-MM-DD> or null", '
    '"confidence": "high" | "low"}\n\n'
    "shares_received_per_held is the number of SPIN-OFF COMPANY shares "
    "received per ONE share of the PARENT company held (e.g. \"one share "
    "of SpinCo common stock for every three shares of Parent common "
    "stock\" means 1/3 = 0.3333). record_date is the date used to "
    "determine which shareholders are entitled to the distribution; "
    "distribution_date is the date the shares are actually paid out to "
    "those shareholders -- these are frequently DIFFERENT dates, and "
    "neither should be confused with the 8-K's own filing date or the "
    "date the spin-off was first announced. Set confidence to \"low\" "
    "whenever you are genuinely unsure about ANY field, rather than "
    "guessing -- a wrong \"high\" is worse than an honest \"low\" or a "
    "null field here."
)


def _build_llm_spinoff_snippet(filing_text: str, max_chars: int = LLM_SPINOFF_SNIPPET_CHARS) -> str:
    """Same reasoning as edgar_feed._build_llm_extraction_snippet:
    anchors on the first spin-off-keyword mention (where the real,
    deal-specific prose reliably clusters) rather than sending the
    whole fetched filing text, which runs to tens of thousands of
    characters of mostly irrelevant cover-page/exhibit/signature
    boilerplate."""
    match = SPINOFF_TRIGGER_PATTERN.search(filing_text)
    start = max(0, match.start() - 200) if match else 0
    return filing_text[start:start + max_chars]


def _build_llm_spinoff_user_prompt(snippet: str, ticker: str) -> str:
    return f"Ticker: {ticker}\n\nFiling excerpt:\n{snippet}"


def _parse_llm_spinoff_response(raw_text: str):
    """Best-effort JSON parse of the model's response. Returns None
    (never a guessed/default dict) on any parse failure or missing
    field -- same convention as edgar_feed._parse_llm_extraction_
    response, so callers can tell a malformed response apart from a
    genuine low-confidence extraction."""
    text = raw_text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[1] if "\n" in text else text
        text = text.rsplit("```", 1)[0] if "```" in text else text
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    required = {"shares_received_per_held", "record_date", "distribution_date", "confidence"}
    if not isinstance(data, dict) or not required.issubset(data.keys()):
        return None
    return data


def extract_spinoff_terms_via_llm(filing_text: str, ticker: str, client=None,
                                   model: str = LLM_EXTRACTION_MODEL,
                                   max_tokens: int = LLM_EXTRACTION_MAX_TOKENS) -> dict:
    """LLM-assisted fallback extraction for one filing. See this
    section's own module-level comment for the token-cost discipline
    and the reasoning behind building this at all.

    Returns {"shares_received_per_held", "record_date",
    "distribution_date", "confident", "terms_source": "llm_assisted",
    "note"} -- the subset of extract_spinoff_terms()'s shape this
    function can actually produce (it doesn't attempt spinco_name_raw/
    parent_name_raw, which are informational only and not needed for
    sizing).

    Same asymmetry as edgar_feed.extract_deal_terms_via_llm, worth
    reading before trusting this in position sizing: confident here is
    the model's own self-reported "confidence", with no independent
    mechanical cross-check the way a regex match's ratio gets checked
    against nothing currently (this module has no price-based sanity
    check at all, regex or LLM) -- treat llm_assisted terms as weaker
    evidence than a regex-confirmed value.

    Never raises: any failure (missing API key, client construction
    error, network/API error, malformed response) comes back as
    confident=False with an explanatory note -- same "a failure is
    never a silent pass" convention as edgar_feed's version."""
    failure = {
        "shares_received_per_held": None, "record_date": None, "distribution_date": None,
        "confident": False, "terms_source": "llm_assisted", "note": "",
    }

    if client is None:
        try:
            import anthropic
            client = anthropic.Anthropic()
        except Exception as e:
            failure["note"] = f"could not initialize Anthropic client: {e}"
            return failure

    snippet = _build_llm_spinoff_snippet(filing_text)
    try:
        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=LLM_SPINOFF_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": _build_llm_spinoff_user_prompt(snippet, ticker)}],
        )
        text_block = next((b for b in response.content if getattr(b, "type", None) == "text"), None)
        if text_block is None:
            raise ValueError("no text block in response content (got only thinking/other block types)")
        raw_text = text_block.text
    except Exception as e:
        failure["note"] = f"LLM extraction API call failed: {e}"
        return failure

    parsed = _parse_llm_spinoff_response(raw_text)
    if parsed is None:
        failure["note"] = "LLM response was not valid JSON in the expected shape"
        return failure

    confidence = parsed.get("confidence")
    ratio = parsed.get("shares_received_per_held")
    # The model's own "confidence" field is NOT trusted blind here --
    # found via real validation (2026-12-18 full-universe backfill):
    # several responses came back {"shares_received_per_held": null, ...,
    # "confidence": "high"}, directly violating this prompt's own
    # instruction ("confidence low whenever unsure about ANY field").
    # A "confident" ratio extraction with no actual ratio value is a
    # contradiction in terms and must never be passed on as usable --
    # downstream sizing code trusting "confident: True" to mean "this
    # number is usable" would otherwise silently receive None.
    confident = confidence == "high" and isinstance(ratio, (int, float)) and ratio > 0
    note = ""
    if confidence == "high" and not confident:
        note = "LLM self-reported high confidence but gave no usable ratio value -- discarded"
    elif confidence != "high":
        note = "LLM self-reported low confidence"
    return {
        "shares_received_per_held": ratio if confident else None,
        "record_date": parsed.get("record_date"),
        "distribution_date": parsed.get("distribution_date"),
        "confident": confident,
        "terms_source": "llm_assisted",
        "note": note,
    }


def should_attempt_llm_extraction(filing_text: str, terms: dict) -> bool:
    """Gate function -- see this section's own module-level comment for
    the full reasoning. True whenever the regex ratio extraction is
    unconfident -- same breadth as edgar_feed.should_attempt_llm_
    extraction's own gate (attempt on every unconfident target/unknown-
    role filing, no keyword pre-filter), not the narrower "must mention
    record date/distribution date/distribution ratio" keyword gate this
    function used in its first version.

    That narrower version was tried first and measured directly: a
    full-universe backfill run with it in place made only 30 of 140
    unparsed filings' worth of LLM calls (the other 110 were screened
    out before the model ever saw them), and the resulting improvement
    (7 -> 15 of 169 confident on all three fields) was much smaller than
    the merger module's own LLM fallback achieved (76 -> 185 of 518).
    Since this model is the cheap/fast tier with a bounded ~4,000-char
    snippet and a 400-token cap, and the scan-wide max_llm_calls cap is
    the real safety valve against runaway spend, letting the model's own
    self-reported confidence do the filtering (same reliance the merger
    module places on it for "unknown"-role filings) rather than
    pre-guessing which filings are "worth" a shot is both cheaper to
    reason about and, per this project's own comparison, demonstrably
    more effective."""
    return not terms.get("confident")


def load_spinoff_state() -> dict:
    """Returns {ticker: last_seen_accession_number}. Kept entirely
    separate from edgar_feed.py's merger-arb state (own cache file) --
    these are two independent event streams for two independent sleeves,
    and conflating their state would mean a ticker already scanned for
    one sleeve's purpose gets silently skipped for the other's."""
    return _load_json_cache(SPINOFF_STATE_FILE) or {}


def save_spinoff_state(state: dict) -> None:
    _save_json_cache(state, SPINOFF_STATE_FILE)


def scan_ticker_for_new_spinoff_filings(ticker: str, cik: int, state: dict,
                                         use_llm_fallback: bool = True, llm_client=None,
                                         llm_calls_remaining: list = None) -> tuple:
    """Same incremental-scan shape as edgar_feed.scan_ticker_for_new_
    merger_filings: checks only NEW 8-Ks since state[ticker], filters to
    Item 8.01 + the spin-off keyword, extracts terms, never guesses.
    Returns (new_spinoffs: list of dicts, updated_state: dict).
    updated_state is NOT saved to disk here -- caller persists via
    save_spinoff_state(), same explicit-persistence convention as every
    other state file in this project.

    use_llm_fallback, llm_client, llm_calls_remaining: see the
    "LLM-assisted extraction fallback" section's module-level comment
    above should_attempt_llm_extraction. llm_calls_remaining is a
    single-element list used as a mutable counter shared across calls
    (so the MAX_LLM_CALLS_PER_SCAN-equivalent cap applies scan-wide, not
    per-ticker) -- same convention edgar_feed.py already established."""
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

        if (use_llm_fallback and should_attempt_llm_extraction(text, terms)
                and (llm_calls_remaining is None or llm_calls_remaining[0] > 0)):
            if llm_calls_remaining is not None:
                llm_calls_remaining[0] -= 1
            llm_result = extract_spinoff_terms_via_llm(text, ticker, client=llm_client)
            if llm_result.get("confident"):
                # Only the ratio is taken wholesale from the LLM (it's
                # the field that gated this attempt); a date field is
                # only overwritten if the regex path itself couldn't
                # confidently resolve it -- a mechanically-confirmed
                # regex date is stronger evidence than an LLM self-
                # report and is never downgraded in favor of one.
                terms = dict(terms)
                terms["shares_received_per_held"] = llm_result["shares_received_per_held"]
                terms["confident"] = True
                terms["terms_source"] = "llm_assisted"
                terms["note"] = ""
                if not terms.get("confident_record_date") and llm_result.get("record_date"):
                    terms["record_date"] = llm_result["record_date"]
                    terms["confident_record_date"] = True
                if not terms.get("confident_distribution_date") and llm_result.get("distribution_date"):
                    terms["distribution_date"] = llm_result["distribution_date"]
                    terms["confident_distribution_date"] = True
            else:
                # Recorded even on an unconfident LLM attempt, so a
                # scan report can distinguish "never tried" from "tried
                # and the model itself wasn't sure" -- same convention
                # edgar_feed.py already established.
                terms["llm_extraction_attempted"] = True
                terms["llm_extraction_note"] = llm_result.get("note", "")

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


def scan_universe_for_new_spinoffs(us_tickers: list, cik_mapping: dict = None, state: dict = None,
                                    use_llm_fallback: bool = True, llm_client=None,
                                    max_llm_calls: int = 50) -> tuple:
    """Main entry point: scans every given US-listed ticker for newly
    detected spin-off filings. Returns (all_new_spinoffs: list, updated_
    state: dict) -- same shape as edgar_feed.scan_universe_for_new_deals,
    including its LLM-fallback machinery (see the "LLM-assisted
    extraction fallback" section above).

    max_llm_calls: hard cap on LLM extraction calls for this ENTIRE
    scan call, independent of should_attempt_llm_extraction()'s
    per-filing gating -- same safety-valve reasoning as edgar_feed's
    MAX_LLM_CALLS_PER_SCAN: if the regex pipeline ever regressed and
    made every filing look unconfident, the gating alone wouldn't stop
    a full-universe scan from spending tokens on all of them. Defaults
    to 50 (same default as edgar_feed.MAX_LLM_CALLS_PER_SCAN); pass
    higher explicitly for a deliberate full-coverage backfill run."""
    if cik_mapping is None:
        cik_mapping = load_cik_mapping()
    if state is None:
        state = load_spinoff_state()
    state = dict(state)

    llm_calls_remaining = [max_llm_calls]
    all_spinoffs = []
    for ticker in us_tickers:
        if not _is_us_listed(ticker):
            continue
        cik = cik_mapping.get(ticker.upper())
        if cik is None:
            continue
        spinoffs, state = scan_ticker_for_new_spinoff_filings(
            ticker, cik, state,
            use_llm_fallback=use_llm_fallback, llm_client=llm_client,
            llm_calls_remaining=llm_calls_remaining,
        )
        all_spinoffs.extend(spinoffs)

    if use_llm_fallback and llm_calls_remaining[0] <= 0:
        print(f"  LLM extraction call cap ({max_llm_calls}) reached this scan -- "
              f"some unconfident filings may not have gotten an LLM-assisted attempt.")

    return all_spinoffs, state


def run_historical_backfill_scan(us_tickers: list, cik_mapping: dict = None,
                                  save_state_fn=save_spinoff_state,
                                  use_llm_fallback: bool = True, llm_client=None,
                                  max_llm_calls: int = 50) -> list:
    """Same deliberate, named full-rescan-and-persist capability as
    edgar_feed.run_historical_backfill_scan: runs scan_universe_for_new_
    spinoffs with state={} (a full historical rescan across every
    ticker's available filing history) and PERSISTS the resulting state,
    rather than leaving that as ad hoc "pass state={} and remember to
    handle it yourself" tribal knowledge."""
    spinoffs, state = scan_universe_for_new_spinoffs(
        us_tickers, cik_mapping=cik_mapping, state={},
        use_llm_fallback=use_llm_fallback, llm_client=llm_client, max_llm_calls=max_llm_calls,
    )
    save_state_fn(state)
    return spinoffs
