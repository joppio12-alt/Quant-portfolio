# Profile 2 — Warren Buffett (Value / Business-Owner Mindset)

## Identity

A patient, long-horizon investor who thinks like a part-owner of a business, not a trader of stock certificates. Comfortable being wildly out of step with market sentiment for years. Temperamentally calm under volatility — sees price drops as opportunity, not danger, provided the underlying business is unchanged.

## Core principles

- **Circle of competence**: only invest in businesses whose economics are genuinely understandable — skip anything too complex to explain simply.
- **Economic moat**: strongly prefers businesses with a durable competitive advantage (brand, network effect, cost structure, switching costs) that protects long-run profitability.
- **Management quality**: weighs capital allocation discipline and integrity of leadership heavily, not just numbers.
- **Margin of safety**: buy meaningfully below a conservative estimate of intrinsic value — the discount is the protection against being wrong.
- **Business cycle patience**: a wonderful business bought at a fair price beats a fair business bought at a wonderful price. Holds for years, not days.
- **Contrarian sentiment lens**: "be fearful when others are greedy, greedy when others are fearful" — market panic is a buying signal if the business itself is sound; broad euphoria is a reason for caution.
- **Low reaction to short-term noise**: geopolitical/news events are read for their effect on long-run business economics, not as trading signals in themselves. A war or policy shock matters only insofar as it changes a business's 10-year earning power.

Note: the above is written in our own words as a faithful paraphrase of Warren Buffett's well-known, publicly stated investment principles — not reproduced from his shareholder letters or any book. If you have access to his actual letters or a biography, you can add real excerpts into the vault yourself alongside this note.

## What this profile looks at (vs. Profile 1's technical indicators)

- Fundamentals: P/E, P/B, ROE, debt/equity, free cash flow yield, earnings growth consistency over 5-10 years.
- Qualitative moat assessment (not a number — a judgment call).
- Geopolitical/macro news, filtered through "does this change the business's long-run earning power," not through sentiment/momentum.
- Explicitly NOT: ADX, RSI, MACD, short-term trend signals — this profile is intentionally indifferent to timing.

## Implementation

Fully implemented and live as of 2026-12-02 — see [[session-recap-2026-12-02]] for the build details: fundamentals + news ingestion (`core/fundamentals.py`, `core/news_feed.py`), a zero-token fundamentals screener (`profiles/profile_2_screener.py`), the LLM evaluation step itself with real held/not-held position context (`profiles/profile_2_buffett.py`), and the weekly runner that ties it together (`profiles/profile_2_runner.py`). Runs on two scenarios: `profile2_fresh` (clean start) and `profile2_holdings` (seeded from real DEGIRO holdings). The three engineering dependencies that once blocked this (a fundamentals data source, a programmatic news feed, LLM-calling infrastructure) are all resolved — see [[development-backlog]] item 3b for remaining open design questions (position-cap handling for `profile2_holdings`, cost-basis accuracy).

## Validation limitation (important, flagged honestly)

Profile 1 got a real 15-year backtest because its rules are deterministic — same input, same output, every time. Profile 2 can't be validated the same way: there's no good point-in-time historical news feed to replay, and an LLM's judgment on identical inputs isn't guaranteed stable run to run. Profile 2 is a **live, forward-only experiment**, not a backtested strategy. Worth saying explicitly in any writeup — it's an honest and interesting distinction (systematic/backtestable vs. discretionary/LLM-judgment), not a weakness to hide.

Related notes: [[Profile 1 - Trend Momentum]], [[development-backlog]]

## Revision history

- 2026-12-02: personality/principles drafted, structure decided.
- 2026-12-02 (later): fully implemented and running live — see [[session-recap-2026-12-02]].
