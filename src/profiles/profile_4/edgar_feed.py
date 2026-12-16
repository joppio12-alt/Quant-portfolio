"""
profiles/profile_4/edgar_feed.py

Free, keyless SEC EDGAR data feed for detecting newly-announced M&A deals
affecting tickers in this project's universe -- the merger-arb sleeve's
core data dependency (persona doc: "M&A announcement/deal-terms feed --
no current source"). Scoped to US-listed tickers only (no exchange
suffix, same convention core/price_cache.py uses to mean "US/NASDAQ/NYSE")
-- European-only listings have no SEC filings and are out of scope for
this sleeve specifically, a deliberate, acknowledged limitation, not an
oversight (see claude/trader-profiles/profile-4-event-driven.md).

Three layers, in order of what each call actually does:

1. CIK mapping (ticker -> SEC Central Index Key). SEC publishes
   company_tickers.json once; CIK assignments are permanent, so this is
   cached with NO staleness check at all, same reasoning as the
   dashboard's company-names cache (core/dashboard/data.py) -- the data
   simply doesn't change, so there's nothing to go stale.

2. Per-company recent-filings check, via SEC's per-CIK "submissions"
   JSON (data.sec.gov/submissions/CIK##########.json), which lists each
   recent filing's form type and an explicit `items` field (e.g.
   "1.01,9.01") -- this tells us whether Item 1.01 (material definitive
   agreement) fired WITHOUT downloading and parsing the filing itself.
   State (last-seen accession number per ticker) means each cycle only
   looks at genuinely new filings, not the whole history every time --
   same incremental-fetch discipline as core/price_cache.py.

3. Conservative term extraction, PLUS an independent price-sanity
   cross-check (added 2026-12-15 after a historical validation scan --
   see _sanity_check_terms's own docstring). Only a new 8-K that BOTH
   carries Item 1.01 AND whose filing text contains the literal phrase
   "Agreement and Plan of Merger" gets its document text fetched and
   regex-scanned for consideration terms (cash per share, stock exchange
   ratio, or both). If the regex can't find exactly one unambiguous
   match, OR if a seemingly-unambiguous match fails a plausibility check
   against independent data (the ticker's own actual pre-announcement
   price, or a sane absolute bound on a stock ratio), the deal is
   recorded as detected-but-UNPARSED and left for the runner to skip,
   never guessed at -- the same "don't force it" discipline already used
   elsewhere in this project (the transaction-cost filter, the cash-
   reserve floor, the rebalance drift band). A wrong offer price feeding
   deal-break-probability sizing is worse than no detection at all.
   Every detected deal, parsed or not, carries a short text snippet
   around the matched phrase, so an unparsed result is a concrete real
   example to refine the patterns against later, not a silent dead end.

   Follow-up-filing recovery (added 2026-12-16): a 2026-12-15 validation
   scan found only ~11% of detected merger 8-Ks (56 of 517) yield
   confident terms straight from the announcement 8-K -- the initial
   press-release text is often loose/promotional ("combination valued at
   approximately...") in exactly the way this module's patterns are
   built to refuse. SEC rules require far more precise consideration
   language in two filing types tied to the SAME deal, filed later: a
   merger proxy (DEFM14A, shareholders vote on the exact terms) or a
   cash-tender-offer document (SC 14D9 / SC TO-T). So when the 8-K
   itself doesn't parse confidently, scan_ticker_for_new_merger_filings
   now also checks that ticker's OTHER recent filings for one of these
   three forms dated after the 8-K, and retries extraction on whichever
   one it finds first that parses confidently (same extract_deal_terms
   + _sanity_check_terms path, sanity-checked against the ORIGINAL 8-K's
   filing date, since that's the real pre-announcement reference point,
   not the later follow-up filing's own date). This is strictly
   additive -- a deal that already parsed confidently from the 8-K never
   triggers a follow-up fetch -- and still never guesses: if none of the
   follow-ups parse confidently either, the deal stays unparsed exactly
   as before. See terms_source on the result for which document (if any)
   actually supplied the confident terms.

   Deal-role classification (added 2026-12-16): inspecting real
   "unparsed" results from the follow-up-filing scan above surfaced a
   bigger issue than missing patterns -- a large share of this project's
   large/mid-cap universe shows up in detected deals as the ACQUIRER,
   not the target (e.g. HPE's own 8-K about acquiring Juniper, not
   Juniper's own 8-K about being acquired). When that's the case, any
   extracted cash_per_share/stock_exchange_ratio prices the TARGET's
   shares, not ticker's own, so the price-sanity check's premium
   comparison against ticker's own pre-announcement price is a category
   error, not a real plausibility check -- confirmed directly: HPE's
   genuinely correct $40.00/share Juniper offer was downgraded against
   HPE's own $15.34 price, and PCA's genuinely correct $12.55/share
   Boise offer was downgraded against PCA's own $40.66. _classify_deal_
   role() tags each deal "target", "acquirer", or "unknown" (conservative
   -- never guessed). Rebuilt once already (see _classify_deal_role's own
   docstring): an initial version assumed a filing self-references the
   filer as "the Company," which real filings contradict often enough
   (naming the filer directly, or defining "the Company" as the OTHER
   side) that it was 100% wrong on live validation. The current version
   trusts no single generic word -- it resolves each filing's own
   placeholder terms ("Parent," "Merger Sub," etc.) back to real entity
   names, then determines role from merger structure (whoever owns the
   Merger Sub is the acquirer; whoever ends up merged into it is the
   target, accounting for both forward- and reverse-triangular merger
   structures). _sanity_check_terms treats acquirer-side cash terms as
   unverifiable (this project doesn't track the target's own price in
   these cases) rather than running a meaningless comparison. This
   doesn't recover more confident terms on its own -- it can't, there's
   still no independent check available for the target side of an
   acquirer-side deal -- but it correctly separates "this project
   structurally can't act on this" (ticker is the acquirer; the real
   arbitrage opportunity is a target that usually isn't even in this
   587-ticker universe) from "the regex genuinely missed something,"
   which is what the confident/unparsed counts should actually be
   measuring.

   Each deal also carries an expected-closing-date estimate
   (extract_expected_close(), added 2026-12-16), needed to annualize a
   deal's spread for sizing. Same two-layer discipline: a conservative
   regex extracts an EXPLICIT closing-date statement when a filing
   states one plainly (full date, month/year, quarter, or half-year
   phrasing, in that order of specificity); when it can't, it falls
   back to filing_date + DEFAULT_DAYS_TO_CLOSE (136 days, the real
   median from SEC DERA's own 2020-2024 completed-deal data -- see that
   constant's docstring), not a guess. confident_close_date distinguishes
   a real extraction from the fallback, same pattern as `confident` on
   the consideration terms.

   LLM-assisted extraction fallback (added 2026-12-16, see
   extract_deal_terms_via_llm's own section comment for the full
   design): after the regex pipeline and follow-up-filing recovery are
   both exhausted, a full-universe validation scan still found only ~2
   confident, actionable (target-side) deals out of 518 detected merger
   8-Ks -- per the project's own instruction to exhaust free extraction
   first, this is the trigger for a complementary (not replacement) LLM
   pass on whatever's left unconfident. Deliberately built for low token
   cost: a bounded ~4,000-character snippet (not the full filing text),
   a 400-token output cap, a cheap/fast model tier by default, a hard
   per-scan call cap, and per-filing gating that skips anything already
   confident or already known to be acquirer-side. Unlike the regex
   path's price-sanity cross-check, there's currently no independent way
   to verify an LLM's self-reported confidence -- see that function's
   own docstring for why this is a real limitation to weigh in any
   downstream sizing logic, not an oversight.

Rate limiting: SEC's fair-access guidance asks for a descriptive
User-Agent (name + contact email) and roughly <=10 requests/second.
_throttled_get() enforces a minimum spacing between ANY two requests
this module makes, regardless of which function issues them, rather
than trusting each caller to self-throttle independently.
"""

import datetime
import json
import re
import time
from pathlib import Path

import pandas as pd
import requests

from core.price_cache import _get_price_history_native

USER_AGENT = "Quant-Portfolio-Project quantportfolioproject@gmail.com"
REQUEST_HEADERS = {"User-Agent": USER_AGENT}

# Minimum seconds between any two requests this module makes -- 0.15s is
# ~6.7 req/s, comfortably under SEC's ~10 req/s guidance even allowing
# for clock/latency slop, rather than cutting it close to the limit.
MIN_REQUEST_INTERVAL = 0.15
_last_request_time = [0.0]  # single-element list: mutable closure-friendly "nonlocal"

CIK_LOOKUP_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL_TEMPLATE = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
FILING_DOC_URL_TEMPLATE = "https://www.sec.gov/Archives/edgar/data/{cik_short}/{accession_nodash}/{document}"

CACHE_DIR = Path("../data/profile_4_cache/")
CIK_CACHE_FILE = CACHE_DIR / "cik_mapping.json"
COMPANY_NAME_CACHE_FILE = CACHE_DIR / "company_names.json"
EDGAR_STATE_FILE = CACHE_DIR / "edgar_state.json"
DEALS_STATE_FILE = CACHE_DIR / "detected_deals.json"

MERGER_AGREEMENT_PHRASE = "agreement and plan of merger"

