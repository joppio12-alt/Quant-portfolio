"""
profiles/profile_2_buffett.py

Profile 2: a discretionary, LLM-driven profile that takes on the Warren
Buffett persona (as documented in the Obsidian vault) and judges tickers
using fundamentals + recent news.

Status: wired to core/fundamentals.py (P/E, P/B from .info, ROE/FCF yield
recomputed from raw statements -- see that module's docstring) and
core/news_feed.py (max_age_hours defaults to 168 = weekly cadence).
Treat its output as an experiment, not a validated signal -- there is
no backtest for this profile and there never fully will be (see
"Validation limitation" in the vault note).

Evaluation is framed differently depending on whether the ticker is
currently held: a held ticker gets its real position context (shares,
entry price/date, current price, unrealized %) and is asked an EXIT
question (HOLD or SELL); a ticker not held is asked an ENTRY question
(BUY or SKIP). This keeps the decision schema mapped 1:1 to what
profiles/profile_2_runner.py can actually act on, and -- more
importantly -- means the model is actually told what it already owns,
rather than reasoning every ticker as if starting from zero.

Requires: pip install anthropic
Requires: ANTHROPIC_API_KEY environment variable set.
Each call to evaluate_ticker() costs real API tokens.
"""

import os
import re
import json
from pathlib import Path

import anthropic

from core.news_feed import fetch_news_for_tickers, fetch_general_market_news
from core.fundamentals import fetch_fundamentals

PERSONA_PATH = Path(r"C:\Users\Job\Desktop\Quant-portfolio\TradingVault\Trader Profiles\Profile 2 - Warren Buffett.md")

MODEL = "claude-sonnet-5"


def load_persona(path=PERSONA_PATH):
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    cleaned = [ln for ln in lines if not re.match(r"^\(Obsidian vault", ln.strip())]
    return "\n".join(cleaned).strip()


def _format_news_digest(ticker_news, general_news):
    lines = []
    if ticker_news:
        lines.append("Recent headlines for this ticker:")
        for item in ticker_news[:10]:
            lines.append(f"- {item.title} ({item.source})")
    else:
        lines.append("No recent ticker-specific headlines found.")

    lines.append("")
    if general_news:
        lines.append("Recent general market/macro headlines:")
        for item in general_news[:10]:
            lines.append(f"- {item.title} ({item.source})")

    return "\n".join(lines)


def _format_fundamentals(fundamentals):
    def fmt(value):
        return f"{value:.4f}" if value is not None else "not available"

    return (
        f"P/E: {fmt(fundamentals.pe)}\n"
        f"P/B: {fmt(fundamentals.pb)}\n"
        f"ROE: {fmt(fundamentals.roe)}\n"
        f"Debt/Equity: {fmt(fundamentals.debt_to_equity)}\n"
        f"FCF yield: {fmt(fundamentals.fcf_yield)}\n"
        f"Earnings growth: {fmt(fundamentals.earnings_growth)}"
    )


