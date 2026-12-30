"""
explore_macro_classifier.py -- third exploration script for the Profile 4
macro/geopolitical sleeve, still NOT part of the production module.

Takes a (country, day) pair that already cleared the hybrid relevance
gate in _explore_gdelt_spikes.py (a statistically-flagged spike AND a
home market directly entangled in it) and makes the one judgment call
this whole sleeve's premise depends on: is this a genuinely material,
tradeable development, and if so, which sectors look exposed and in
which direction? This is deliberately the ONLY step in this sleeve that
needs an LLM -- the detection/gating pipeline upstream is pure arithmetic
over structured GDELT fields.

ARTICLE-TEXT INPUT: GDELT gives a SOURCEURL per event, not the article
body, so this module fetches each sample URL directly. Real-data
validation (2026-12-28 Cuba strike, 6 real URLs, via a one-off
diagnostic script) found two things worth handling explicitly rather than
discovering live in production:
  1. A naive tag-only HTML strip (edgar_feed._strip_html's approach --
     fine for SEC filings, which have no <script>/<style> content) leaves
     JSON-LD, gtag() calls, and raw CSS as plain-text noise ahead of the
     real article body on news pages. Fixed here (_strip_html below) by
     removing <script>/<style>/comment BLOCKS before the generic tag
     strip -- confirmed on the real data to surface real headline+body
     text, usually within the first few hundred characters. Nav-bar/menu
     boilerplate still survives (this is a regex strip, not a readability
     parser) -- accepted as noise the model can read past, not solved
     here.
  2. Not every URL is fetchable: 2 of 6 real URLs in the same test
     returned HTTP 403 (bot-blocking). Handled by skipping that URL and
     building the classifier's snippet from whichever subset of sample
     URLs DID fetch -- never a crash, never silently treated as "zero
     coverage" as long as at least one URL succeeds.

TRUST DISCIPLINE: same lesson as spinoff_feed.py's LLM-fallback trust
bug (a self-reported "confident: True" with a null/missing concrete field
was trusted blindly, until real data showed the model violating its own
prompt instructions). Here, a "confidence": "high" response that also
claims "material": true but gives an empty summary/sectors/direction is
NOT trusted as confident -- see _parse_classifier_response's docstring.

Usage (from src/):
    python -m profiles.profile_4._explore_macro_classifier --day 2026-12-28 --country CU
"""

import argparse
import json
import re
from datetime import datetime

import requests

from profiles.profile_4._explore_gdelt_spikes import (
    CONFLICT_ROOT_CODES,
    IDX,
    _fetch_daily_file,
)

LLM_EXTRACTION_MODEL = "claude-haiku-5-5"  # same cheap/fast tier as edgar_feed.py /
                                            # spinoff_feed.py's LLM fallback -- confirmed
                                            # a real, available model id on this account.
LLM_EXTRACTION_MAX_TOKENS = 2000  # a real run against the Dec-28-2026 Cuba strike
                                    # (500 tokens) came back with ONLY a thinking/other
                                    # block and no text block at all -- the model
                                    # apparently spent its whole budget on internal
                                    # reasoning for this more open-ended judgment task
                                    # (materiality assessment, unlike edgar_feed's/
                                    # spinoff_feed's structured-extraction calls, which
                                    # never hit this at 400), leaving nothing for the
                                    # actual JSON output. Raised well above what the
                                    # fixed-shape JSON output alone would ever need, to
                                    # leave headroom for whatever reasoning the model
                                    # does first -- not yet confirmed this is the full
                                    # fix (see classify_macro_materiality's handling of
                                    # a thinking-only response either way, which now
                                    # reports it distinctly rather than a generic
                                    # "no text block" message, so a second budget-
                                    # exhaustion failure would be identifiable).
CLASSIFIER_SNIPPET_MAX_CHARS = 4000  # total across all articles combined -- same
                                       # input-size cost discipline as
                                       # edgar_feed.LLM_EXTRACTION_SNIPPET_CHARS.
CLASSIFIER_PER_ARTICLE_MAX_CHARS = 1200  # bounds any single article from eating the
                                           # whole budget -- several shorter excerpts
                                           # covering different sources are more useful
                                           # than one long one.


