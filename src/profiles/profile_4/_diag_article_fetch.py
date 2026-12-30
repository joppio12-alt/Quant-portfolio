"""
One-off diagnostic (not part of any production module): fetches a handful
of real GDELT SOURCEURLs for a given day/country and reports whether a
naive HTML-tag-strip (same approach edgar_feed._strip_html uses for SEC
filings) yields usable article text, or garbage (nav/ads/cookie-banner
noise) -- before building the macro sleeve's LLM materiality classifier
around that assumption. SEC filings are "plain, script-free HTML" per
edgar_feed.py's own comment; news sites generally are not, so this is a
real unknown, not a formality.

Usage (from src/):
    python -m profiles.profile_4._diag_article_fetch --day 2026-12-28 --country CU
    python -m profiles.profile_4._diag_article_fetch --day 2026-12-29 --country CU --limit 5
"""

import argparse
import re
from datetime import datetime

import requests

from profiles.profile_4._explore_gdelt_spikes import (
    _fetch_daily_file,
    _sample_urls_for_country,
)


def _strip_html_naive(raw_html: str) -> str:
    """Identical to edgar_feed._strip_html -- kept to show, side by side,
    exactly what it gets wrong on real news HTML (it only strips TAGS, so
    <script>/<style> tag CONTENTS -- JSON-LD, gtag calls, raw CSS rules --
    survive as plain text noise ahead of the real article body). Confirmed
    on 4 real Dec 28 Cuba-strike article URLs: every one came back with
    schema.org JSON-LD / wp-emoji JS / CSS rules as its first 500 chars,
    not the article text, even though the article text WAS present
    further into the stripped string."""
    text = re.sub(r"<[^>]+>", " ", raw_html)
    text = re.sub(r"&nbsp;|&#160;", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _strip_html(raw_html: str) -> str:
    """Fixed version: removes <script>...</script> and <style>...</style>
    BLOCKS (tag and content together) before the generic tag strip, so
    JSON-LD/JS/CSS content doesn't survive as plain text. Still a regex
    approach, not a real HTML parser -- won't strip nav bars, related-
    article widgets, or cookie-banner text, which a proper readability
    library would, but removes the specific junk source confirmed by the
    naive-version diagnostic run."""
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", required=True, help="YYYY-MM-DD")
    parser.add_argument("--country", default="CU", help="FIPS 2-letter country code")
    parser.add_argument("--limit", type=int, default=6, help="max URLs to try")
    args = parser.parse_args()

    day = datetime.strptime(args.day, "%Y-%m-%d")
    print(f"Fetching {day.date()}'s GDELT file to get real sample URLs for {args.country!r}...")
    rows = _fetch_daily_file(day)
    if rows is None:
        print("Could not fetch the GDELT file for this day -- nothing to test.")
        return

    urls = _sample_urls_for_country(rows, args.country, limit=args.limit)
    if not urls:
        print(f"No conflict-coded events found for {args.country!r} on {day.date()}.")
        return

    print(f"Got {len(urls)} sample URL(s). Fetching each and stripping HTML naively...\n")

    for url in urls:
        print(f"URL: {url}")
        try:
            resp = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
            status = resp.status_code
            raw_len = len(resp.text)
        except Exception as exc:
            print(f"  [FAILED] {exc}\n")
            continue

        if status != 200:
            print(f"  HTTP {status} -- not fetched successfully\n")
            continue

        stripped_naive = _strip_html_naive(resp.text)
        stripped_fixed = _strip_html(resp.text)
        print(f"  HTTP {status}, raw HTML length={raw_len}")
        print(f"  [naive strip] length={len(stripped_naive)}, first 300 chars:")
        print(f"    {stripped_naive[:300]!r}")
        print(f"  [fixed strip]  length={len(stripped_fixed)}, first 500 chars:")
        print(f"    {stripped_fixed[:500]!r}")
        print()


if __name__ == "__main__":
    main()
