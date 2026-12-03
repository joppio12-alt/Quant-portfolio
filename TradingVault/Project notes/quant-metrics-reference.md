# Quant performance metrics — reference list for future backtester additions

Related notes: [[quant-backtest-findings]], [[profile-1-final-spec]]

A straight list of statistics and characteristics real quants use to evaluate trading algorithms, saved for later use once the current backtester (CAGR, max drawdown, Sharpe, win rate, avg holding days — already implemented) is validated.

- CAGR (implemented)
- Max drawdown (implemented)
- Sharpe ratio (implemented)
- Sortino ratio
- Calmar ratio
- Information Ratio
- Average drawdown
- Drawdown duration (time to recover, not just depth)
- Value at Risk (VaR)
- Conditional VaR / Expected Shortfall
- Annualized volatility
- Win rate (implemented)
- Average win vs. average loss (payoff ratio)
- Profit factor
- Expectancy per trade
- Average holding period, winners vs. losers split (overall avg implemented)
- Average number of positions held
- Capital utilization (% of portfolio actually invested over time)
- Turnover rate
- Sector/geographic concentration over time
- Out-of-sample vs. in-sample performance comparison
- Performance stability across sub-periods
- Parameter sensitivity analysis (small parameter changes shouldn't collapse performance)
- Alpha vs. benchmark
- Beta vs. benchmark
- Correlation to benchmark
- Correlation to known factors (momentum, value, size)

Suggested next additions once current engine is validated: Sortino, Calmar, payoff ratio, parameter sensitivity check.

## How far back can/should the backtest go?

More history isn't automatically better — it's bounded by whichever benchmark instrument is weakest, and by how much the universe/classification system actually means at that point in the past.

Hard data limits for our current benchmark choices:
- `EXW1.DE` (Europe total-return proxy): inception ~2001 → caps Europe backtest depth at ~24-25 years, full stop.
- `^STOXX50E` (Europe regime filter): index launched 1998; euro currency didn't exist before 1999 — "Europe" as this system defines it isn't meaningful before then regardless of data availability.
- `SPY` (Global total-return proxy): inception January 1993 → caps Global backtest depth at ~33 years.
- GICS sector classification (used for sector caps): introduced 1999 — applying it to earlier periods is not meaningful.

Beyond hard data limits, survivorship bias (today's index constituents projected backward) gets steadily worse the further back you go, since the universe is based on what's in the index *today*, not what was actually in it at the time. Market structure itself has also changed enormously (no dominant tech mega-caps, no electronic trading, different economy), so very long lookbacks (e.g. 50 years) don't increase statistical confidence — they test an increasingly fictional universe.

Rule of thumb for this kind of systematic equity strategy: useful range is roughly 15-30 years, constrained in practice by the weakest benchmark instrument. For our setup specifically: effectively capped around 24-25 years by the Europe side.

**Decision locked in: 15-year backtest window**, using a rolling 3-year train / 1-year test walk-forward split (~8-9 out-of-sample segments). Chosen specifically to include at least one real down-cycle (2022 bear market) plus the 2020 COVID crash and 2018 Q4 correction, not just one bull-dominated stretch — comfortably within the ~24-25 year ceiling set by the Europe benchmark.
