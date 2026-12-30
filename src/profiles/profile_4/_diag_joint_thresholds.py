"""One-off diagnostic: reports how many universe tickers would be
eligible under several candidate (market-cap ceiling, volume ceiling)
combinations, using the already-built pead_fundamentals_cache.pkl (no
new network fetches). Answers the real open question from the market-
cap-distribution diagnostic: 35 tickers clear a $12.1B cap ceiling alone
-- but do any of them ALSO clear a realistic illiquidity threshold?

Usage (from src/):
    python -m profiles.profile_4._diag_joint_thresholds
"""

from profiles.profile_4.pead_feed import _load_fundamentals_cache


def main():
    cache = _load_fundamentals_cache()
    if cache is None:
        print("No cache found -- run `python -m profiles.profile_4.pead_feed "
              "--scan-eligibility` first.")
        return

    fundamentals_by_ticker = cache["fundamentals_by_ticker"]
    rows = [
        (t, f.market_cap, f.avg_volume, f.analyst_coverage)
        for t, f in fundamentals_by_ticker.items()
        if f.market_cap is not None and f.avg_volume is not None
    ]
    print(f"{len(rows)} tickers with both market cap and volume data.\n")

    combos = [
        ("current ($2B / 500K)", 2_000_000_000, 500_000),
        ("Russell 2000 real max ($2.7B) / 500K", 2_700_000_000, 500_000),
        ("S&P 600 real max ($12.1B) / 500K", 12_100_000_000, 500_000),
        ("S&P 600 real max ($12.1B) / 1M", 12_100_000_000, 1_000_000),
        ("S&P 600 real max ($12.1B) / 2M", 12_100_000_000, 2_000_000),
        ("$20B / 1M", 20_000_000_000, 1_000_000),
    ]

    for label, cap_ceiling, vol_ceiling in combos:
        eligible = [(t, mc, av, cov) for t, mc, av, cov in rows
                    if mc < cap_ceiling and av < vol_ceiling]
        print(f"--- {label}: {len(eligible)} eligible ---")
        for t, mc, av, cov in sorted(eligible, key=lambda r: r[1])[:10]:
            cov_str = f"{cov} analysts" if cov is not None else "coverage unknown"
            print(f"    {t:8s} cap=${mc:,.0f}  vol={av:,.0f}  {cov_str}")
        print()


if __name__ == "__main__":
    main()
