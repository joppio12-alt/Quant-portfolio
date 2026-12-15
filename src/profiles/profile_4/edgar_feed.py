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
EDGAR_STATE_FILE = CACHE_DIR / "edgar_state.json"
DEALS_STATE_FILE = CACHE_DIR / "detected_deals.json"

MERGER_AGREEMENT_PHRASE = "agreement and plan of merger"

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


def _sanity_check_terms(ticker: str, filing_date: str, terms: dict) -> dict:
    """Takes extract_deal_terms()'s output and, for anything it marked
    confident, cross-checks the extracted number(s) against an
    independent signal before trusting it. Downgrades confident -> False
    (NEVER upgrades) if a check fails, OR if there's no price data to
    check against at all -- "can't verify" is treated the same as
    "failed," not as a pass.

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


def scan_ticker_for_new_merger_filings(ticker: str, cik: int, state: dict) -> tuple:
    """Checks one ticker's recent 8-K filings for NEW ones (since the
    last accession number recorded in `state`) that carry Item 1.01 AND
    whose text contains "Agreement and Plan of Merger" -- the two-part
    filter that distinguishes an actual merger agreement from the many
    other kinds of material definitive agreements Item 1.01 also covers
    (supply contracts, credit agreements, etc.).

    Returns (new_deals: list of dicts, updated_state: dict). Each deal
    dict has: ticker, cik, accession_number, filing_date, primary_document,
    context_snippet, plus everything extract_deal_terms()/
    _sanity_check_terms() return. updated_state is NOT saved to disk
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

        terms = extract_deal_terms(text)
        terms = _sanity_check_terms(ticker, filing["filingDate"], terms)
        new_deals.append({
            "ticker": ticker, "cik": cik,
            "accession_number": filing["accessionNumber"],
            "filing_date": filing["filingDate"],
            "primary_document": filing["primaryDocument"],
            "context_snippet": _snippet_around_phrase(text, MERGER_AGREEMENT_PHRASE),
            **terms,
        })

    return new_deals, state


def scan_universe_for_new_deals(us_tickers: list, cik_mapping: dict = None, state: dict = None) -> tuple:
    """Main entry point: scans every given US-listed ticker for newly
    detected merger agreements. Returns (new_deals: list, updated_state:
    dict) -- caller is responsible for persisting updated_state via
    save_edgar_state() and for deciding what to do with new_deals
    (positions are a sizing/runner concern, not this module's).

    A ticker absent from the CIK mapping (not an SEC-reporting company,
    or a mismatch between this project's ticker spelling and SEC's) is
    silently skipped -- printed once per scan, not treated as an error,
    since "out of scope for this sleeve" is an expected, not exceptional,
    outcome for some fraction of tickers."""
    cik_mapping = cik_mapping if cik_mapping is not None else load_cik_mapping()
    state = dict(state) if state is not None else load_edgar_state()

    all_new_deals = []
    unmapped = []
    for ticker in us_tickers:
        cik = cik_mapping.get(ticker.upper())
        if cik is None:
            unmapped.append(ticker)
            continue
        deals, state = scan_ticker_for_new_merger_filings(ticker, cik, state)
        all_new_deals.extend(deals)

    if unmapped:
        print(f"  {len(unmapped)} ticker(s) not found in SEC's CIK mapping "
              f"(not SEC-reporting, or a ticker-spelling mismatch): {unmapped}")

    return all_new_deals, state


if __name__ == "__main__":
    print("This module has no standalone entry point of its own -- "
          "run its checks via: python -m tests.test_edgar_feed")