"""
core/news_feed.py

Fetches and normalizes news items from RSS feeds for use as LLM context
(e.g. Profile 2's Buffett-style news screening). Pure data-fetching --
no judgment happens here, that's the profile module's job.
"""

import datetime
import feedparser

# Yahoo Finance per-ticker headline feed. Confirmed working 2026-12-02.
YAHOO_TICKER_FEED = "https://feeds.finance.yahoo.com/rss/2.0/headline?s={ticker}&region=US&lang=en-US"

# General market/macro feeds (not ticker-specific) -- good for geopolitical
# / macro context rather than single-stock news. Confirmed working 2026-12-02.
GENERAL_FEEDS = [
    "https://feeds.marketwatch.com/marketwatch/topstories?format=xml",
]


class NewsItem:
    def __init__(self, title, summary, link, published, source, ticker=None):
        self.title = title
        self.summary = summary
        self.link = link
        self.published = published  # datetime.datetime or None
        self.source = source
        self.ticker = ticker  # None for general/macro feeds

    def __repr__(self):
        return f"NewsItem({self.ticker or 'GENERAL'}: {self.title!r})"

    def age_hours(self, now=None):
        if self.published is None:
            return None
        now = now or datetime.datetime.now(datetime.timezone.utc)
        return (now - self.published).total_seconds() / 3600


def _parse_entry(entry, source, ticker=None):
    published = None
    if getattr(entry, "published_parsed", None):
        published = datetime.datetime(*entry.published_parsed[:6], tzinfo=datetime.timezone.utc)
    return NewsItem(
        title=getattr(entry, "title", ""),
        summary=getattr(entry, "summary", ""),
        link=getattr(entry, "link", ""),
        published=published,
        source=source,
        ticker=ticker,
    )


def fetch_feed(url, source_name, ticker=None):
    """Fetches and parses one feed. Returns [] on any parse failure
    rather than raising -- a single dead feed shouldn't kill the run."""
    feed = feedparser.parse(url)
    if feed.bozo:
        print(f"  WARNING: feed parse error for {source_name} ({url}): {feed.get('bozo_exception')}")
        return []
    return [_parse_entry(e, source_name, ticker) for e in feed.entries]


def fetch_news_for_tickers(tickers, max_age_hours=48):
    """Per-ticker Yahoo headline feeds, filtered to recent items."""
    items = []
    for ticker in tickers:
        url = YAHOO_TICKER_FEED.format(ticker=ticker)
        items.extend(fetch_feed(url, source_name="yahoo_finance", ticker=ticker))

    now = datetime.datetime.now(datetime.timezone.utc)
    return [i for i in items if i.published is None or i.age_hours(now) <= max_age_hours]


def fetch_general_market_news(max_age_hours=48):
    """Macro/geopolitical-flavored general feeds (not ticker-specific)."""
    items = []
    for url in GENERAL_FEEDS:
        items.extend(fetch_feed(url, source_name="marketwatch"))

    now = datetime.datetime.now(datetime.timezone.utc)
    return [i for i in items if i.published is None or i.age_hours(now) <= max_age_hours]


if __name__ == "__main__":
    ticker_news = fetch_news_for_tickers(["AAPL", "MSFT"])
    print(f"Ticker news: {len(ticker_news)} items")
    for item in ticker_news[:5]:
        print(f"  [{item.ticker}] {item.title}")

    general_news = fetch_general_market_news()
    print(f"\nGeneral news: {len(general_news)} items")
    for item in general_news[:5]:
        print(f"  {item.title}")