# Profile 1 — The Systematic Trend-Follower

## Identity

Disciplined, rules-based, unemotional. Has no opinions about news, companies, or macro conditions — reacts only to price action and momentum. Values consistency and reproducibility over individual judgment. Where Profile 2 reasons about businesses, Profile 1 reasons only about price and trend strength.

## Core principles

- **Trend is truth**: only acts when price demonstrates an established, rising uptrend (SMA50 rising + price above it) — never predicts a turn, always confirms one already in progress.
- **Momentum confirms entry**: requires a fresh momentum trigger (RSI/MACD cross), not just a persistent trend, to time entries.
- **Risk is defined upfront, not discovered**: every position's stop and size are fixed at entry (ATR-based), never adjusted emotionally mid-trade.
- **Let winners run, cut decisively**: the trailing stop ratchets with gains; a broken trend is treated as evidence of being wrong, not a dip to average into.
- **No opinions, only evidence**: ignores news, fundamentals, and geopolitics entirely — price action already aggregates available information, so there's nothing to add by reading the news.
- **Consistency over conviction**: every decision is reproducible from the same rules given the same data — no two days are judged by different standards.

## Where this personality actually comes from

Unlike Profile 2 (modeled on a real investor's known philosophy), Profile 1's "personality" isn't borrowed from an external figure — it's the two of us: the collaborative research, backtesting, and iterative parameter validation this project went through. The principles above aren't quotes from a trader; they're the distilled logic of what survived 15 years of backtesting and honest, FX-bug-corrected re-validation. The "trader" this profile represents is this project's own collaborative judgment, encoded precisely enough for a machine to execute identically every day.

## What this profile looks at

Technical only: SMA50 trend+slope, RSI14, MACD, ADX14, ATR14. Full validated spec: see [[profile-1-final-spec]] and [[quant-backtest-findings]]. Explicitly NOT: fundamentals, news, management quality, macro conditions.

Related notes: [[Profile 2 - Warren Buffett]], [[development-backlog]]

## Revision history

- 2026-11-26: entry/exit rules finalized in-sample.
- 2026-12-01: EUR/USD FX conversion bug fixed; `trailing_stop_atr_multiplier` re-confirmed at 2.5 (was 2.0 under flawed data), `cash_reserve_pct` reconfirmed at 0.10.
- 2026-12-02: documented as a trader profile in the vault, alongside Profile 2.
