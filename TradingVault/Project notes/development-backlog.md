
# Development Backlog — Post Profile-1-Tuning

Items identified as "up next" once the daily automated engine is running. Update this doc as items are picked up / completed rather than letting it go stale.

## 1. Obsidian vault — trader profiles / trade journal

**Largely done as of 2026-12-02.** Structure: `Trader Profiles/` (one note per strategy — see [[Profile 1 - Trend Momentum]] and [[Profile 2 - Warren Buffett]]), `Scenarios/<Profile Name>/<scenario>/<date>.md` (nested by profile, written automatically by `core/vault_log.py` on every confirmed commit — never on a discarded test run), `_templates/`. Both trader profiles are in the vault and reflect the live implementation. Scenario notes are now generated automatically by `daily_runner.py` (Profile 1) and `profiles/profile_2_runner.py` (Profile 2) on every real commit, including Profile 2's full per-ticker reasoning.

## 2. Live dashboard interface

A visual, aesthetically considered dashboard for monitoring the running portfolio(s) over time — equity curve, open positions, recent trades/rotations, exit-reason breakdown, drawdown, etc. Not started. Worth deciding early whether this is a local tool, a simple local web app, or something else, and how it reads data (from the same portfolio_state files / trade logs the daily runner produces).

## 3. Multi-profile parallel execution

**Both profiles are now live.** Profile 1 (trend/momentum, technical-rules-based) runs on `scenario_1`/`scenario_2`. Profile 2 (Warren Buffett, fundamentals + news + LLM-judgment-based) is implemented and running on `profile2_fresh`/`profile2_holdings` — see `profiles/profile_2_runner.py`, `profiles/profile_2_screener.py`, `profiles/profile_2_buffett.py`, `core/fundamentals.py`, `core/news_feed.py`. The two profiles use separate scenario namespaces by convention (never overlapping), and their cash pools are fully isolated (separate portfolio JSON files per scenario) — no shared-pool logic was needed.

### 3b. Profile 2 (Buffett) — open design items

- `profile2_holdings` starts pre-seeded with 22 real DEGIRO positions, far above `MAX_POSITIONS=6`. Deliberate decision (2026-12-02): leave the cap as-is rather than special-case it, so this scenario can only sell from here, never buy, until trimmed below the cap — treated as an intentional "what would Buffett trim" test, not a bug.
- `profile2_holdings`'s seeded `entry_price` is the market price at seed time, not the real historical DEGIRO purchase price (no price data exists in `core/real_holdings.py`, only ticker/shares/region) — so the "unrealized %" the persona sees in its exit reasoning doesn't reflect true P&L yet, just drift since seeding.
- Still can't be backtested the way Profile 1 was (no point-in-time historical news feed, non-deterministic LLM judgment) — remains a live, forward-only experiment by design, not a validated systematic strategy.

## 4. Report structure

A defined format for what gets reported after each run (and/or periodically — weekly/monthly) — what a "report" actually contains, cadence, and whether it's for your own tracking, a future CV presentation, or both. Connects to the dashboard work and to the daily automation logging already running (see [[quant-backtest-findings]] and [[profile-1-final-spec]]) — the daily run's log output is a natural first input to this, so the two should stay consistent rather than diverging. The Obsidian vault logging (item 1) is a first real step toward this for both profiles.

## 5. Windows Task Scheduler automation

Set up a fixed daily/weekly run time so `daily_runner.py` and `profile_2_runner.py` fire on their own instead of being run by hand. Discussed early on, explicitly recommended over a boot-trigger; not yet implemented — currently running manually by choice ("I will run the runner manually for now").

## Status

Daily engine is live and fully automated (single commit/discard gate, no per-trade prompts) across `scenario_1`/`scenario_2` (Profile 1) and `profile2_fresh`/`profile2_holdings` (Profile 2). Obsidian vault documentation (trader profiles + per-run scenario notes with full reasoning) is live and committed to git alongside the code. Everything else above remains open.
