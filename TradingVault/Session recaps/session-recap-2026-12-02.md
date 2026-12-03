
# Dev Session Recap — 2026-12-02

Related notes: [[Profile 1 - Trend Momentum]], [[Profile 2 - Warren Buffett]], [[development-backlog]], [[session-recap-2026-11-26]]

Full build-out of Profile 2 (Buffett) into a real, runnable weekly engine, plus a vault-logging feature shared by both profiles, several real bugs found and fixed from actual live runs (not hypothetical), and a git commit/push of everything.

## Vault logging (both profiles)

New shared module `core/vault_log.py` (`write_vault_log(scenario, profile_name, lines, as_of=None)`), called from both `daily_runner.py` (Profile 1) and `profiles/profile_2_runner.py` (Profile 2) — but **only inside the commit (`y`) branch**, never on a discarded test run, matching the existing commit/discard safety discipline already used for the portfolio JSON and CSV log. Profile 1's note summarizes exits/entries/rotations; Profile 2's note includes the full LLM reasoning for every ticker evaluated that cycle, not just the ones acted on. Notes write to `TradingVault/Scenarios/<Profile Name>/<scenario>/<date>.md` — nested by profile (not flat) so the Obsidian file tree shows which profile owns which scenario at a glance; this required manually moving the first day's notes (written before the nesting fix) into the new structure.

## Real runs executed this session

- **Profile 1**, both `scenario_1` and `scenario_2`: ran twice (once before, once after the vault-nesting fix). Both times: 24 raw entry candidates, 0 shortlisted, no exits, committed cleanly. Confirms the vault-logging feature works end to end for Profile 1.
- **Profile 2, `profile2_fresh`** (clean €25,000 start): screener flagged `['PDD', 'CL', 'IT', 'MCD', 'DELL', 'GDDY', 'BNP.PA', 'STT', 'COF', 'LVS']`. Only STT came back as a usable BUY (medium confidence) — bought 121 shares @ €153.69 = €18,596.44, **≈74% of total portfolio in a single trade**. This is what triggered the position-cap fix below.
- **Profile 2, `profile2_holdings`** (22 real DEGIRO positions seeded): same screener flags, evaluated 32 tickers total (10 flagged + 22 held). No sells, no buys executed this cycle — see the `MAX_POSITIONS` finding below for why buys were blocked.

## Bugs found from real output (not theoretical)

1. **Malformed JSON — trailing semicolon.** BNP.PA's real response had a stray `;` right before the closing `}` (`"...elsewhere.";\n}`), which the existing cleanup (markdown fences, trailing commas) didn't catch. The response fell through to `SKIP (low): unparseable model response`, silently discarding a real `BUY (medium)` decision. **Fixed** with one more regex in `profile_2_buffett.py`: `re.sub(r";(\s*})", r"\1", raw_text)`.
2. **`MAX_POSITIONS` cap silently zeroing out all buys for `profile2_holdings`.** That scenario starts already holding 22 positions — far above `MAX_POSITIONS=6` — so `available_slots = 6 - 22 = -16`, and `buy_candidates[:max(0, -16)]` always slices to empty. Real BUY decisions (BNP.PA, STT) were discarded before sizing ever ran, and the printed "no BUY candidates" message was misleading about the real cause. **Decision (explicit, not a code fix):** leave the cap as-is. `profile2_holdings` is now intentionally a sell-signal-only test until manually trimmed below the cap — the user's call, not treated as a bug to patch.
3. **The deeper root cause of "no SELLs ever fire": the prompt never told the model it already owned a ticker.** Every evaluation, held or not, used identical framing ("You are evaluating the ticker X for a potential position"), so the model reasoned every single ticker as a from-zero entry decision. This explains both why already-held tickers like AD.AS/GOOGL/SHELL.AS came back `BUY` instead of `HOLD`, and why SELL never naturally fired despite being a valid schema option. **Fixed**: `build_user_prompt()` now takes a `holding` dict (shares, entry price/date, current price, unrealized %) and branches the prompt and the decision schema itself — held tickers get `HOLD`/`SELL` only, non-held tickers get `BUY`/`SKIP` only. `profile_2_runner.py` now fetches price data before the evaluation loop (not after) so it can build this context, and looks up each held ticker's real position from `portfolio_state["positions"]`.
4. **Stale persona status text was being fed into every real LLM call.** The Warren Buffett vault note still opened with "Status: concept only, not yet implemented..." — and `load_persona()` only strips lines starting with `(Obsidian vault`, so that paragraph (and the "Engineering dependencies" section) was part of the system prompt on every real evaluation run this session, including the two full cycles above. **Fixed manually in the vault note** (confirmed by the user), not in code — this is a content fix, not a logic fix.

## Design change: per-position cap

Added `MAX_POSITION_PCT = 0.30` to `profile_2_runner.py` — no single new BUY can exceed 30% of total portfolio value in one purchase, directly motivated by STT's 74%-in-one-trade outcome above. Rationale: real Buffett-style concentration is built gradually over many purchases across months/years, never committed to one name in a single trade. Excess investable cash from a capped allocation simply stays as cash that cycle rather than being forced elsewhere — consistent with the "patient, not forced to deploy capital" framing already in the persona.

## Housekeeping

- Removed the per-ticker `print(f"  [{i}/{len(tickers)}] fetching {ticker}...")` progress line from `profile_2_screener.py` at the user's request — screening the full 587-ticker universe now runs quietly until the ranked results print.
- VS Code explorer cleanup (`.vscode/settings.json` with `files.exclude` + `explorer.fileNesting`) was proposed but **not applied** — user decided to leave the explorer as-is.
- Clarified a user-side CLI mistake: `daily_runner.py`'s `--profile` flag only accepts the literal `profile_1`, not `1`.

## Git

Two commits pushed to `origin/main` this session:
- `c8a74d5` — all new Profile 2 code (`fundamentals.py`, `news_feed.py`, `real_holdings.py`, `seed_profile2_holdings.py`, `vault_log.py`, `profile_2_buffett.py`, `profile_2_runner.py`, `profile_2_screener.py`) plus modified `daily_runner.py`/`portfolio.py`/`seed_scenario_2.py`, plus the kept `verify_fundamentals.py`/`verify_news_feed.py` audit scripts.
- `7c0305d` — the Obsidian vault itself (`TradingVault/`) tracked in git for the first time: `Trader Profiles/` and the first `Scenarios/` notes from today's real runs, with `TradingVault/.obsidian/` excluded via `.gitignore`.

## Known limitations carried forward

- `profile2_holdings`'s `entry_price` reflects seed-time price, not real historical DEGIRO cost basis — the model's "unrealized %" reasoning doesn't reflect true P&L yet (see [[development-backlog]] item 3b).
- `profile2_holdings` can currently only sell, never buy, until trimmed below `MAX_POSITIONS=6` (explicit decision, not a bug).
- Standing instruction reaffirmed this session: never suggest a rerun that costs tokens unless the user asks for it first.

## Pending / not yet done

- The real "Monday cycle" run with all of today's fixes in place hasn't happened yet — today's runs were done under the pre-fix code for the JSON/holding-context issues (fixed afterward based on what those runs revealed).
- Windows Task Scheduler automation — still deferred, running manually by choice.
- Live dashboard, report-structure backlog items — untouched this session.
