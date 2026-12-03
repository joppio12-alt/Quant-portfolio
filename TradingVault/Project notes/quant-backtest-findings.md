
# Quant Portfolio — Backtest Findings (through 2026-12-01)

Related notes: [[profile-1-final-spec]], [[profile-1-trend-momentum]], [[quant-metrics-reference]]

Context: Python/Claude systematic trend-momentum equity strategy (Profile 1), 15-year backtest (2010-10-26 to 2026-11-26), DEGIRO commission + AutoFX cost model, dividend-reinvested total-return benchmarks (EXW1.DE for Europe, SPY for global).

## 2026-12-01: missing EUR/USD conversion bug, full re-validation, final result

### The bug

Discovered while seeding a real-holdings paper-trading scenario: the engine (`price_cache.py` → `signals.py` → `backtester.py`/`daily_runner.py`) had **never applied EUR/USD currency conversion anywhere**. Every ticker's raw Yahoo Finance price (native currency) was treated as if it were already EUR face-value. `fx_fee_for()` in `backtester.py` only ever charged a conversion *fee* — it never converted the *price*. This affected every non-EUR-denominated ticker (all US-listed names, i.e. most but not all of the "global" track, since track membership is a universe label, not a currency label — some "global" tickers on Milan/Madrid/Paris exchanges are already EUR) in every run ever made, invalidating every previously-confirmed number.

Root cause confirmed via: (1) a ~€738 gap between a seeded real-holdings scenario and the actual DEGIRO account total, reverse-engineering to an implied EUR/USD rate of ≈1.085 (realistic); (2) after the fix, the Europe benchmark (EXW1.DE, already EUR-native, untouched by the conversion code) produced the *same* CAGR/Sharpe as before the fix — strong internal confirmation the fix only touches what it should.

**Fix:** `price_cache.py` now classifies each ticker's currency by exchange suffix (`.AS .BR .PA .DE .MC .MI .HE` → EUR; no suffix / `^GSPC` / `SPY` → USD; anything unrecognized raises rather than silently guessing), fetches `EURUSD=X` through the same cache machinery, and converts every non-EUR ticker's OHLC to EUR on every call to `get_price_history()`/`get_benchmark_history()`. On-disk cache files remain in native currency (conversion is applied only to the in-memory result) — no cache rebuild was needed, only a deep backfill of `EURUSD=X` itself (back to 2011-11-10, covering the full 15-year window).

This is not just a valuation/bookkeeping change — technical indicators (SMA/RSI/MACD/ATR) are now computed on the EUR-converted price series, and since EUR/USD moves over time rather than being a constant scale factor, the *shape* of USD tickers' price history differs in EUR terms, not just its scale. That's why trade count, win rates, and the exit-reason mix all shifted under the fix, not only the final CAGR figure.

### A second bug found during re-validation: duplicated "confirmed" config values

While re-testing, discovered that several of the session's "confirmed" parameter values were duplicated as hardcoded literals in multiple places instead of being read from a single source — `backtester.py`'s `__main__` was overwriting `time_stop_trading_days`, `min_holding_days_for_trailing_stop`, `trailing_stop_atr_multiplier`, and `trend_break_buffer_pct` with its own literals immediately after copying `PROFILE_1_CONFIG`, silently discarding any edit made to the profile module's own config. `rotation_score_margin` was similarly hardcoded as a bare `1.5` literal in both `backtester.py` and `parameter_sweep.py` instead of referencing the canonical `ROTATION_SCORE_MARGIN` constant already defined in `daily_runner.py`. `trend_break_sweep.py` additionally referenced an undefined `BASE_ROTATION_MARGIN` name — a latent `NameError` bug, not yet triggered since that script wasn't run this round.