# Deal-role classification (added 2026-12-16, REBUILT 2026-12-16 same
# day after a direct inspection of its own output caught it producing
# WRONG results). The first version leaned on filings consistently
# self-defining the filer as "the Company" -- but that convention isn't
# universal: plenty of real merger 8-Ks instead name the filer directly
# (e.g. "Okta, Inc. (\"Okta\")") or as "Parent", and define "the Company"
# as the TARGET instead (e.g. "...Auth0, Inc., a Delaware corporation
# (the \"Company\")..." in Okta's own 2021-03-03 8-K about ACQUIRING
# Auth0). The original version read that as Okta describing itself being
# acquired -- backwards. A direct check of its first live run found ALL
# SIX of its "target" classifications were actually acquirer-side deals
# (Okta/Auth0, Vertex/Alpine Immune Sciences, Darden/Chuy's,
# Darden/Ruth's Hospitality, Twilio's 2021 deal, Public Storage/NSA) --
# a 100% false-positive rate on the only bucket meant to be actionable,
# worse than not classifying at all.
#
# This version doesn't trust ANY generic placeholder term at all.
# Instead: a merger always creates a "Merger Sub" formed BY the acquirer
# specifically for the transaction, so whoever OWNS the Merger Sub is
# the acquirer, by definition, regardless of which placeholder term (or
# none) the filing happens to call that party. Symmetrically, whoever is
# stated to "merge with and into" the Merger Sub is the target -- the
# entity being absorbed and ceasing to exist. Both of those references
# can themselves be placeholders ("Parent", "the Company"), so
# _resolve_defined_terms() first maps every placeholder this specific
# filing defines back to the real entity name declared alongside it
# (e.g. {"parent": "Vertex Pharmaceuticals Incorporated"}), and only
# THEN is the resolved real name compared against `ticker`'s own actual
# company name/ticker/acronym (_name_refers_to_ticker) -- never against
# a generic word that could mean either side depending on the filing.

_LEGAL_SUFFIX_PATTERN = re.compile(
    r"\b(incorporated|corporation|corp|inc|company|co|limited|ltd|holdings?|"
    r"group|plc|llc|l\.l\.c|lp|l\.p|trust|n\.v|s\.a|se)\b\.?",
    re.IGNORECASE,
)


def _normalize_company_name(name: str) -> str:
    """Lowercases, strips punctuation and common legal-entity suffixes,
    collapses whitespace -- just enough to compare two spellings of the
    same company (e.g. a filing's "Hewlett Packard Enterprise" against
    SEC's registered "Hewlett Packard Enterprise Company"), not a
    rigorous legal-name parser."""
    name = re.sub(r"[.,()]", " ", name)
    name = _LEGAL_SUFFIX_PATTERN.sub(" ", name)
    return re.sub(r"\s+", " ", name).strip().lower()


def _company_acronym(name: str) -> str:
    """First letter of each significant word in the normalized name,
    e.g. "hewlett packard enterprise" -> "HPE" -- filings very commonly
    self-reference using exactly this kind of short form, which is also,
    not coincidentally, often identical to the ticker itself."""
    return "".join(word[0] for word in _normalize_company_name(name).split() if word).upper()


# Matches a filing's own internal defined-term declarations, e.g.
# '...Vertex Pharmaceuticals Incorporated, a Massachusetts corporation
# ("Parent")...' or '...Alpine Immune Sciences, Inc., a Delaware
# corporation (the "Company")...' -- used to resolve a placeholder term
# back to the real entity name the filing assigned it, specifically
# for THIS filing (the same word can mean different things in a
# different filing, so nothing here is cached across calls).
_DEFINED_TERM_PATTERN = re.compile(
    # No re.IGNORECASE here or on the two patterns below -- Python's
    # IGNORECASE makes [A-Z] match lowercase too, silently defeating the
    # "entity names start with a capital letter" anchor these patterns
    # rely on to avoid starting a capture mid-phrase (caught directly: a
    # test on realistic text captured "and Alpine Immune Sciences, Inc."
    # starting from the lowercase "and" before IGNORECASE was removed).
    # Real filings consistently lowercase the connector words ("a
    # Delaware corporation", "wholly owned subsidiary of") in running
    # prose, so case-sensitive matching is actually the more correct
    # choice here, not just a workaround.
    r"([A-Z][A-Za-z&,.\-' ]{1,100}?),?\s+(?:a|an)\s+[A-Za-z\s]{1,40}?"
    r"(?:corporation|company|limited liability company|partnership|trust)"
    # Real filings routinely insert more description between the entity
    # type and its defined-term parenthetical (e.g. "...a Delaware
    # corporation and a wholly owned subsidiary of Parent (\"Merger
    # Sub\")"). Originally allowed up to 120 chars of that; found (via
    # the CVS/Oak Street Health 8-K, filed 2023-02-08) that a gap this
    # wide can bridge PAST an unrelated entity with no defined term of
    # its own in that sentence ("...Oak Street Health, Inc., a Delaware
    # corporation, Halo Merger Sub Corp. ... (\"Merger Sub\")...") and
    # wrongly pair it with the NEXT entity's parenthetical. Shrunk to 50
    # chars -- measured against real filing text, genuine same-entity
    # gaps ("and a wholly owned subsidiary of Parent ") run ~40-47
    # chars, while the false Oak-Street-Health bridge needed ~115 --
    # so 50 blocks the false case while still covering the real ones.
    # Bounded by [^()] so it can never swallow past an unrelated
    # parenthetical either.
    r"[^()]{0,50}?\(\s*(?:the\s+)?[“\"]([^”\"]{1,40})[”\"]\s*\)"
)

# Some filings put the defined-term parenthetical immediately after the
# entity name itself, BEFORE any "a [State] corporation" descriptor --
# e.g. '...CVS Pharmacy, Inc. ("Parent"), a Rhode Island corporation and
# wholly owned direct subsidiary of...'. _DEFINED_TERM_PATTERN requires
# the entity-type keyword first and so never matches this ordering at
# all. No entity-type requirement here, and the name capture is kept
# short (~50 chars) since there's no entity-type keyword to anchor the
# end of the name -- long enough for real company names, short enough
# to not run on into unrelated text.
_DEFINED_TERM_PATTERN_IMMEDIATE = re.compile(
    r"([A-Z][A-Za-z&,.\-' ]{1,50}?)\s*\(\s*(?:the\s+)?[“\"]([^”\"]{1,40})[”\"]\s*\)"
)


def _resolve_defined_terms(filing_text: str) -> dict:
    """Returns {defined_term_lower: entity_name} for every declaration
    either pattern finds, e.g. {"parent": "Vertex Pharmaceuticals
    Incorporated", "company": "Alpine Immune Sciences, Inc.", "merger
    sub": "Adams Merger Sub, Inc."}. Collects every match, not just the
    first -- a merger 8-K typically defines several entities this way.
    Runs the IMMEDIATE (name-then-parenthetical) pattern first and the
    AFTER-TYPE (name-then-entity-type-then-parenthetical) pattern
    second, deliberately: AFTER-TYPE's captures are more reliable (the
    entity-type keyword anchors the name boundary precisely), so on a
    key collision its result overwrites IMMEDIATE's messier one."""
    terms = {}
    for pattern in (_DEFINED_TERM_PATTERN_IMMEDIATE, _DEFINED_TERM_PATTERN):
        for match in pattern.finditer(filing_text):
            entity_name, term = match.group(1).strip(), match.group(2).strip().lower()
            terms[re.sub(r"^the\s+", "", term)] = entity_name
    return terms


# Whoever owns the Merger Sub formed a subsidiary specifically to carry
# out this transaction -- that's the acquirer, always, regardless of
# what the filing calls that party. Allows an optional "direct"/
# "indirect" qualifier between "owned" and "subsidiary" -- the CVS/Oak
# Street Health 8-K uses "wholly owned direct subsidiary of", which the
# original (unqualified) pattern didn't match at all, producing zero
# owner matches for that filing.
MERGER_SUB_OWNER_PATTERN = re.compile(
    r"wholly[\s-]owned(?:\s+(?:direct|indirect))?\s+subsidiary of\s+([A-Z][A-Za-z&,.\-' ]{1,80}?)\s*[,.)(]"
)
# Whoever is stated to merge with and into something is the entity being
# absorbed and ceasing to exist as an independent company -- but WHICH
# side that is (target vs. Merger Sub) depends on the merger structure,
# handled below in _classify_deal_role: in a forward-triangular merger
# the TARGET merges into Merger Sub (so the subject captured here IS the
# target); in a reverse-triangular merger it's the reverse -- MERGER SUB
# merges into the target, and the target is what follows "into" instead
# (the object, captured by MERGE_INTO_OBJECT_PATTERN below). Confirmed
# via the CVS/Oak Street Health 8-K (filed 2023-02-08): "...Merger Sub
# will merge with and into Oak Street Health and Oak Street Health will
# be the surviving corporation..." -- a reverse-triangular structure,
# common specifically to preserve the target's existing contracts,
# licenses, or registrations, that the original (subject-is-always-the-
# target) assumption got backwards.
MERGE_INTO_SUBJECT_PATTERN = re.compile(
    r"([A-Z][A-Za-z&,.\-' ]{1,80}?)\s+will merge with and into",
)
MERGE_INTO_OBJECT_PATTERN = re.compile(
    r"will merge with and into\s+([A-Z][A-Za-z&,.\-' ]{1,80}?)\s*[,.)(]",
)
# Filings almost universally label the acquirer's transaction subsidiary
# with a defined term containing the literal words "Merger Sub" (e.g.
# "Merger Sub", "Merger Subsidiary", "Halo Merger Sub Corp." itself) --
# a standard enough convention across SEC merger filings to use as the
# signal for "this side of the merge-into sentence is Merger Sub, not
# the target", regardless of which filing's own placeholder scheme is
# in play.
_MERGER_SUB_LABEL_PATTERN = re.compile(r"merger\s*sub", re.IGNORECASE)