def build_user_prompt(ticker, ticker_news, general_news, fundamentals, holding=None):
    news_digest = _format_news_digest(ticker_news, general_news)
    fundamentals_text = _format_fundamentals(fundamentals)

    if holding:
        position_context = (
            f"You currently hold {holding['shares']} shares of {ticker}, bought at "
            f"{holding['entry_price']:.2f} on {holding['entry_date']} (current price "
            f"{holding['current_price']:.2f}, unrealized {holding['unrealized_pct']:+.1f}%). "
            f"This is an EXIT decision, not an entry decision: has your original thesis "
            f"broken, or does the business still deserve ownership at today's price?"
        )
        decision_line = '"decision": "HOLD" | "SELL",'
        decision_note = (
            "Use HOLD if the original thesis is intact and you'd keep owning this. "
            "Use SELL only if you'd genuinely exit the entire position today -- a real "
            "thesis break, not a vague dip in enthusiasm."
        )
    else:
        position_context = (
            f"You do not currently hold {ticker}. This is an ENTRY decision: is this "
            f"a business you'd want to become a part-owner of at today's price?"
        )
        decision_line = '"decision": "BUY" | "SKIP",'
        decision_note = (
            "Use SKIP if you don't have enough information to form a real judgment, "
            "or if the business or price doesn't meet your own bar -- do not guess "
            "just to produce an answer."
        )

    return f"""You are evaluating the ticker {ticker}.

{position_context}

Fundamentals (P/E and P/B from market data; ROE and FCF yield
independently recomputed from raw financial statements, not taken from
a precomputed field -- see core/fundamentals.py for why):
{fundamentals_text}

{news_digest}

Decide based on your own stated principles: circle of competence, moat,
management quality, margin of safety, long-run earning power -- not
short-term sentiment. Any field above marked "not available" means real
data genuinely doesn't exist for it right now; decide whether that gap
is disqualifying on its own.

Respond with ONLY a JSON object in this exact shape, no other text, no
markdown code fences:
{{
  "ticker": "{ticker}",
  {decision_line}
  "confidence": "low" | "medium" | "high",
  "reasoning": "2-4 sentences, in character, explaining the decision"
}}

{decision_note}
"""


def evaluate_ticker(ticker, client=None, persona_text=None, max_age_hours=168, holding=None):
    client = client or anthropic.Anthropic()
    persona_text = persona_text or load_persona()

    ticker_news = fetch_news_for_tickers([ticker], max_age_hours=max_age_hours)
    general_news = fetch_general_market_news(max_age_hours=max_age_hours)
    fundamentals = fetch_fundamentals(ticker)

    user_prompt = build_user_prompt(ticker, ticker_news, general_news, fundamentals, holding=holding)

    text_blocks = []
    for attempt, tokens in enumerate([1024, 2048], start=1):
        response = client.messages.create(
            model=MODEL,
            max_tokens=tokens,
            thinking={"type": "disabled"},
            system=persona_text,
            messages=[{"role": "user", "content": user_prompt}],
        )
        text_blocks = [block.text for block in response.content if block.type == "text"]
        if text_blocks:
            break
        print(f"  WARNING: attempt {attempt} for {ticker} returned no text block "
              f"(got: {[b.type for b in response.content]}){' -- retrying' if attempt == 1 else ''}")

    if not text_blocks:
        return {"ticker": ticker, "decision": "SKIP", "confidence": "low",
                 "reasoning": "no text block returned after retry"}

    raw_text = text_blocks[0].strip()
    raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text).strip()
    raw_text = re.sub(r",(\s*})", r"\1", raw_text)  # strip trailing comma before closing brace
    raw_text = re.sub(r";(\s*})", r"\1", raw_text)  # strip trailing semicolon before closing brace

    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        print(f"  WARNING: could not parse JSON response for {ticker}, raw output:")
        print(f"  {raw_text}")
        return {"ticker": ticker, "decision": "SKIP", "confidence": "low",
                 "reasoning": "unparseable model response"}


if __name__ == "__main__":
    from core.daily_runner import load_latest_universe
    from profiles.profile_2_screener import screen_tickers

    universe = load_latest_universe()
    all_tickers = list(set(universe["europe"] + universe["global"]))

    print(f"Screening {len(all_tickers)} tickers (zero-token)...\n")
    flagged = screen_tickers(all_tickers)
    print(f"\nScreener flagged {len(flagged)} tickers for full review: {flagged}\n")

    client = anthropic.Anthropic()
    persona_text = load_persona()

    results = []
    for ticker in flagged:
        print(f"Evaluating {ticker}...")
        result = evaluate_ticker(ticker, client=client, persona_text=persona_text)
        print(json.dumps(result, indent=2))
        results.append(result)
        print()

    print("\n=== Summary ===")
    for r in results:
        print(f"  {r['ticker']}: {r['decision']} ({r['confidence']}) - {r['reasoning'][:100]}")