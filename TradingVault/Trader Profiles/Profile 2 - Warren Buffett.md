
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

## Engineering dependencies (not yet built)

Three things this profile needs that don't exist in the project yet:

1. **Fundamentals data source** — `price_cache.py` only ever pulled OHLC prices. Needs P/E, P/B, ROE, debt/equity, FCF, earnings history per ticker (yfinance's `Ticker.info`/`.financials` can get some of this, with real reliability caveats, or a dedicated fundamentals API).
2. **A programmatic news feed** — the engine has never touched news. Running unattended and daily (like `daily_runner.py`) means a news API wired into the script itself, not ad-hoc web search in a chat session.
3. **LLM-calling infrastructure inside the script** — "automatic like daily_runner" means the Python script calls an LLM (Anthropic API, with a key and real per-call cost) to get Buffett's judgment each day. This is a new category of dependency for a project that's otherwise 100% deterministic, free Python.

## Validation limitation (important, flagged honestly)

Profile 1 got a real 15-year backtest because its rules are deterministic — same input, same output, every time. Profile 2 can't be validated the same way: there's no good point-in-time historical news feed to replay, and an LLM's judgment on identical inputs isn't guaranteed stable run to run. Profile 2 will be a **live, forward-only experiment**, not a backtested strategy. Worth saying explicitly in any writeup — it's an honest and interesting distinction (systematic/backtestable vs. discretionary/LLM-judgment), not a weakness to hide.

## Revision history

- 2026-12-02: personality/principles drafted, structure decided, status set to "concept only." Engineering (fundamentals source, news source, LLM automation) deliberately deferred and scoped out separately.