def _resolve_entity_reference(raw_name: str, defined_terms: dict) -> str:
    """raw_name is whatever text immediately followed "wholly owned
    subsidiary of" or preceded "will merge with and into" -- EITHER
    already a real company name (e.g. "Okta", "ConocoPhillips") OR a
    placeholder this same filing defines elsewhere (e.g. "Parent", "the
    Company"). Resolves the placeholder case via `defined_terms`
    (THIS filing's own mapping, never assumed from another filing);
    returns raw_name unchanged when it isn't a known placeholder here."""
    key = re.sub(r"^the\s+", "", raw_name.strip().lower())
    return defined_terms.get(key, raw_name)


def _name_refers_to_ticker(entity_name: str, ticker: str, company_title: str) -> bool:
    """True if `entity_name` (already resolved past any defined-term
    placeholder) plausibly refers to `ticker`'s own company. Three ways
    to match, any one sufficient: (1) entity_name IS the ticker symbol,
    verbatim -- companies very commonly self-reference by their own
    ticker in filing prose (e.g. "HPE", "ICE"); (2) entity_name equals
    the acronym of company_title's significant words (e.g. "Hewlett
    Packard Enterprise" -> "HPE") -- covers the same case plus filings
    using a short form that isn't literally the ticker; (3) normalized
    substring match against company_title itself -- covers filings using
    the real name, in full or in part (e.g. "ConocoPhillips")."""
    if not company_title or not entity_name:
        return False
    if entity_name.strip().upper() == ticker.upper():
        return True
    if entity_name.strip().upper() == _company_acronym(company_title):
        return True
    entity_norm = _normalize_company_name(entity_name)
    title_norm = _normalize_company_name(company_title)
    if not entity_norm or not title_norm:
        return False
    return entity_norm in title_norm or title_norm in entity_norm


def _classify_deal_role(filing_text: str, ticker: str, company_title: str = "") -> str:
    """Returns "target", "acquirer", or "unknown" -- never guessed: a
    missing company_title, or a filing where neither the Merger Sub's
    owner nor its merge-in subject resolves to `ticker`'s own company,
    or (shouldn't normally happen, but handled the same conservative way
    as everywhere else in this module) one where BOTH somehow do, all
    fall back to "unknown" rather than picking a side. See this
    constant block's own comment above for why this doesn't trust any
    single generic word like "the Company" on its own anymore."""
    if not company_title:
        return "unknown"

    defined_terms = _resolve_defined_terms(filing_text)

    owner_is_ticker = any(
        _name_refers_to_ticker(_resolve_entity_reference(m.group(1), defined_terms), ticker, company_title)
        for m in MERGER_SUB_OWNER_PATTERN.finditer(filing_text)
    )

    # Determine the actual target entity out of each "X will merge with
    # and into Y" sentence, accounting for BOTH merger structures: when
    # the subject (X) is itself the Merger Sub (a reverse-triangular
    # merger -- see MERGE_INTO_SUBJECT_PATTERN's comment), the target is
    # the OBJECT (Y) instead, since Merger Sub is what's being absorbed
    # and the target survives as a subsidiary. Otherwise (forward-
    # triangular, the common case) the subject itself is the target.
    target_is_ticker = False
    for subject_match in MERGE_INTO_SUBJECT_PATTERN.finditer(filing_text):
        raw_subject = subject_match.group(1).strip()
        if _MERGER_SUB_LABEL_PATTERN.search(raw_subject):
            object_match = MERGE_INTO_OBJECT_PATTERN.search(filing_text, subject_match.start())
            if not object_match:
                continue
            candidate = _resolve_entity_reference(object_match.group(1).strip(), defined_terms)
        else:
            candidate = _resolve_entity_reference(raw_subject, defined_terms)
        if _name_refers_to_ticker(candidate, ticker, company_title):
            target_is_ticker = True
            break

    if owner_is_ticker and not target_is_ticker:
        return "acquirer"
    if target_is_ticker and not owner_is_ticker:
        return "target"
    return "unknown"


# Follow-up filing types checked when the announcement 8-K itself doesn't
# parse confidently -- see the module docstring's "Follow-up-filing
# recovery" section for why these three specifically. Deliberately
# excludes the regular annual "DEF 14A" (too noisy -- covers routine
# executive-comp/director votes unrelated to any merger) and amendment
# suffixes ("SC 14D9/A" etc.) for now; if validation shows amendments
# matter, this can be widened later -- narrower-then-widen is the safer
# direction than the reverse.
FOLLOWUP_FORMS = ("DEFM14A", "SC 14D9", "SC TO-T")

# Conservative, deliberately narrow patterns -- a miss here means a deal
# is recorded as unparsed (safe, skippable), never a wrong guess. Numbers
# are matched as e.g. "12,345.67" or "12.67" and commas stripped before
# float() conversion.
CASH_PATTERNS = [
    re.compile(r"\$\s?([\d,]+\.\d{2})\s+(?:in\s+)?cash(?:,?\s+without\s+interest)?\s+per\s+share", re.IGNORECASE),
    re.compile(r"per\s+share(?:,?\s+in\s+cash)?\s+of\s+\$\s?([\d,]+\.\d{2})", re.IGNORECASE),
    re.compile(r"\$\s?([\d,]+\.\d{2})\s+per\s+share\s+in\s+cash", re.IGNORECASE),
]

STOCK_RATIO_PATTERNS = [
    re.compile(r"([\d]+\.\d{2,6})\s+(?:of\s+a\s+)?shares?\s+of[^.]{0,80}?common\s+stock", re.IGNORECASE),
    re.compile(r"exchange\s+ratio\s+of\s+([\d]+\.\d{2,6})", re.IGNORECASE),
]

# Independent plausibility bounds applied AFTER extract_deal_terms marks
# something "confident" -- see _sanity_check_terms's own docstring for
# why a single regex match isn't proof the match is correct.
CASH_PREMIUM_MIN = -0.10  # a "confident" cash offer below a 10% discount to the pre-announcement
                           # price is implausible for a real acquisition -- more likely a misparsed
                           # figure (special dividend, earnout, unrelated dollar amount in the text)
CASH_PREMIUM_MAX = 1.50   # occasional real deals do carry >50% premiums, but 150%+ is rare enough
                           # that it's a stronger signal of a misparse than of a genuine outlier deal
STOCK_RATIO_ABS_MIN = 0.001
STOCK_RATIO_ABS_MAX = 50.0  # real exchange ratios are almost always well under 10; this is a loose
                             # backstop against a clearly-wrong match (e.g. 881.5 -- see WAB finding
                             # from the 2026-12-15 historical validation scan), not a tight bound

PRICE_SANITY_LOOKBACK_BUFFER_DAYS = 10  # extra days of lookback beyond the filing date, to comfortably
                                         # land on the last real trading day before it (covers weekends/
                                         # holidays near the filing date)

# ---------------------------------------------------------------------
# Expected-closing-date extraction, plus a documented fallback assumption
# ---------------------------------------------------------------------
#
# No free, structured source for per-deal expected-closing dates exists
# (checked 2026-12-16 -- SEC's own data products stop at filing metadata
# and XBRL financials; the commercial options, e.g. sec-api.io's
# Strategic Transactions Data API, are paid, and no free API/bulk
# dataset turned up elsewhere either). Same two-layer approach as
# extract_deal_terms(): a conservative regex extracts an EXPLICIT
# closing-date statement when a filing states one plainly; when it
# doesn't (or states it ambiguously), this falls back to a documented
# assumption rather than leaving deal-break-probability sizing with no
# usable duration at all.
#
# Source for the fallback: SEC Division of Economic and Risk Analysis,
# "Analysis of Merger & Acquisition Activity" (Huang, Yang, Zhao, June
# 2025), https://www.sec.gov/files/dera-merger-acquis-2506.pdf, Table 2
# -- 447 completed US public-acquirer/public-target deals, 2020-2024:
# mean 162.9 days, MEDIAN 136 days from announcement to completion.
# Median chosen over mean -- less sensitive to the long right tail a
# handful of drawn-out antitrust reviews create, a more representative
# "typical" deal duration to size an assumption around.
DEFAULT_DAYS_TO_CLOSE = 136

_MONTH_NAMES = (r"January|February|March|April|May|June|July|"
                r"August|September|October|November|December")

