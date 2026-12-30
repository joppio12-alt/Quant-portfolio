"""One-off diagnostic (not part of any production module): reports the
real market-cap distribution across the full universe, using the
already-built pead_fundamentals_cache.pkl (no new network fetches -- this
should run instantly). Answers precisely how far this universe's actual
minimum/percentiles sit from various small-cap conventions, rather than
relying on the earlier 15-ticker sample's single data point ($16.2B).

Usage (from src/):
    python -m profiles.profile_4._diag_market_cap_distribution
"""

from profiles.profile_4.pead_feed import _load_fundamentals_cache


def main():
    cache = _load_fundamentals_cache()
    if cache is None:
        print("No cache found -- run `python -m profiles.profile_4.pead_feed "
              "--scan-eligibility` first.")
        return

    fundamentals_by_ticker = cache["fundamentals_by_ticker"]
    caps = sorted(
        (f.market_cap, ticker) for ticker, f in fundamentals_by_ticker.items()
        if f.market_cap is not None
    )
    if not caps:
        print("No tickers with market_cap data in the cache.")
        return

    n = len(caps)
    print(f"{n} tickers with market cap data (cache computed_on {cache['computed_on']}).\n")

    print("--- Smallest 15 tickers by market cap ---")
    for cap, ticker in caps[:15]:
        print(f"  {ticker:8s} ${cap:,.0f}")

    print("\n--- Percentiles ---")
    for pct in (1, 5, 10, 20, 25, 50):
        idx = int(n * pct / 100)
        cap, ticker = caps[idx]
        print(f"  {pct:3d}th percentile: ${cap:,.0f}  ({ticker})")

    print("\n--- How many tickers would be eligible under various market-cap "
          "ceilings alone (ignoring the liquidity/volume filter entirely) ---")
    for ceiling_label, ceiling in [
        ("$2B (current threshold)", 2_000_000_000),
        ("$2.7B (real Russell 2000 max, per Wikipedia)", 2_700_000_000),
        ("$12.1B (real S&P 600 max, per Wikipedia)", 12_100_000_000),
        ("$20B", 20_000_000_000),
    ]:
        count = sum(1 for cap, _ in caps if cap < ceiling)
        print(f"  < {ceiling_label}: {count} of {n} tickers")


if __name__ == "__main__":
    main()
