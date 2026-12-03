
# Profile 1 — Trend Momentum: Final Spec (complete as of 2026-12-01)

Status: **Done and live.** Running daily via `core.daily_runner`, fully automated (no per-trade approval), across two paper-trading scenarios — `scenario_1` (clean €25,000 start) and `scenario_2` (seeded from real DEGIRO holdings). Design is grounded in standard trend-following/momentum literature and public reference material, shaped by your own calls on parameters, costs, and scope; final parameter values are backtest-confirmed, not guessed.

## Strategy logic

**Entry (`add_entry_signal`):** requires an established uptrend — price above a 50-day SMA that is itself rising over the last 10 trading days (`trend_lookback`) — plus a fresh momentum trigger: RSI14 crossing above 50, or MACD crossing above its signal line. Entry stop is set at `close - 2.0 × ATR14` (`atr_stop_multiplier`), which also drives position sizing (1% of portfolio risked per trade, `RISK_PCT`).

**Exits (`check_exit`), checked in this order:**
1. **Trailing stop** — ratchets up with the highest close since entry; exits if price falls to `highest_close - 2.5 × ATR-at-entry` (`trailing_stop_atr_multiplier`). Gated by a 5-trading-day minimum hold (`min_holding_days_for_trailing_stop`) so entry-day noise can't trigger it.
2. **Trend break** — exits if price closes more than 1% below the 50-day SMA (`trend_break_buffer_pct = -0.01`). No minimum holding period — can fire on day one, including for freshly-seeded positions that weren't actually in a qualifying uptrend when seeded (confirmed expected behavior, not a bug, for `scenario_2`).
3. **Time stop** — after 20 trading days (`time_stop_trading_days`) with the position still underwater, exits regardless of the other two rules.

**Position/portfolio management:** max 10 open positions (`MAX_POSITIONS`), 10% cash reserve (`CASH_RESERVE_PCT`), entries require ADX14 ≥ 20 (`MIN_ADX`), sector concentration capped at roughly 1/3 of open positions per sector. A "rotation" swap can replace the weakest held position with a better-ranked blocked candidate if its composite score beats the held position's by at least 1.5 (`ROTATION_SCORE_MARGIN`), only after 14 holding days (`MIN_HOLDING_DAYS_FOR_ROTATION`), and only if affordable after the sell.

**Universe:** 587 tickers split into an "europe" track (AEX + EuroStoxx50) and a "global" track (everything else) — this is a universe-membership label, not a currency label; both tracks contain a mix of EUR and USD (and other-EUR-exchange) names. Costs modeled: DEGIRO's real commission schedule plus a 0.25% AutoFX fee on global-track trades. Benchmarks: EXW1.DE (Europe, total return) and SPY (global, total return), both dividend-reinvested.

## Confirmed parameters (final)

| Parameter | Value | Note |
|---|---|---|
| `trend_lookback` | 10 | SMA50-rising lookback window |
| `rsi_threshold` | 50 | RSI cross level |
| `atr_stop_multiplier` | 2.0 | entry stop distance / position sizing |
| `trailing_stop_atr_multiplier` | **2.5** | confirmed under FX-corrected pricing (was 2.0 pre-fix; that value was a regression once currency conversion was corrected) |
| `min_holding_days_for_trailing_stop` | 5 | blocks entry-day noise |
| `time_stop_trading_days` | 20 | walk-forward showed this is largely insensitive (ties with 25/30), not wrong |
| `trend_break_buffer_pct` | -0.01 | triggers ~1% before a full SMA50 cross |
| `min_entry_cushion_pct` | 0.0 (not adopted) | tested as a fix for trend_break's weak win rate; made results worse |
| `cash_reserve_pct` | 0.10 | reconfirmed under FX-corrected pricing; 0.15 was a regression |
| `rotation_score_margin` | 1.5 | fewer, higher-conviction swaps |
| `min_holding_days_for_rotation` | 14 | |
| `min_adx` | 20 | |
| `max_positions` | 10 | |

## Final honest performance (15-year backtest, 2010-10-26 to 2026-11-26, FX-corrected, all DEGIRO costs applied)

**CAGR 6.61% | Sharpe 0.44 | Max drawdown -28.84% | 1,004 trades | fees $34,818**

vs. Europe benchmark (EXW1.DE): CAGR 9.59% (trails), Sharpe 0.58 (trails), max DD -38.49% (beats)
vs. Global benchmark (SPY): CAGR 15.84% (trails), Sharpe 0.90 (trails), max DD -33.09% (beats)

**Honest framing for any writeup: this strategy does not currently beat either benchmark on return or risk-adjusted return. Its demonstrated edge is a materially shallower drawdown than both — a lower-risk profile, not an outperformance story.** An earlier (pre-FX-fix) version of this backtest showed a tied/near-tied result against the Europe benchmark; that was traced to a real bug (missing EUR/USD currency conversion on USD-priced holdings) and corrected — see [[quant-backtest-findings]] for the full investigation.

Related notes: [[Profile 1 - Trend Momentum]], [[quant-metrics-reference]]

## Known limitations

- `trend_break` exits have a persistently weak win rate (~4%) across every variant tested. Functions as a late-stage damage-control exit on positions other rules failed to catch first, not a signal expected to win on its own.
- Transaction costs are a meaningful drag on long-run compounding (not re-isolated under FX-corrected data, but no reason to expect this has changed).
- `MIN_ADX`, `MAX_POSITIONS`, sector-concentration cap logic, and the 200-day regime SMA window were never tuned — inherited defaults, flagged for a future pass.

## Engine/infrastructure this profile runs on

- `core/price_cache.py` — incremental on-disk price cache with EUR/USD FX conversion (converts every non-EUR ticker to EUR on every call; cache itself stays native-currency).
- `core/backtester.py` — single-run historical replay with mark-to-market valuation and real transaction costs; `core/parameter_sweep.py` — 12-segment walk-forward validation across 8 parameters.
- `core/daily_runner.py` — the live paper-trading engine. Fully automated (auto-approves whatever the rules select for exits/entries/rotation); the only remaining prompt is a single end-of-run "commit today's transactions, or discard as a test run?" gate. Supports `--scenario` and `--profile` (profile flag is currently a stub, Profile 1 only).
- `core/portfolio.py` — paper-trading state, one JSON file per scenario plus a running daily CSV log (`daily_log_<scenario>.csv`) for the eventual equity curve/reporting work.
