# Session Recap — 2026-12-07

## What happened today

**Live runs:** Ran all live scenarios across all three profiles — Profile 1 (`scenario_1`, `scenario_2`), Profile 2 (`profile2_fresh`, `profile2_holdings`), Profile 3 (`profile3_fresh`, `profile3_holdings`). All confirmed healthy and committed, except where noted below.

**Bugs found and fixed:**

1. **Mark-to-market valuation bug** (all three profiles). `total_invested()` (cost basis) was being used not just for display but for actual sizing decisions — most severely in Profile 3, which re-targets every held position's size every cycle off "portfolio value." Fixed by adding `current_value()`/`unrealized_pnl()` to `core/portfolio.py` (true mark-to-market via live price data, falling back to cost basis if unavailable) and switching every sizing call site. `core/vault_log.py` and the daily CSV log (`core/daily_runner.py`) now also report real mark-to-market value and unrealized P&L (new `market_value`/`unrealized_pnl` columns, migrated safely so old rows just get blank values).

2. **Profile 2 JSON-parsing bug** — the Buffett persona model doesn't always return strictly valid JSON (unterminated strings, stray quotes, self-correction producing two JSON blocks). This was silently discarding real decisions as "unparseable" — concretely cost a real BUY signal on STT in `profile2_holdings` this week. Fixed with a two-stage tolerant parser (`_extract_last_json_block` + `_repair_and_parse` in `profiles/profile_2/strategy.py`). Confirmed fixed on re-run.

**Features built:**

3. **Profile 2 ADD/TRIM** — held tickers can now get ADD/HOLD/TRIM/SELL instead of just HOLD/SELL. Model only states direction + confidence; sizing is mechanical. TRIM executes unconditionally, sized via `TRIM_TARGET_FRACTION` (high→50%, medium→75% of current shares), grounded in the persona's own margin-of-safety principle. ADD competes for the same cash pool as new BUYs but is exempt from the `MAX_POSITIONS` cap (left at 6, by explicit decision — `profile2_holdings` should sell down through genuine conviction loss before opening brand-new names, which ADD doesn't interfere with).

4. **Profile 1 pyramid-ADD** — a currently-held ticker firing a fresh entry signal now triggers an auto-approved pyramid add (same ATR-based 1%-risk sizing as any new entry), exempt from `max_positions`/sector cap but still cash-gated. Deliberately NOT paired with a TRIM — Profile 1's own documented philosophy ("a broken trend is evidence of being wrong, not a dip to average into") rules that out. A dormant `compute_volatility_trim_target()` stub was added to `profiles/profile_1/strategy.py` for possible future use, but is not wired in anywhere. No cap on pyramid count (explicit decision — each add is independently risk-sized, so cash reserve + per-add sizing naturally throttle growth).

**Verified live:** Dry-run of today's Profile 1 cycle confirmed the pyramid mechanism works end-to-end — JNJ (already held in `scenario_2`) fired a fresh signal and was auto-added to (+21 shares @ 248.11) without needing a separate confirm step or tripping any cap. Discarded (not committed) since it was just a verification run.

**Housekeeping:** Fixed a one-line test break (`select_shortlist` now returns a 3-tuple). Updated `claude/profile-3-implementation-progress.md` (new Stage 6 section) and `claude/development-backlog.md` (added a new backlog item: character/persona planning for Profile 4 and Profile 5, slotted between the dashboard and multi-profile-execution items; refreshed the stale "Status" section to reflect Profile 2/3 both being live).

## Committed

`b1bf967` — mark-to-market fix, Profile 2 ADD/TRIM, Profile 1 pyramid-ADD, test fix, dated vault scenario notes. Pushed to `origin/main`.

## Next up

- **Profile 4 & 5 persona planning** (new backlog item, not started) — brief character/philosophy sketches before any engineering, with a first guess at engineering dependencies each would need. Some candidate directions discussed: macro/global-asset-allocation, event-driven/special-situations, deep-value/contrarian, short-only/skeptic.
- **Stage 5 — Profile 3 backtester integration** (walk-forward validation) — not started.
- **Windows Task Scheduler automation** — get all three profiles' runners firing on a schedule instead of by hand — not started.
- **Live dashboard** — not started.
- **Report structure** — not started.
- Obsidian vault mirroring of the trader-profile docs/scenario notes onto the actual vault is still a manual step on your end.

Neither the Profile 2 ADD/TRIM nor the Profile 1 pyramid-ADD feature will be live-exercised again until their next real scheduled run (Profile 2 weekly — next Monday; Profile 1 daily).