def _strip_html(raw_html: str) -> str:
    """Strips <script>/<style>/comment BLOCKS (tag and content together)
    before the generic tag strip -- see module docstring for why
    edgar_feed._strip_html's tag-only approach fails on real news HTML
    (confirmed via a real fetch of 6 Dec-28-2026 Cuba-strike article
    URLs: every one of 4 fetchable pages came back with JSON-LD/JS/CSS as
    its first several hundred characters under the naive approach, with
    the real article text buried further in). Still a regex strip, not a
    real HTML parser -- nav bars and menu boilerplate survive, accepted
    as tolerable noise."""
    text = re.sub(r"<script[^>]*>.*?</script>", " ", raw_html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;|&#160;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&#8217;|&rsquo;", "'", text)
    text = re.sub(r"&#8220;|&#8221;|&ldquo;|&rdquo;", '"', text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _fetch_article_text(url: str, timeout: int = 15):
    """Returns stripped article text, or None on ANY failure (timeout,
    connection error, non-200 status, bad content) -- never raises.
    Confirmed via real data that some sources (e.g. bignewsnetwork.com)
    return HTTP 403 even with a browser-like User-Agent; this is treated
    as an ordinary, expected failure mode, not an error worth crashing
    over."""
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
    except Exception:
        return None
    if resp.status_code != 200:
        return None
    try:
        return _strip_html(resp.text)
    except Exception:
        return None


def build_classifier_snippet(urls: list, max_total_chars: int = CLASSIFIER_SNIPPET_MAX_CHARS,
                              per_article_chars: int = CLASSIFIER_PER_ARTICLE_MAX_CHARS) -> tuple:
    """Fetches each URL in order, stops once the combined snippet hits
    max_total_chars or the URL list is exhausted. Returns (snippet_text,
    urls_used: list, urls_failed: list) -- urls_used/urls_failed let the
    caller report real fetch coverage (e.g. "3 of 6 sources used") rather
    than silently proceeding on a partial, possibly thin, sample."""
    parts = []
    used, failed = [], []
    total = 0
    for url in urls:
        if total >= max_total_chars:
            break
        text = _fetch_article_text(url)
        if text is None:
            failed.append(url)
            continue
        excerpt = text[:per_article_chars]
        parts.append(f"--- Source: {url} ---\n{excerpt}")
        used.append(url)
        total += len(excerpt)
    return "\n\n".join(parts), used, failed


MACRO_CLASSIFIER_SYSTEM_PROMPT = (
    "You judge whether a cluster of real news coverage about a conflict- "
    "or violence-coded geopolitical event represents a genuinely "
    "material, not-yet-fully-priced development for equity markets, or "
    "routine/already-priced noise that merely LOOKS statistically unusual "
    "in event-volume terms. Respond with ONLY a single JSON object and "
    "nothing else -- no markdown code fence, no explanation -- matching "
    "exactly this shape:\n"
    '{"material": true | false, '
    '"direction": "risk_off" | "risk_on" | "sector_specific" | "unclear", '
    '"affected_sectors": ["<sector name>", ...], '
    '"one_line_summary": "<string>", '
    '"confidence": "high" | "low"}\n\n'
    "material=true means this looks like a genuine shock worth a human "
    "(or a downstream exposure-sizing step) acting on -- not every "
    "statistically-unusual headline cluster clears this bar; routine "
    "diplomatic statements, a previously-known escalation simply being "
    "restated across many outlets, or purely symbolic protest coverage "
    "should be material=false even when the event volume looks like a "
    "spike. direction describes the likely EQUITY market reaction: "
    "risk_off (broad flight to safety / risk premium repricing), "
    "risk_on (de-escalation, resolution, or relief), sector_specific "
    "(narrow impact concentrated in named sectors -- e.g. a supply-chain "
    "or commodity-route disruption with no broad risk-off implication), "
    "or unclear. affected_sectors MUST be empty if material=false; if "
    "material=true, name the SPECIFIC sectors most exposed (e.g. "
    "\"Energy\", \"Defense\", \"Airlines\", \"Shipping\", \"Agriculture\") "
    "-- never a generic \"the market\" or \"equities\". one_line_summary "
    "must state, in one sentence, WHAT happened and WHY it would or "
    "wouldn't move markets -- not a restatement of a headline. Set "
    "confidence to \"low\" whenever you are genuinely unsure about "
    "materiality or exposure, rather than guessing -- a wrong \"high\" "
    "is worse than an honest \"low\"."
)


def _build_classifier_user_prompt(country_fullname: str, country_fips: str, day: str,
                                   event_count: int, distinct_sources: int,
                                   snippet: str, num_sources_used: int, num_sources_failed: int) -> str:
    return (
        f"Location: {country_fullname or country_fips} (GDELT FIPS code {country_fips})\n"
        f"Date: {day}\n"
        f"GDELT conflict-coded event volume this day: {event_count} events across "
        f"{distinct_sources} distinct source articles (flagged as a statistical spike "
        f"relative to this location's own recent baseline).\n"
        f"Below are excerpts from {num_sources_used} of the sampled source articles "
        f"({num_sources_failed} could not be fetched and are not included).\n\n"
        f"{snippet if snippet else '[No article text could be fetched for this day/location.]'}"
    )


def _parse_classifier_response(raw_text: str):
    """Best-effort JSON parse. Returns None (never a guessed default) on
    any parse failure or missing required field."""
    text = raw_text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[1] if "\n" in text else text
        text = text.rsplit("```", 1)[0] if "```" in text else text
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    required = {"material", "direction", "affected_sectors", "one_line_summary", "confidence"}
    if not isinstance(data, dict) or not required.issubset(data.keys()):
        return None
    return data


def classify_macro_materiality(country_fullname: str, country_fips: str, day: str,
                                event_count: int, distinct_sources: int, snippet: str,
                                num_sources_used: int, num_sources_failed: int,
                                client=None, model: str = LLM_EXTRACTION_MODEL,
                                max_tokens: int = LLM_EXTRACTION_MAX_TOKENS) -> dict:
    """Returns {"material": bool, "direction": str, "affected_sectors":
    list, "one_line_summary": str, "confident": bool, "note": str}.

    IMPORTANT trust-gate, same lesson as spinoff_feed.py's LLM-fallback
    trust bug: confident is NOT simply confidence == "high". A response
    that self-reports "confidence": "high" AND "material": true but gives
    an empty one_line_summary, an empty affected_sectors list, or
    direction == "unclear" is treated as NOT trustworthy -- the model
    would be contradicting its own stated materiality judgment with an
    empty payload, exactly the shape of self-report-vs-reality mismatch
    the spinoff bug demonstrated really happens, not just a hypothetical
    worth guarding against.

    Never raises: any failure (missing API key, client construction
    error, network/API error, malformed response) comes back as
    confident=False with an explanatory note -- same convention as
    edgar_feed.extract_deal_terms_via_llm / spinoff_feed's LLM fallback."""
    failure = {
        "material": False, "direction": "unclear", "affected_sectors": [],
        "one_line_summary": "", "confident": False, "note": "",
    }

    if client is None:
        try:
            import anthropic
            client = anthropic.Anthropic()
        except Exception as e:
            failure["note"] = f"could not initialize Anthropic client: {e}"
            return failure

    user_prompt = _build_classifier_user_prompt(
        country_fullname, country_fips, day, event_count, distinct_sources,
        snippet, num_sources_used, num_sources_failed,
    )
    try:
        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=MACRO_CLASSIFIER_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
        )
        text_block = next((b for b in response.content if getattr(b, "type", None) == "text"), None)
        if text_block is None:
            block_types = [getattr(b, "type", "?") for b in response.content]
            stop_reason = getattr(response, "stop_reason", "?")
            raise ValueError(
                f"no text block in response content (got block types {block_types}, "
                f"stop_reason={stop_reason!r}) -- if stop_reason is 'max_tokens' this is "
                f"the model running out of budget before producing output text (raise "
                f"max_tokens further); otherwise this is a different failure mode worth "
                f"a closer look"
            )
        raw_text = text_block.text
    except Exception as e:
        failure["note"] = f"LLM classification API call failed: {e}"
        return failure

    parsed = _parse_classifier_response(raw_text)
    if parsed is None:
        failure["note"] = "LLM response was not valid JSON in the expected shape"
        return failure

    material = bool(parsed.get("material"))
    direction = parsed.get("direction") or "unclear"
    sectors = parsed.get("affected_sectors") or []
    summary = (parsed.get("one_line_summary") or "").strip()
    self_reported_confident = parsed.get("confidence") == "high"

    # Trust gate: a material=true claim needs a non-empty, structurally
    # consistent payload to back it up, not just a self-reported "high".
    structurally_consistent = (
        not material
        or (bool(summary) and bool(sectors) and direction in ("risk_off", "risk_on", "sector_specific"))
    )
    confident = self_reported_confident and structurally_consistent

    if confident:
        note = ""
    elif not self_reported_confident:
        note = "LLM self-reported low confidence"
    else:
        note = ("material=true claimed but summary/sectors/direction were empty or "
                "inconsistent -- not trusted despite self-reported high confidence")

    return {
        "material": material,
        "direction": direction,
        "affected_sectors": sectors,
        "one_line_summary": summary,
        "confident": confident,
        "note": note,
    }


def _sample_country_rows(rows, country_fips: str):
    """Returns (matching_rows, representative_fullname) for one FIPS
    country code on one day's rows -- same conflict-root-code + location
    filter as _explore_gdelt_spikes._day_stats_all_countries, but also
    captures a real ActionGeo_Fullname from the data (e.g. "Cuba") so the
    classifier prompt doesn't have to rely on the model decoding a bare
    FIPS code itself."""
    country_fips = country_fips.upper()
    matching = [
        r for r in rows
        if r[IDX["EventRootCode"]] in CONFLICT_ROOT_CODES
        and r[IDX["ActionGeo_CountryCode"]].upper() == country_fips
    ]
    fullname = next((r[IDX["ActionGeo_Fullname"]] for r in matching if r[IDX["ActionGeo_Fullname"]]), "")
    return matching, fullname


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                      formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--day", required=True, help="YYYY-MM-DD")
    parser.add_argument("--country", default="CU", help="FIPS 2-letter country code")
    parser.add_argument("--max-urls", type=int, default=6, help="max sample URLs to try fetching")
    args = parser.parse_args()

    day = datetime.strptime(args.day, "%Y-%m-%d")
    print(f"Fetching {day.date()}'s GDELT file for {args.country!r}...")
    rows = _fetch_daily_file(day)
    if rows is None:
        print("Could not fetch the GDELT file for this day.")
        return

    matching, fullname = _sample_country_rows(rows, args.country)
    if not matching:
        print(f"No conflict-coded events found for {args.country!r} on {day.date()}.")
        return

    event_count = len(matching)
    distinct_sources_urls = sorted({r[IDX["SOURCEURL"]] for r in matching if r[IDX["SOURCEURL"]]})
    distinct_sources = len(distinct_sources_urls)
    urls_to_try = distinct_sources_urls[:args.max_urls]

    print(f"{event_count} events, {distinct_sources} distinct sources, "
          f"location={fullname or args.country}. Fetching up to {len(urls_to_try)} article(s)...")
    snippet, used, failed = build_classifier_snippet(urls_to_try)
    print(f"Fetched {len(used)} of {len(urls_to_try)} sample URLs successfully "
          f"({len(failed)} failed -- bot-blocked or unreachable).")
    if not used:
        print("No article text available -- skipping LLM call (nothing to classify from).")
        return

    print("\nCalling the LLM classifier...")
    result = classify_macro_materiality(
        country_fullname=fullname, country_fips=args.country, day=args.day,
        event_count=event_count, distinct_sources=distinct_sources,
        snippet=snippet, num_sources_used=len(used), num_sources_failed=len(failed),
    )

    print("\n--- Classifier result ---")
    print(f"  material:         {result['material']}")
    print(f"  direction:        {result['direction']}")
    print(f"  affected_sectors: {result['affected_sectors']}")
    print(f"  one_line_summary: {result['one_line_summary']}")
    print(f"  confident:        {result['confident']}")
    if result["note"]:
        print(f"  note:             {result['note']}")


if __name__ == "__main__":
    main()