# Most specific first: a full explicit date ("expected to close on June
# 30, 2027" / "...be completed by June 30, 2027").
CLOSING_DATE_FULL_PATTERNS = [
    re.compile(
        rf"expected to (?:close|be completed|complete)\s+(?:on|by)?\s*(?:or about\s+)?"
        rf"((?:{_MONTH_NAMES})\s+\d{{1,2}},?\s+\d{{4}})",
        re.IGNORECASE,
    ),
]

# Month + year only ("expected to close by June 2027") -- treated as the
# LAST day of that month: a "by" date is an upper bound, not a point
# estimate, and end-of-month is the more conservative reading.
CLOSING_DATE_MONTH_YEAR_PATTERNS = [
    re.compile(
        rf"expected to (?:close|be completed|complete)\s+(?:on|in|by)?\s*((?:{_MONTH_NAMES})\s+\d{{4}})",
        re.IGNORECASE,
    ),
]

# Quarter + year ("expected to close in the second quarter of 2027") --
# mapped to that quarter's last calendar day.
_QUARTER_END_MONTH_DAY = {"first": (3, 31), "second": (6, 30), "third": (9, 30), "fourth": (12, 31)}
CLOSING_DATE_QUARTER_PATTERNS = [
    re.compile(
        r"expected to (?:close|be completed|complete)\s+in the "
        r"(first|second|third|fourth)\s+quarter\s+of\s+(\d{4})",
        re.IGNORECASE,
    ),
]

# Half + year ("expected to close in the first half of 2027") -- mapped
# to that half's last calendar day.
_HALF_END_MONTH_DAY = {"first": (6, 30), "second": (12, 31)}
CLOSING_DATE_HALF_PATTERNS = [
    re.compile(
        r"expected to (?:close|be completed|complete)\s+in the "
        r"(first|second)\s+half\s+of\s+(\d{4})",
        re.IGNORECASE,
    ),
]


def _parse_full_date(raw: str):
    try:
        return datetime.datetime.strptime(raw.replace(",", ""), "%B %d %Y").date()
    except ValueError:
        return None


def _parse_month_year(raw: str):
    """Parses "<Month> <Year>" and returns the LAST day of that month --
    see CLOSING_DATE_MONTH_YEAR_PATTERNS' own comment for why."""
    try:
        first_of_month = datetime.datetime.strptime(raw, "%B %Y").date()
    except ValueError:
        return None
    if first_of_month.month == 12:
        next_month = first_of_month.replace(year=first_of_month.year + 1, month=1)
    else:
        next_month = first_of_month.replace(month=first_of_month.month + 1)
    return next_month - datetime.timedelta(days=1)


def _distinct_dates(patterns: list, text: str, parser) -> set:
    """Same "collect every distinct match" discipline as
    _distinct_matches(), adapted for dates: runs every pattern, parses
    group(1) via `parser`, drops anything that fails to parse, and
    returns the set of distinct dates found."""
    found = set()
    for pattern in patterns:
        for match in pattern.finditer(text):
            parsed = parser(match.group(1))
            if parsed is not None:
                found.add(parsed)
    return found


def _distinct_period_dates(patterns: list, text: str, end_map: dict) -> set:
    """Same as _distinct_dates, for the quarter/half patterns, which
    capture TWO groups (period name, year) rather than one date string
    directly."""
    found = set()
    for pattern in patterns:
        for match in pattern.finditer(text):
            month, day = end_map.get(match.group(1).lower(), (None, None))
            if month is not None:
                found.add(datetime.date(int(match.group(2)), month, day))
    return found


def extract_expected_close(filing_text: str, filing_date: str) -> dict:
    """Conservative expected-closing-date extraction, same discipline as
    extract_deal_terms(): tries progressively less specific pattern
    families in order (full date -> month/year -> quarter -> half),
    stops at the first family that finds exactly one DISTINCT date --
    families are never mixed, since a filing that states a specific date
    shouldn't also be checked against a vaguer quarter-level phrase that
    might disagree with it. Zero matches across every family, or more
    than one distinct date within the family that DID match, both fall
    back to DEFAULT_DAYS_TO_CLOSE from filing_date -- documented, never
    silently guessed. Returns:
        {
            "expected_close_date": "YYYY-MM-DD" (always present, real
                extraction or fallback),
            "confident_close_date": bool,
            "close_date_note": str,
        }
    """
    filing_dt = pd.Timestamp(filing_date).date()
    fallback_date = filing_dt + datetime.timedelta(days=DEFAULT_DAYS_TO_CLOSE)

    for patterns, parser in (
        (CLOSING_DATE_FULL_PATTERNS, _parse_full_date),
        (CLOSING_DATE_MONTH_YEAR_PATTERNS, _parse_month_year),
    ):
        matches = _distinct_dates(patterns, filing_text, parser)
        if len(matches) == 1:
            return {"expected_close_date": matches.pop().isoformat(),
                    "confident_close_date": True, "close_date_note": ""}
        if len(matches) > 1:
            return {"expected_close_date": fallback_date.isoformat(), "confident_close_date": False,
                    "close_date_note": f"ambiguous explicit dates found: "
                                        f"{sorted(d.isoformat() for d in matches)} -- falling back "
                                        f"to the {DEFAULT_DAYS_TO_CLOSE}-day default"}

    for patterns, end_map in (
        (CLOSING_DATE_QUARTER_PATTERNS, _QUARTER_END_MONTH_DAY),
        (CLOSING_DATE_HALF_PATTERNS, _HALF_END_MONTH_DAY),
    ):
        matches = _distinct_period_dates(patterns, filing_text, end_map)
        if len(matches) == 1:
            return {"expected_close_date": matches.pop().isoformat(),
                    "confident_close_date": True, "close_date_note": ""}
        if len(matches) > 1:
            return {"expected_close_date": fallback_date.isoformat(), "confident_close_date": False,
                    "close_date_note": f"ambiguous explicit date ranges found: "
                                        f"{sorted(d.isoformat() for d in matches)} -- falling back "
                                        f"to the {DEFAULT_DAYS_TO_CLOSE}-day default"}

    return {"expected_close_date": fallback_date.isoformat(), "confident_close_date": False,
            "close_date_note": f"no explicit closing-date statement found -- using the "
                                f"{DEFAULT_DAYS_TO_CLOSE}-day SEC DERA median default"}


def _throttled_get(url: str) -> requests.Response:
    """GET with the required User-Agent and a minimum spacing enforced
    against the LAST request this module made of any kind -- a single
    shared clock, not a per-function one, since SEC's rate limit is
    per-client, not per-endpoint."""
    elapsed = time.monotonic() - _last_request_time[0]
    if elapsed < MIN_REQUEST_INTERVAL:
        time.sleep(MIN_REQUEST_INTERVAL - elapsed)
    response = requests.get(url, headers=REQUEST_HEADERS, timeout=15)
    _last_request_time[0] = time.monotonic()
    response.raise_for_status()
    return response


def _is_us_listed(ticker: str) -> bool:
    """Same convention as core/price_cache.py's _ticker_currency(): no
    exchange suffix and not an index -- means US/NASDAQ/NYSE. Deliberately
    duplicated here rather than imported, since price_cache.py's function
    does currency classification as a side effect of a different concern
    (FX conversion) and raises for tickers outside its own known set --
    behavior this module doesn't want to depend on or be broken by."""
    return "." not in ticker and not ticker.startswith("^")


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


def load_cik_mapping(force_refresh: bool = False) -> dict:
    """Returns {ticker: cik_int}. Cached with NO staleness check -- CIK
    assignments are permanent, so an existing cache file is always
    trusted as-is unless force_refresh=True. SEC's file keys tickers in
    uppercase with no exchange suffix (e.g. "AAPL", "BRK-B" for
    dual-class US tickers using a hyphen where some other sources use a
    dot) -- matched here by uppercasing the requested ticker, which
    covers the overwhelming majority of this project's US-listed names;
    a ticker genuinely absent from SEC's file (e.g. it's not a US
    SEC-reporting company at all) simply won't resolve to a CIK, which
    callers treat as "out of scope for this sleeve," not an error.
    """
    if not force_refresh:
        cached = _load_json_cache(CIK_CACHE_FILE)
        if cached is not None:
            return cached

    response = _throttled_get(CIK_LOOKUP_URL)
    raw = response.json()  # {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}, ...}

    mapping = {entry["ticker"].upper(): entry["cik_str"] for entry in raw.values()}
    _save_json_cache(mapping, CIK_CACHE_FILE)
    return mapping


def load_company_names(force_refresh: bool = False) -> dict:
    """Returns {ticker: registered_company_title}, e.g. {"AAPL": "Apple
    Inc."} -- sourced from the same company_tickers.json SEC publishes
    for load_cik_mapping, cached separately (COMPANY_NAME_CACHE_FILE)
    with the same no-staleness-check reasoning (a company's registered
    name on this file essentially never changes in a way that matters
    here). Added 2026-12-16 for _classify_deal_role, which needs a
    ticker's actual company name to match against a filing's own
    self-references -- a generic placeholder word like "the Company"
    turned out NOT to reliably mean "the filer" (see that function's own
    docstring)."""
    if not force_refresh:
        cached = _load_json_cache(COMPANY_NAME_CACHE_FILE)
        if cached is not None:
            return cached

    response = _throttled_get(CIK_LOOKUP_URL)
    raw = response.json()

    mapping = {entry["ticker"].upper(): entry["title"] for entry in raw.values()}
    _save_json_cache(mapping, COMPANY_NAME_CACHE_FILE)
    return mapping


