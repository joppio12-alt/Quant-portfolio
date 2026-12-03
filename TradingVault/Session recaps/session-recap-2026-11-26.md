
# Dev Session Recap — 2026-11-26

Everything done since the last git upload. No commit has been made yet this session (per standing instruction: git only gets touched when told we're "done for the day"). This is the full list of what's changed and is sitting uncommitted right now.

## New files built

- **`src/core/price_cache.py`** — Shared incremental on-disk price cache for both `daily_runner.py` and `backtester.py`. Per-ticker CSVs under `data/price_cache/`, only downloads the date range actually missing. Distinguishes a forward gap-fill (append recent days) from a deep re-backfill (cache too shallow, re-pull the full requested depth as one consistent download). Includes `_reconcile_and_merge()`, which detects and corrects stock-split/adjustment-basis discontinuities between old cached data and new downloads (see bug #1 below).
- **`src/core/backtester.py`** — Full historical replay engine. Precomputes every ticker's indicators/entry signals once (`load_backtest_data()`), then walks forward day by day (`replay()`) reusing the same decision logic as `daily_runner.py`. Applies DEGIRO's real commission + AutoFX schedule, mark-to-market position valuation and equity curve, and compares against dividend-reinvested total-return benchmarks (SPY global, EXW1.DE Europe). Includes a full diagnostics suite: exit-reason breakdown, capital utilization, regime-blocked fraction, total fees paid, and (new this session) entry-cushion-by-exit-reason.
- **`src/core/parameter_sweep.py`** — Walk-forward validation tool (3yr train / 1yr test, stepping 1yr across a 15-year span, 12 segments). Originally covered 5 parameters; extended this session to 8 (see below). Currently mid-run as of this recap.
- **`src/core/trend_break_sweep.py`** — Single-period grid-sweep tool, built to investigate the `trend_break` exit's near-zero win rate and re-validate every lever tested today in one pass once the cache was frozen.

## Critical bugs found and fixed

1. **Stock-split price-cache corruption.** yfinance's `auto_adjust=True` Close is adjusted relative to the download's own "today," not a fixed basis — incrementally appending later downloads onto older cached data silently created price discontinuities for any ticker that split in between sessions. Was invisible under cost-basis valuation; exposed once mark-to-market valuation was introduced (produced a run with CAGR nan%, -$8.5M final value). Fixed via `_reconcile_and_merge()`'s overlap-day comparison and rescale.
2. **Unchecked rotation-buy affordability.** The buy leg of a rotation swap executed unconditionally with no cash check, unlike normal entries. Caused a second catastrophic run (final value $136M, 11757% capital utilization) once mark-to-market sizing made an oversized buy possible. Fixed in both `backtester.py`'s `replay()` and `daily_runner.py`'s `confirm_and_execute_rotation()` — compute cash available after the sell, only execute both legs if the buy is affordable.
3. **Entry-side config silently ignored.** `load_backtest_data()` was being called without `profile_config` in `__main__`/`parameter_sweep.py`, so any config key read by `add_entry_signal()` (precomputed once) was invisible to later overrides. Caught when a `min_entry_cushion_pct` filter produced a suspiciously no-op-looking result. Fixed by building `profile_config` before calling `load_backtest_data()` everywhere.
4. **Cache drift destroying reproducibility.** `yf.download()` has no `end` parameter, so every download recomputes adjusted prices relative to the *real* current date — pinning the backtest's simulated end date wasn't enough, since the underlying cached series itself kept drifting. Same declared config produced CAGR swings of several points run to run. Fixed via a `use_cache_only=True` mode added to `get_price_history()`/`get_benchmark_history()`, wired into the backtester's `load_backtest_data()` only (`daily_runner.py` untouched, still fetches live).

## `daily_runner.py` changes

- Swapped `batch_download()`/`download_benchmarks()` for `get_price_history()`/`get_benchmark_history()` from the new shared cache module.
- `select_shortlist()` signature changed to accept `max_positions`/`cash_reserve_pct` as parameters instead of reading module globals (backward compatible).
- The same rotation-affordability fix from `backtester.py` was written for `confirm_and_execute_rotation()` — **given to you in full, not yet confirmed applied/tested on your end.**

## Confirmed parameter changes (Profile 1 strategy)

| Parameter | Old | New |
|---|---|---|
| `time_stop_trading_days` | 30 | 20 |
| `min_holding_days_for_trailing_stop` | none | 5 (new) |
| `trailing_stop_atr_multiplier` | 2.0 | 2.0 (confirmed optimal, bracketed both sides) |
| `rotation_score_margin` | 1.0 | 1.5 |
| `trend_break_buffer_pct` | none | -0.01 (new — triggers trend_break ~1% before full SMA50 cross) |
| `min_entry_cushion_pct` | — | tested, not adopted (hurts, doesn't fix trend_break) |

Final confirmed result (frozen cache, 15yr, DEGIRO costs applied): **CAGR 9.59%, Sharpe 0.65, max drawdown -31.72%, 987 trades, fees $44,528.89.** Ties the Europe benchmark on CAGR with a better Sharpe and shallower drawdown; trails the global/SPY benchmark on CAGR and Sharpe but with a slightly shallower drawdown too. (Note: this result was later found to be partly an artifact of a missing FX-conversion bug — see [[quant-backtest-findings]], 2026-12-01 entry, for the corrected numbers.)

## Also saved to this project

- [[quant-metrics-reference]] — reference list of quant performance metrics.
- [[quant-backtest-findings]] — detailed write-up of the backtest investigation, bugs, and confirmed config.

## Still pending at the end of this session

- Apply and test the `daily_runner.py` rotation-affordability fix.
- Apply the `replay()` dict-lookup performance optimization (low-risk, not yet in the codebase then).
- Investigate `trend_break` further if the walk-forward sweep doesn't confirm it.
- Live portfolio scenario seeded with real holdings, Obsidian vault + trader-personality docs, portfolio-level beta tracking, documentation/CV presentation plan — all long-deferred at this point.
- Git commit of all of the above — deferred until told "done for the day."
