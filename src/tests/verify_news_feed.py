"""
core/verify_news_feed.py

One-off audit: sanity-checks core/news_feed.py's output for problems
that wouldn't show up in a normal run -- cross-contamination (does a
per-ticker feed actually differ between tickers, or is the ?s= URL
parameter being silently ignored by the server), broken date parsing
(future-dated or missing published dates), and duplicate entries.

Not part of the daily pipeline. Run manually when auditing data quality.
"""

import datetime
from core.news_feed import (
    fetch_news_for_tickers, fetch_general_market_news, fetch_feed, YAHOO_TICKER_FEED,
)


def check_ticker_differentiation(tickers):
    """Confirms different tickers actually return different item sets --
    catches a server/URL bug where the ?s= parameter is silently ignored
    and every ticker gets the same generic feed."""
    print("=== Ticker differentiation check ===")
    titles_by_ticker = {}
    for ticker in tickers:
        items = fetch_feed(YAHOO_TICKER_FEED.format(ticker=ticker), source_name="yahoo_finance", ticker=ticker)
        titles_by_ticker[ticker] = {item.title for item in items}
        print(f"  {ticker}: {len(items)} raw items")

    tickers_list = list(titles_by_ticker.keys())
    for i in range(len(tickers_list)):
        for j in range(i + 1, len(tickers_list)):
            a, b = tickers_list[i], tickers_list[j]
            overlap = titles_by_ticker[a] & titles_by_ticker[b]
            if titles_by_ticker[a] and overlap == titles_by_ticker[a]:
                print(f"  WARNING: {a}'s feed is IDENTICAL to {b}'s -- possible cross-contamination")
            elif overlap:
                print(f"  {a}/{b}: {len(overlap)} overlapping headline(s) (can be legit shared market news)")
            else:
                print(f"  {a}/{b}: no overlap (expected)")


def check_date_parsing(items, label):
    print(f"\n=== Date parsing check: {label} ===")
    now = datetime.datetime.now(datetime.timezone.utc)
    missing = [i for i in items if i.published is None]
    future = [i for i in items if i.published is not None and i.published > now]
    dated = [i.published for i in items if i.published is not None]
    if dated:
        print(f"  date range: {min(dated)} to {max(dated)}")
    print(f"  total={len(items)}, missing_date={len(missing)}, future_dated={len(future)}")
    if future:
        print("  WARNING: future-dated items found:")
        for i in future[:3]:
            print(f"    - {i.title} ({i.published})")


def check_duplicates(items, label):
    print(f"\n=== Duplicate check: {label} ===")
    titles = [i.title for i in items]
    seen = set()
    dupes = set()
    for t in titles:
        if t in seen:
            dupes.add(t)
        seen.add(t)
    print(f"  total={len(titles)}, unique={len(seen)}, duplicates={len(dupes)}")
    if dupes:
        for d in list(dupes)[:3]:
            print(f"    - {d!r}")


if __name__ == "__main__":
    check_ticker_differentiation(["AAPL", "MSFT", "XOM"])

    # Wide window here -- just checking structure, not applying the real filter
    ticker_news = fetch_news_for_tickers(["AAPL", "MSFT", "XOM"], max_age_hours=24 * 365)
    check_date_parsing(ticker_news, "ticker news (AAPL/MSFT/XOM)")
    check_duplicates(ticker_news, "ticker news (AAPL/MSFT/XOM)")

    general_news = fetch_general_market_news(max_age_hours=24 * 365)
    check_date_parsing(general_news, "general market news")
    check_duplicates(general_news, "general market news")