def get_recent_filings(cik: int) -> list:
    """Returns the 'recent' filings block from a company's submissions
    JSON as a list of per-filing dicts (reshaped from SEC's parallel-array
    format into one dict per filing, which is far easier for callers to
    work with than four same-length lists indexed in lockstep). Each dict
    has at least: accessionNumber, filingDate, form, items (comma-separated
    string, e.g. "1.01,9.01", or "" if none), primaryDocument.

    SEC's 'recent' block only covers roughly the most recent ~1000
    filings per company -- fine for this module's purpose (detecting NEW
    activity going forward), not a complete historical archive."""
    url = SUBMISSIONS_URL_TEMPLATE.format(cik=cik)
    response = _throttled_get(url)
    data = response.json()
    recent = data.get("filings", {}).get("recent", {})

    fields = ["accessionNumber", "filingDate", "form", "items", "primaryDocument"]
    count = len(recent.get("accessionNumber", []))
    filings = []
    for i in range(count):
        filings.append({field: recent.get(field, [None] * count)[i] for field in fields})
    return filings


def _has_item(filing: dict, item_code: str) -> bool:
    items = filing.get("items") or ""
    return item_code in [i.strip() for i in items.split(",")]


def load_edgar_state() -> dict:
    """Returns {ticker: last_seen_accession_number}. An unreadable or
    missing state file means "nothing seen yet for any ticker" -- same
    fail-safe-by-rescanning convention as every other cache/state file
    in this project (e.g. core/fundamentals.py's cache handling): better
    to redundantly recheck a ticker than silently skip it forever."""
    return _load_json_cache(EDGAR_STATE_FILE) or {}


def save_edgar_state(state: dict) -> None:
    _save_json_cache(state, EDGAR_STATE_FILE)