**Fixed:** `backtester.py` and `parameter_sweep.py` now build their profile config purely from `dict(PROFILE_1_CONFIG)` with no re-overrides, and both import and use `ROTATION_SCORE_MARGIN` from `daily_runner.py` instead of a repeated literal. `trend_break_sweep.py` now defines `BASE_ROTATION_MARGIN = ROTATION_SCORE_MARGIN` from the same import. `cash_reserve_pct` was already correctly single-sourced (a `CASH_RESERVE_PCT` constant in `daily_runner.py`, used as `replay()`'s default parameter) and needed no fix.

### Walk-forward re-sweep (12-segment, 8-parameter, under FX-corrected data)

Re-ran the full rolling 3yr-train/1yr-test walk-forward sweep under the fixed engine. Headline finding: **no single parameter showed a robust, consistent best value across segments.** Average OOS Sharpe ranged from -0.00 (`min_adx`) to 0.27 (`min_holding_days_for_trailing_stop`) — weak-to-flat for all eight. The "value chosen on train" scattered almost uniformly across the candidate grid for most parameters (e.g. `cash_reserve_pct` chose 0.05/0.075/0.10/0.15 roughly equally across the 12 segments), with no clear winner.

More importantly, the segment-level results make clear that market regime during the test year dominates outcomes far more than any parameter choice does: segment 7 (test year 2020-11-27→2021-11-27, the COVID recovery rally) showed every parameter's OOS Sharpe between 0.97 and 2.11 — everything "worked" that year. Segment 8 (test year 2021-11-27→2022-11-27, the 2022 bear market) showed every parameter's OOS Sharpe between -0.59 and -1.30 — everything "failed" that year, regardless of lever setting. This is consistent with a trend/momentum strategy being inherently regime-dependent, and reinforces (from the earlier round) that short 3-year train windows are too noisy to reliably pick a "best" parameter value — the long continuous backtest remains the more trustworthy test for any specific candidate value, same conclusion as before the FX fix.

### Direct re-tests against the continuous 15-year backtest

Rather than trust noisy per-segment "most frequently chosen" values, directly retested the two values that appeared most often in the walk-forward output, against the full continuous backtest (the same methodology used in the pre-FX-fix round):

| Config | CAGR | Sharpe | Max DD | Trades | Fees |
|---|---|---|---|---|---|
| Baseline (ATR=2.0, cash_reserve=0.10) | 4.42% | 0.34 | -32.18% | 1114 | $37,870 |
| **ATR=2.5, cash_reserve=0.10** | **6.61%** | **0.44** | **-28.84%** | 1004 | $34,818 |
| ATR=2.5, cash_reserve=0.15 | 6.06% | 0.43 | -34.51% | 936 | $37,283 |

**`trailing_stop_atr_multiplier`: 2.0 → 2.5.** This flips the pre-FX-fix conclusion (where 2.5 was a clear regression against 2.0). Better on every axis — higher CAGR, better Sharpe, shallower drawdown, fewer/cheaper trades. Mechanism: a looser trailing stop gives positions more room before getting stopped out by normal volatility — the `trailing_stop` exit category's average P&L flipped from -$4.44 to +$57.90. **Adopted — `PROFILE_1_CONFIG["trailing_stop_atr_multiplier"]` is now 2.5.**

**`cash_reserve_pct`: stays at 0.10.** 0.15 is a clear regression — lower CAGR, essentially tied Sharpe, and notably deeper drawdown (-34.51% vs -28.84%) despite holding more cash back. With less capital deployed, each invested dollar has to work harder, increasing concentration risk rather than reducing it. **`CASH_RESERVE_PCT` in `daily_runner.py` reverted to 0.10.**

All other parameters (`time_stop_trading_days=20`, `min_holding_days_for_trailing_stop=5`, `rotation_score_margin=1.5`, `trend_break_buffer_pct=-0.01`, `min_entry_cushion_pct=0.0`/not adopted) were not re-tested individually this round — the walk-forward sweep gave no strong signal to challenge them, and they were already validated once (under the pre-FX data) with the same directional logic that held up for the two values that were re-tested.

### Final confirmed result (FX-corrected, ATR=2.5, cash_reserve=0.10, all other values unchanged)

**CAGR 6.61% | Sharpe 0.44 | Max drawdown -28.84% | 1004 trades | fees $34,818 | final value €65,270.09**

vs. Europe benchmark (EXW1.DE, total return): CAGR 9.59% (trail), Sharpe 0.58 (trail), max DD -38.49% (beat)
vs. Global benchmark (SPY, total return): CAGR 15.84% (trail), Sharpe 0.90 (trail), max DD -33.09% (beat)

Exit reason breakdown: `trailing_stop` 462 exits/36.1% win/+$57.90 avg, `rotation` 233 exits/83.3%→264 exits/81.4% win/+$348-372 avg (varies slightly by config tested), `trend_break` 203-224 exits/~4.4% win/-$327 to -$361 avg, `time_stop` 24-49 exits/0% win/-$114 to -$139 avg.

**Honest headline: under correctly-converted EUR pricing, the strategy now trails both benchmarks on CAGR and Sharpe, beating both only on max drawdown.** This is a materially worse picture than the pre-FX-fix "final confirmed result" (CAGR 9.59%, tied Europe, trailed global only slightly) — a meaningful share of the previously-reported edge was an artifact of the missing FX conversion inflating USD-ticker returns. The strategy still offers a real risk-reduction value proposition (shallower drawdowns than either benchmark) but no longer a return-outperformance one over this 15-year window.

## Unresolved / known limitations

- **`trend_break` remains structurally weak** (win rate ~4% across every variant tested, both before and after the FX fix). Current understanding unchanged: a position falling back below its own lagging 50-day SMA has, by construction, usually already sustained a real decline other exits failed to catch first — a late-stage damage-control exit, not one that should be expected to win. A possible future experiment is testing whether removing the `trend_break` exit rule entirely outperforms keeping it.
- **Transaction costs remain a major drag** — not re-verified in isolation under FX-corrected data this round, but no reason to expect this conclusion has changed.
- **No edge over either benchmark on return or risk-adjusted return** under correct FX pricing — only a drawdown/volatility advantage remains. Whether that's a worthwhile tradeoff to present as a CV narrative ("lower-risk alternative," not "outperformance") is a framing question, not something more parameter tuning is likely to close given how flat/noisy the walk-forward sweep looked across the board.
- `MIN_ADX`, `MAX_POSITIONS`, sector-concentration cap logic, and the 200-day regime SMA window remain untouched/untested.
- Single-source-of-truth cleanup (this session) only covered the values actually touched during re-validation — worth a broader audit if more parameters get tuned in the future, to avoid the same hardcoded-duplicate trap recurring elsewhere.

## Status

**Closed for this round.** The FX-conversion bug is fixed and verified (internal consistency check via the untouched EXW1.DE benchmark, plus a native-vs-converted sanity check on AAPL/AKZA.AS). The walk-forward re-sweep and direct re-tests are complete: `trailing_stop_atr_multiplier` moved from 2.0 to 2.5 (confirmed improvement), `cash_reserve_pct` stays at 0.10 (confirmed, 0.15 was a regression), everything else unchanged. The honest conclusion is that the strategy no longer shows a return edge over either benchmark under correct pricing, only a drawdown advantage.