def _strip_html(raw_html: str) -> str:
    """Minimal tag stripper -- 8-K primary documents are plain,
    script-free HTML, so a regex strip is sufficient and avoids adding a
    new dependency (e.g. BeautifulSoup) for what's a simple job here."""
    text = re.sub(r"<[^>]+>", " ", raw_html)
    text = re.sub(r"&nbsp;|&#160;", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def fetch_filing_text(cik: int, accession_number: str, primary_document: str) -> str:
    """Downloads one 8-K's primary document and returns it as plain text
    (HTML tags stripped). accession_number arrives from the submissions
    JSON with dashes (e.g. "0001193125-25-204224"); the Archives URL
    needs it without them."""
    accession_nodash = accession_number.replace("-", "")
    url = FILING_DOC_URL_TEMPLATE.format(
        cik_short=cik, accession_nodash=accession_nodash, document=primary_document,
    )
    response = _throttled_get(url)
    return _strip_html(response.text)


def _distinct_matches(patterns: list, text: str) -> list:
    """Runs every pattern in `patterns` against `text`, collects every
    matched numeric group (commas stripped, cast to float), and returns
    the SORTED LIST OF DISTINCT values found. Zero entries means no
    pattern matched; more than one distinct value means the patterns
    disagree (or matched unrelated numbers) -- both cases are signals
    for the caller to treat this as unparsed rather than guess which
    match is the real one."""
    values = set()
    for pattern in patterns:
        for match in pattern.finditer(text):
            try:
                values.add(round(float(match.group(1).replace(",", "")), 4))
            except (ValueError, IndexError):
                continue
    return sorted(values)


def extract_deal_terms(filing_text: str) -> dict:
    """Conservative consideration-term extraction. Returns a dict:
        {
            "consideration_type": "cash" | "stock" | "cash_and_stock" | "unparsed",
            "cash_per_share": float or None,
            "stock_exchange_ratio": float or None,
            "confident": bool,
            "note": str,
        }
    confident=True only when exactly one distinct value was found for
    each consideration component actually present -- zero matches OR
    more than one disagreeing match both produce confident=False, never
    a guess at which value is correct. NOTE: this is necessary but not
    sufficient for trustworthiness -- see _sanity_check_terms, which
    applies a second, independent check on top of this one. Callers
    should go through _sanity_check_terms, not trust this function's
    output directly."""
    cash_matches = _distinct_matches(CASH_PATTERNS, filing_text)
    stock_matches = _distinct_matches(STOCK_RATIO_PATTERNS, filing_text)

    cash_per_share = cash_matches[0] if len(cash_matches) == 1 else None
    stock_ratio = stock_matches[0] if len(stock_matches) == 1 else None

    cash_ambiguous = len(cash_matches) > 1
    stock_ambiguous = len(stock_matches) > 1

    if cash_ambiguous or stock_ambiguous:
        return {
            "consideration_type": "unparsed", "cash_per_share": None, "stock_exchange_ratio": None,
            "confident": False,
            "note": f"ambiguous: cash matches={cash_matches}, stock matches={stock_matches}",
        }

    if cash_per_share is not None and stock_ratio is not None:
        return {
            "consideration_type": "cash_and_stock", "cash_per_share": cash_per_share,
            "stock_exchange_ratio": stock_ratio, "confident": True, "note": "",
        }
    if cash_per_share is not None:
        return {
            "consideration_type": "cash", "cash_per_share": cash_per_share,
            "stock_exchange_ratio": None, "confident": True, "note": "",
        }
    if stock_ratio is not None:
        return {
            "consideration_type": "stock", "cash_per_share": None,
            "stock_exchange_ratio": stock_ratio, "confident": True, "note": "",
        }
    return {
        "consideration_type": "unparsed", "cash_per_share": None, "stock_exchange_ratio": None,
        "confident": False, "note": "no recognized consideration pattern matched",
    }


def _price_before_date(ticker: str, filing_date: str):
    """Returns the ticker's closing price, in its OWN NATIVE currency,
    on the last available trading day strictly before filing_date, or
    None if no price data covers that far back (common for very old
    filings -- callers treat None as "cannot verify," never as a pass).

    Deliberately calls core/price_cache.py's private
    _get_price_history_native(), NOT the public get_price_history() --
    the public wrapper converts everything to EUR, but the cash_per_share
    figures this is sanity-checking come from SEC filings and are always
    USD (every ticker this module handles is US-listed by definition --
    see _is_us_listed). Comparing a USD deal price against a EUR-
    converted historical price would conflate FX movement with the
    actual deal-premium check this function exists to perform."""
    try:
        filing_ts = pd.Timestamp(filing_date)
        lookback_days = (pd.Timestamp(datetime.date.today()) - filing_ts).days + PRICE_SANITY_LOOKBACK_BUFFER_DAYS
        if lookback_days <= 0:
            return None
        history = _get_price_history_native([ticker], min_lookback_days=lookback_days)
        df = history.get(ticker)
        if df is None or len(df) == 0:
            return None
        prior = df[df.index < filing_ts]
        if len(prior) == 0:
            return None
        return float(prior["Close"].iloc[-1])
    except Exception:
        return None  # network hiccup, bad ticker, whatever -- "cannot verify," not a crash


def _sanity_check_terms(ticker: str, filing_date: str, terms: dict, deal_role: str = "unknown") -> dict:
    """Takes extract_deal_terms()'s output and, for anything it marked
    confident, cross-checks the extracted number(s) against an
    independent signal before trusting it. Downgrades confident -> False
    (NEVER upgrades) if a check fails, OR if there's no price data to
    check against at all -- "can't verify" is treated the same as
    "failed," not as a pass.

    deal_role (added 2026-12-16, see _classify_deal_role): when
    deal_role == "acquirer", the cash-per-share premium check is skipped
    and treated as a fail, same as having no price data at all -- NOT
    because ticker's price can't be fetched, but because it's the wrong
    number to check against. cash_per_share here prices the TARGET's
    shares (the company ticker is acquiring), not ticker's own, so
    comparing it to ticker's own pre-announcement price is a category
    error, not a genuine plausibility check -- confirmed by a
    2026-12-16 inspection of real "unparsed" results, where HPE's
    correct $40.00/share offer for Juniper was wrongly downgraded
    against HPE's OWN $15.34 pre-announcement price (+161% "premium"),
    and PCA's correct $12.55/share offer for Boise was wrongly
    downgraded against PCA's OWN $40.66 (-69% "premium"). Both numbers
    were right; the comparison was nonsensical. This project doesn't
    track the target's own ticker/price in these cases (the target is
    often not one of this project's 587 universe names at all), so
    there's no independent check available for acquirer-side terms --
    "can't verify" applies exactly as it does when price data is simply
    missing, not a special exemption. deal_role == "target" or
    "unknown" runs the existing check unchanged.

    Why this exists: extract_deal_terms's "confident" means "exactly one
    regex match was found" -- that does NOT mean the match is correct. A
    2026-12-15 historical validation scan across this project's real
    universe found a stock_exchange_ratio of 881.5464 (WAB, 2019-02-25
    filing) that the single-match rule let through as confident; that is
    not a plausible real exchange ratio (real ones are almost always well
    under 10). This is a second, independent layer of defense on top of
    extract_deal_terms's own ambiguity check, not a replacement for it.

    A cash_and_stock deal that fails the check on EITHER component is
    downgraded as a whole, not partially trusted -- a bad match on one
    side casts reasonable doubt on the filing's overall extraction, not
    just that one number."""
    if not terms.get("confident"):
        return terms

    terms = dict(terms)
    reasons = []

    stock_ratio = terms.get("stock_exchange_ratio")
    if stock_ratio is not None and not (STOCK_RATIO_ABS_MIN <= stock_ratio <= STOCK_RATIO_ABS_MAX):
        reasons.append(f"stock_exchange_ratio {stock_ratio} outside plausible bounds "
                        f"[{STOCK_RATIO_ABS_MIN}, {STOCK_RATIO_ABS_MAX}]")

    cash_per_share = terms.get("cash_per_share")
    if cash_per_share is not None:
        if deal_role == "acquirer":
            reasons.append("deal_role=acquirer -- cash_per_share prices the TARGET's shares, not "
                            "ticker's own, so ticker's pre-announcement price isn't a valid baseline "
                            "and this project has no independent check available for the target side")
        else:
            pre_price = _price_before_date(ticker, filing_date)
            if pre_price is None:
                reasons.append("no pre-announcement price data available to sanity-check cash_per_share")
            else:
                premium = (cash_per_share / pre_price) - 1.0
                if not (CASH_PREMIUM_MIN <= premium <= CASH_PREMIUM_MAX):
                    reasons.append(f"cash_per_share {cash_per_share} implies a {premium:+.0%} premium "
                                    f"over the pre-announcement price {pre_price:.2f}, outside plausible "
                                    f"bounds [{CASH_PREMIUM_MIN:+.0%}, {CASH_PREMIUM_MAX:+.0%}]")

    if reasons:
        terms["confident"] = False
        terms["consideration_type"] = "unparsed"
        terms["note"] = "failed sanity check: " + "; ".join(reasons)

    return terms


def _snippet_around_phrase(text: str, phrase: str, window: int = 250) -> str:
    """Returns `window` characters of context on each side of the first
    occurrence of `phrase` in `text` (case-insensitive) -- kept on every
    detected deal, confidently parsed or not, so an unparsed result
    carries the actual real-world phrasing that defeated the regex,
    rather than a silent skip with no trace. Returns "" if the phrase
    isn't found (shouldn't happen here, since callers only call this
    after already confirming the phrase is present)."""
    lower_text = text.lower()
    idx = lower_text.find(phrase.lower())
    if idx == -1:
        return ""
    start = max(0, idx - window)
    end = min(len(text), idx + len(phrase) + window)
    return text[start:end]


def _find_followup_filings(filings: list, after_date: str, forms: tuple = FOLLOWUP_FORMS) -> list:
    """Returns every filing in `filings` (the FULL recent-filings list for
    this ticker, not just newly-seen ones -- a follow-up proxy/tender doc
    can land well after the 8-K was first processed) whose form is in
    `forms` and whose filingDate is strictly after `after_date` (the
    original 8-K's filing date). Sorted OLDEST-first, so callers try the
    earliest follow-up first (e.g. the original SC 14D9 before a later,
    purely-procedural amendment would have appeared, had amendments been
    included) -- there can legitimately be more than one (DEFM14A often
    files alongside or near SC 14D9 for some deal structures)."""
    matches = [f for f in filings if f["form"] in forms and f["filingDate"] > after_date]
    return sorted(matches, key=lambda f: f["filingDate"])


def _recover_terms_from_followups(ticker: str, cik: int, filings: list, filing_date: str,
                                   deal_role: str = "unknown") -> dict:
    """Tries each follow-up filing (DEFM14A / SC 14D9 / SC TO-T) found
    after `filing_date` in turn, stopping at the first one whose text
    yields confident, sanity-checked terms. Returns a terms dict with an
    extra "terms_source" key naming the filing that supplied it, or None
    if no follow-up filing exists yet or none of them parsed confidently
    (caller keeps whatever the original 8-K attempt produced either way).
    deal_role is passed straight through to _sanity_check_terms -- an
    acquirer-side deal can't be confirmed confident from ANY document,
    since the problem is which price to check against, not which
    document states the number (see _sanity_check_terms's docstring)."""
    for followup in _find_followup_filings(filings, filing_date):
        try:
            followup_text = fetch_filing_text(cik, followup["accessionNumber"], followup["primaryDocument"])
        except requests.RequestException as e:
            print(f"  Skipping {ticker} follow-up filing {followup['accessionNumber']} "
                  f"({followup['form']}): fetch failed ({e})")
            continue
        followup_terms = extract_deal_terms(followup_text)
        # Sanity-check against the ORIGINAL 8-K's filing date, not this
        # follow-up document's own (later) date -- the pre-announcement
        # price reference point doesn't move just because a later filing
        # is the one that happened to state the terms clearly.
        followup_terms = _sanity_check_terms(ticker, filing_date, followup_terms, deal_role=deal_role)
        if followup_terms.get("confident"):
            followup_terms["terms_source"] = f"{followup['form']} filed {followup['filingDate']}"
            return followup_terms
    return None


# ---------------------------------------------------------------------
# LLM-assisted extraction fallback (added 2026-12-16)
# ---------------------------------------------------------------------
#
# Per the project's own instruction, this is a FALLBACK, built only
# after the free regex pipeline was pushed through three real bug
# classes (see claude/profile-4-event-driven-research.md's "deal-role
# classification" engineering log) and still topped out at ~2 confident,
# actionable deals out of 518 detected merger 8-Ks in a full-universe
# validation scan. It's a complementary signal, not a replacement: the
# regex path costs nothing and runs first; this only runs when the regex
# path (plus follow-up-filing recovery) couldn't resolve a filing.
#
# Token-cost discipline, since this can in principle run once per
# unparsed filing across a ~500-ticker universe:
#   - a bounded ~4,000-character snippet is sent, not the full fetched
#     filing text (which commonly runs tens of thousands of characters
#     of mostly-irrelevant cover-page/signature boilerplate) -- this is
#     the dominant lever, since input tokens are what cost real money
#     here, not the small fixed-shape JSON output;
#   - max_tokens is capped at 400 -- the output is one small JSON object,
#     nothing more is ever needed;
#   - the model defaults to a cheap/fast tier (see LLM_EXTRACTION_MODEL's
#     own comment), deliberately different from the heavier model
#     profiles/profile_2/strategy.py and profiles/profile_3/reflection.py
#     use for their own much-lower-volume (per-cycle, not per-filing)
#     LLM calls;
#   - should_attempt_llm_extraction() gates this to only the filings
#     that could plausibly matter (not already confident, not already a
#     known acquirer-side deal -- see that function's own docstring);
#   - scan_universe_for_new_deals() additionally enforces a hard cap
#     (max_llm_calls) on the whole scan, as a safety valve independent
#     of the per-filing gating above -- if a regex regression ever made
#     every filing look unconfident, the gating alone wouldn't stop a
#     full-universe scan from spending tokens on all ~500 of them.
#
# Mirrors the persona-loading / Anthropic API-call pattern already
# established in profiles/profile_3/reflection.py
# (call_sanity_check_llm): client=None constructs a real
# anthropic.Anthropic() client lazily (so tests can inject a fake one
# instead), and ANY failure (missing API key, network error, malformed
# response) comes back as confident=False with an explanatory note --
# never raises, and never silently reads as "nothing found."

LLM_EXTRACTION_MODEL = "claude-haiku-5-5"  # cheapest/fastest current tier -- confirmed
                                            # available on this account via
                                            # anthropic.Anthropic().models.list() on
                                            # 2026-12-16 (the earlier guess, "claude-haiku-5",
                                            # was NOT a real model id -- it 404'd cleanly on
                                            # every call during the 10%-sample dry run, which
                                            # is exactly why that run came back with 0 LLM-
                                            # assisted confident results despite 32 attempts).
                                            # Deliberately NOT "claude-sonnet-5" (what
                                            # profiles/profile_2 and
                                            # profiles/profile_3/reflection.py use), since
                                            # this call can run per-filing across the whole
                                            # universe rather than once per trading cycle --
                                            # re-run `python -c "import anthropic; c =
                                            # anthropic.Anthropic(); print([m.id for m in
                                            # c.models.list(limit=50)])"` if this ever 404s
                                            # again (e.g. the account's model lineup changes)
                                            # and swap in whatever the cheapest current id is.
LLM_EXTRACTION_MAX_TOKENS = 400  # the output is one small, fixed-shape JSON object
LLM_EXTRACTION_SNIPPET_CHARS = 4000  # bounds INPUT tokens -- see this section's own
                                      # comment above for why that's the real cost lever
MAX_LLM_CALLS_PER_SCAN = 50  # hard safety cap, independent of should_attempt_llm_
                              # extraction()'s per-filing gating -- see this section's
                              # own comment above

LLM_EXTRACTION_SYSTEM_PROMPT = (
    "You extract structured merger-deal facts from a snippet of an SEC "
    "Form 8-K's Item 1.01 section. Respond with ONLY a single JSON "
    "object and nothing else -- no markdown code fence, no explanation "
    "-- matching exactly this shape:\n"
    '{"deal_role": "target" | "acquirer" | "unknown", '
    '"consideration_type": "cash" | "stock" | "cash_and_stock" | "unknown", '
    '"cash_per_share": <number or null>, '
    '"stock_exchange_ratio": <number or null>, '
    '"expected_close_date": "<YYYY-MM-DD> or null", '
    '"confidence": "high" | "low"}\n\n'
    "deal_role is from the perspective of the ticker you are given, not "
    "either company generically: \"target\" means that ticker's own "
    "shares are being cancelled, converted, or otherwise acquired in "
    "this transaction; \"acquirer\" means that ticker (or its "
    "subsidiary) is the one doing the acquiring and its own public "
    "shares are unaffected by this merger; \"unknown\" if the excerpt "
    "doesn't make this clear. cash_per_share and stock_exchange_ratio "
    "describe what the TARGET's shareholders receive per share -- leave "
    "both null if consideration_type is \"unknown\" or if the given "
    "ticker is the acquirer (that ticker's own shareholders aren't "
    "receiving merger consideration in that case). Set confidence to "
    "\"low\" whenever you are genuinely unsure about ANY field, rather "
    "than guessing -- a wrong \"high\" is worse than an honest \"low\" "
    "or a null field here."
)


def _build_llm_extraction_snippet(filing_text: str, max_chars: int = LLM_EXTRACTION_SNIPPET_CHARS) -> str:
    """Bounds the LLM extraction call's INPUT size -- the dominant cost
    driver for a call that can run per-filing across the whole universe,
    far more than the small fixed-shape JSON output. Starts a little
    before the filing's first "Agreement and Plan of Merger" mention
    (the deal-specific prose -- entity definitions, consideration terms,
    expected timing -- is reliably clustered within a few thousand
    characters of this phrase in a standard Item 1.01 8-K) rather than
    sending the whole fetched filing text, which commonly runs tens of
    thousands of characters and is mostly generic cover-page/exhibit-
    list/signature boilerplate irrelevant to extraction."""
    lower = filing_text.lower()
    idx = lower.find(MERGER_AGREEMENT_PHRASE)
    start = max(0, idx - 200) if idx != -1 else 0
    return filing_text[start:start + max_chars]


def _build_llm_extraction_user_prompt(snippet: str, ticker: str, company_title: str) -> str:
    return (
        f"Ticker: {ticker}\n"
        f"Company name (per SEC): {company_title or 'unknown'}\n\n"
        f"Filing excerpt:\n{snippet}"
    )


def _parse_llm_extraction_response(raw_text: str):
    """Best-effort JSON parse of the model's response. Returns None
    (never a guessed/default dict) on any parse failure or missing
    field, so a malformed response is visibly distinguishable from a
    genuine low-confidence extraction -- callers must treat None the
    same as an outright API failure, never as "nothing found."""
    text = raw_text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[1] if "\n" in text else text
        text = text.rsplit("```", 1)[0] if "```" in text else text
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    required = {"deal_role", "consideration_type", "cash_per_share",
                "stock_exchange_ratio", "expected_close_date", "confidence"}
    if not isinstance(data, dict) or not required.issubset(data.keys()):
        return None
    return data


def extract_deal_terms_via_llm(filing_text: str, ticker: str, company_title: str = "",
                                client=None, model: str = LLM_EXTRACTION_MODEL,
                                max_tokens: int = LLM_EXTRACTION_MAX_TOKENS) -> dict:
    """LLM-assisted fallback extraction for one filing. See this
    section's own module-level comment for the token-cost discipline and
    the reasoning behind building this at all.

    Returns a dict shaped like extract_deal_terms()'s return value plus
    a deal_role key, so callers can merge it into a deal record the same
    way: {"deal_role", "consideration_type", "cash_per_share",
    "stock_exchange_ratio", "expected_close_date", "confident",
    "terms_source": "llm_assisted", "note"}.

    IMPORTANT asymmetry versus the regex path, worth reading before
    trusting this output in position sizing: confident here is derived
    directly from the model's own self-reported "confidence" field, with
    NO independent cross-check -- there is currently no equally cheap,
    equally mechanical way to verify an LLM's extracted terms the way
    _sanity_check_terms() verifies a regex match against an independent
    price series. An LLM-reported "high" confidence is strictly weaker
    evidence than a regex match that also passed that independent
    price-sanity check. Any position-sizing logic built on top of this
    module should weight llm_assisted terms accordingly, not treat them
    as interchangeable with regex-confirmed terms just because both set
    confident=True.

    Never raises: any failure (missing API key, client construction
    error, network/API error, malformed response) comes back as
    confident=False with an explanatory note in "note" -- matching the
    "a failure is never a silent pass" convention
    profiles/profile_3/reflection.py already established for this
    project's other LLM integration."""
    failure = {
        "deal_role": "unknown", "consideration_type": "unknown",
        "cash_per_share": None, "stock_exchange_ratio": None,
        "expected_close_date": None, "confident": False,
        "terms_source": "llm_assisted", "note": "",
    }

    if client is None:
        try:
            import anthropic
            client = anthropic.Anthropic()
        except Exception as e:
            failure["note"] = f"could not initialize Anthropic client: {e}"
            return failure

    snippet = _build_llm_extraction_snippet(filing_text)
    try:
        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=LLM_EXTRACTION_SYSTEM_PROMPT,
            messages=[{"role": "user",
                       "content": _build_llm_extraction_user_prompt(snippet, ticker, company_title)}],
        )
        text_block = next((b for b in response.content if getattr(b, "type", None) == "text"), None)
        if text_block is None:
            raise ValueError("no text block in response content (got only thinking/other block types)")
        raw_text = text_block.text
    except Exception as e:
        failure["note"] = f"LLM extraction API call failed: {e}"
        return failure

    parsed = _parse_llm_extraction_response(raw_text)
    if parsed is None:
        failure["note"] = "LLM response was not valid JSON in the expected shape"
        return failure

    confidence = parsed.get("confidence")
    return {
        "deal_role": parsed.get("deal_role") or "unknown",
        "consideration_type": parsed.get("consideration_type") or "unknown",
        "cash_per_share": parsed.get("cash_per_share"),
        "stock_exchange_ratio": parsed.get("stock_exchange_ratio"),
        "expected_close_date": parsed.get("expected_close_date"),
        "confident": confidence == "high",
        "terms_source": "llm_assisted",
        "note": "" if confidence == "high" else "LLM self-reported low confidence",
    }


def should_attempt_llm_extraction(deal_role: str, terms: dict) -> bool:
    """Gate function: only spend LLM tokens on a filing the regex
    pipeline genuinely couldn't resolve AND that could plausibly be
    actionable for this sleeve. An already-confident regex result needs
    no second opinion (spending tokens would just re-derive something
    already known); a filing the regex path already confidently
    classified as acquirer-side is structurally out of scope for this
    sleeve regardless of how well its terms could be parsed (see
    _sanity_check_terms's own acquirer-role note), so there's no point
    spending tokens there either. "unknown"-role filings ARE attempted,
    since the LLM extraction call also classifies deal_role itself and
    may resolve what the regex classifier couldn't."""
    if terms.get("confident"):
        return False
    return deal_role in ("target", "unknown")


def scan_ticker_for_new_merger_filings(ticker: str, cik: int, state: dict, company_title: str = "",
                                        use_llm_fallback: bool = True, llm_client=None,
                                        llm_calls_remaining: list = None) -> tuple:
    """Checks one ticker's recent 8-K filings for NEW ones (since the
    last accession number recorded in `state`) that carry Item 1.01 AND
    whose text contains "Agreement and Plan of Merger" -- the two-part
    filter that distinguishes an actual merger agreement from the many
    other kinds of material definitive agreements Item 1.01 also covers
    (supply contracts, credit agreements, etc.).

    company_title (ticker's registered SEC company name, from
    load_company_names) is passed straight through to
    _classify_deal_role -- without it, deal_role is always "unknown"
    (see that function's own docstring for why this project stopped
    trusting a generic placeholder word instead).

    use_llm_fallback, llm_client, llm_calls_remaining: see the
    "LLM-assisted extraction fallback" section's module-level comment
    above should_attempt_llm_extraction. llm_calls_remaining is a
    single-element list used as a mutable shared counter across tickers
    within one scan_universe_for_new_deals() call (so the
    MAX_LLM_CALLS_PER_SCAN cap applies scan-wide, not per-ticker) --
    pass None to disable the cap entirely for a single-ticker call made
    outside that context (e.g. ad hoc testing).

    Returns (new_deals: list of dicts, updated_state: dict). Each deal
    dict has: ticker, cik, accession_number, filing_date, primary_document,
    deal_role (see _classify_deal_role), context_snippet, terms_source
    (see _recover_terms_from_followups and extract_deal_terms_via_llm),
    plus everything extract_deal_terms()/_sanity_check_terms() return.
    updated_state is NOT saved to disk
    here -- caller persists via save_edgar_state(), same explicit-
    persistence convention as every other state file in this project
    (e.g. profiles/profile_3/sizing.py's regime state)."""
    state = dict(state)
    last_seen = state.get(ticker)

    filings = get_recent_filings(cik)
    # Filings come back newest-first; stop once we reach the last one
    # already processed, rather than rescanning the full ~1000-filing
    # history every cycle.
    new_filings = []
    for filing in filings:
        if filing["accessionNumber"] == last_seen:
            break
        new_filings.append(filing)

    if new_filings:
        state[ticker] = filings[0]["accessionNumber"]  # newest overall, not just newest 8-K

    new_deals = []
    for filing in new_filings:
        if filing["form"] != "8-K" or not _has_item(filing, "1.01"):
            continue
        try:
            text = fetch_filing_text(cik, filing["accessionNumber"], filing["primaryDocument"])
        except requests.RequestException as e:
            print(f"  Skipping {ticker} filing {filing['accessionNumber']}: fetch failed ({e})")
            continue
        if MERGER_AGREEMENT_PHRASE not in text.lower():
            continue  # Item 1.01 fired, but for some other kind of agreement -- not a merger

        deal_role = _classify_deal_role(text, ticker, company_title)
        terms = extract_deal_terms(text)
        terms = _sanity_check_terms(ticker, filing["filingDate"], terms, deal_role=deal_role)
        terms.setdefault("terms_source", "8-K (initial announcement)")
        if not terms.get("confident") and deal_role != "acquirer":
            # Skipped entirely for a known acquirer-side deal: no follow-up
            # document can make this confident either, since the problem
            # is which price to check against, not which document states
            # the number (see _sanity_check_terms) -- so there's no point
            # spending the extra fetches.
            recovered = _recover_terms_from_followups(ticker, cik, filings, filing["filingDate"],
                                                        deal_role=deal_role)
            if recovered is not None:
                terms = recovered

        if (use_llm_fallback and should_attempt_llm_extraction(deal_role, terms)
                and (llm_calls_remaining is None or llm_calls_remaining[0] > 0)):
            if llm_calls_remaining is not None:
                llm_calls_remaining[0] -= 1
            llm_result = extract_deal_terms_via_llm(text, ticker, company_title, client=llm_client)
            if llm_result.get("confident"):
                # Trust the LLM's own deal_role too -- the regex path's
                # was either "unknown" (nothing to prefer over it) or
                # already "target" (should_attempt_llm_extraction never
                # reaches here for a regex-confirmed "acquirer", so this
                # never silently overrides that case).
                deal_role = llm_result["deal_role"]
                terms = llm_result
            else:
                # Keep the regex path's (unconfident) terms as the
                # recorded attempt, but note that an LLM pass was also
                # tried and still came back unconfident -- worth keeping
                # visible for later tuning (e.g. is the snippet window
                # too small for some deals) rather than silently
                # discarding this information.
                terms = dict(terms)
                terms["llm_extraction_attempted"] = True
                terms["llm_extraction_note"] = llm_result.get("note", "")

        close_info = extract_expected_close(text, filing["filingDate"])
        new_deals.append({
            "ticker": ticker, "cik": cik,
            "accession_number": filing["accessionNumber"],
            "filing_date": filing["filingDate"],
            "primary_document": filing["primaryDocument"],
            "deal_role": deal_role,
            "context_snippet": _snippet_around_phrase(text, MERGER_AGREEMENT_PHRASE),
            **terms,
            **close_info,
        })

    return new_deals, state


def scan_universe_for_new_deals(us_tickers: list, cik_mapping: dict = None, state: dict = None,
                                 name_mapping: dict = None, use_llm_fallback: bool = True,
                                 llm_client=None, max_llm_calls: int = MAX_LLM_CALLS_PER_SCAN) -> tuple:
    """Main entry point: scans every given US-listed ticker for newly
    detected merger agreements. Returns (new_deals: list, updated_state:
    dict) -- caller is responsible for persisting updated_state via
    save_edgar_state() and for deciding what to do with new_deals
    (positions are a sizing/runner concern, not this module's).

    name_mapping ({ticker: company_title}, from load_company_names) is
    threaded through to scan_ticker_for_new_merger_filings for deal-role
    classification. A ticker missing from it just gets deal_role
    "unknown" for that one ticker (_classify_deal_role's own
    conservative default), not an error.

    use_llm_fallback: set False to disable the LLM-assisted extraction
    fallback entirely for this scan (e.g. a dry run, or a cost-conscious
    pass) -- the scan still runs the free regex pipeline exactly as
    before, it just never spends tokens on what it can't resolve.

    max_llm_calls: hard cap on LLM extraction calls for this ENTIRE
    scan (shared across all tickers, not per-ticker) -- a safety valve
    independent of should_attempt_llm_extraction()'s per-filing gating,
    in case a regex regression ever made far more filings look
    unconfident than expected. Defaults to MAX_LLM_CALLS_PER_SCAN; pass
    a larger value deliberately if a given scan is known to need more
    (e.g. after a long gap between scans leaves many unparsed filings
    queued up).

    A ticker absent from the CIK mapping (not an SEC-reporting company,
    or a mismatch between this project's ticker spelling and SEC's) is
    silently skipped -- printed once per scan, not treated as an error,
    since "out of scope for this sleeve" is an expected, not exceptional,
    outcome for some fraction of tickers."""
    cik_mapping = cik_mapping if cik_mapping is not None else load_cik_mapping()
    name_mapping = name_mapping if name_mapping is not None else load_company_names()
    state = dict(state) if state is not None else load_edgar_state()
    llm_calls_remaining = [max_llm_calls]

    all_new_deals = []
    unmapped = []
    for ticker in us_tickers:
        cik = cik_mapping.get(ticker.upper())
        if cik is None:
            unmapped.append(ticker)
            continue
        company_title = name_mapping.get(ticker.upper(), "")
        deals, state = scan_ticker_for_new_merger_filings(
            ticker, cik, state, company_title=company_title,
            use_llm_fallback=use_llm_fallback, llm_client=llm_client,
            llm_calls_remaining=llm_calls_remaining,
        )
        all_new_deals.extend(deals)

    if unmapped:
        print(f"  {len(unmapped)} ticker(s) not found in SEC's CIK mapping "
              f"(not SEC-reporting, or a ticker-spelling mismatch): {unmapped}")
    if use_llm_fallback and llm_calls_remaining[0] <= 0:
        print(f"  LLM extraction call cap ({max_llm_calls}) reached this scan -- "
              f"some unconfident filings may not have gotten an LLM-assisted attempt.")

    return all_new_deals, state


def run_historical_backfill_scan(us_tickers: list, cik_mapping: dict = None, name_mapping: dict = None,
                                  use_llm_fallback: bool = True, llm_client=None,
                                  max_llm_calls: int = MAX_LLM_CALLS_PER_SCAN,
                                  save_state_fn=save_edgar_state) -> list:
    """Deliberate, named one-off backfill: scans each given ticker's
    ENTIRE filing history (via scan_universe_for_new_deals(state={}),
    same mechanism a from-scratch state dict always triggers) rather
    than only filings since the last incremental scan -- then PERSISTS
    the resulting state via save_state_fn (save_edgar_state by default),
    so the next ordinary incremental scan_universe_for_new_deals() call
    (using load_edgar_state() as usual) doesn't rescan or duplicate
    anything this backfill already covered.

    Why this exists as its own function rather than "just pass state={}"
    tribal knowledge: a 2026-12-16 validation run (10% ticker sample --
    see claude/profile-4-event-driven-research.md) that used state={}
    this way turned up a deal that was NOT just historical validation
    fodder -- Norfolk Southern/Union Pacific (announced 2025) -- which
    was confirmed, via a live web search at the time, to still be
    pending Surface Transportation Board review, i.e. a genuinely
    still-open merger-arb opportunity that predates this project's
    state-tracking ever starting. Since the runner/live-scan wiring
    doesn't exist yet (see this module's own engineering-log entries),
    nothing has ever incrementally tracked state for this universe, so
    EVERY currently-open deal announced before this function is first
    run is exactly this kind of blind spot. A one-time full-history
    backfill, with its resulting state actually saved, is the only way
    to close that gap -- and it's worth re-running occasionally as a
    deliberate "did we miss anything from before we were watching"
    check, NOT relied on as the normal way this module runs day to day.
    Every call after the first real backfill should be an ordinary
    incremental scan_universe_for_new_deals() using load_edgar_state(),
    which is far cheaper (only genuinely new filings get fetched/scanned/
    sent to the LLM) and is what actually keeps the universe watched
    going forward.

    save_state_fn is injectable (defaults to the real save_edgar_state)
    specifically so tests can verify this function persists state
    without touching the real cache file on disk.

    Returns the list of deals found (same shape as
    scan_universe_for_new_deals()'s first return value) -- callers
    still decide what to do with them, same as any other scan. A deal
    surfacing here that's still open should be reviewed like any other
    newly-detected deal before it factors into sizing; this function
    changes nothing about that downstream discipline, it only changes
    how far back the scan looks and makes sure the result isn't
    silently rescanned forever after."""
    cik_mapping = cik_mapping if cik_mapping is not None else load_cik_mapping()
    name_mapping = name_mapping if name_mapping is not None else load_company_names()
    deals, state = scan_universe_for_new_deals(
        us_tickers, cik_mapping=cik_mapping, state={}, name_mapping=name_mapping,
        use_llm_fallback=use_llm_fallback, llm_client=llm_client, max_llm_calls=max_llm_calls,
    )
    save_state_fn(state)
    return deals


if __name__ == "__main__":
    print("This module has no standalone entry point of its own -- "
          "run its checks via: python -m tests.test_edgar_feed")