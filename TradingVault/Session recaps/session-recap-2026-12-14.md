# Session recap — 2026-12-14

## Profile 3: sizing instability resolved (as a documented workaround), cadence reverted to weekly

Picked up from `claude/session-recap-2026-12-13.md`, where the drift-band fix had failed to clear the pre-agreed bar and the user chose to stop and think it over rather than guess at another parameter.

**Decision taken this session**: rather than keep instrumenting to find the exact root cause of the HRP/regime weight instability, trimming was switched off entirely in the live code (`profiles/profile_3/runner.py`'s `ENABLE_TRIMMING = False`) as a deliberate, documented, temporary simplification — a winner is only ever sold in full on exit, never sold down while still held. The backtester gained a matching `hrp_entry_only` sizing_mode (HRP sizes a new position at entry only, never trims or tops up afterward) plus `--modes`/`--step` CLI flags, so any single sizing_mode/cadence combination could be tested in isolation instead of always running the full four-way daily comparison (~7 hours).

**Cadence re-investigation.** A `hrp_entry_only` weekly-step run came back identical to `hrp_no_trim` at weekly step (same CAGR, same entry/exit counts, zero top-ups in both) — confirming top-ups simply never fired in this window at weekly cadence, not that they're inherently safe or unsafe; the condition for a top-up (HRP's target for an already-held ticker rising further above its entry-sized weight) is narrower than it first sounds, since `compute_new_buy_candidates` already sizes new entries at their full target weight.

Comparing `hrp_no_trim` at daily vs. weekly step directly (same sizing mode, same ~4-year window) surfaced a second, secondary finding: weekly cadence consistently outperformed daily —

| cap | weekly CAGR / Sharpe / DD | daily CAGR / Sharpe / DD |
|---|---|---|
| 0.05 | 10.28% / 1.05 / -10.54% | 8.39% / 0.89 / -11.30% |
| 0.08 | 9.40% / 0.95 / -11.16% | 7.98% / 0.83 / -12.34% |

Weekly beat daily by ~1.4-1.9pp of CAGR at both cap values tested, with no missed-opportunity cost (weekly actually had more entries/exits than daily over the same window, not fewer — 108/47 vs. 90/41 at cap 0.05). This isn't a perfectly clean cadence-only comparison (each sleeve's own rebalance-clock recognition is itself sampled at the backtest's step, so entry/exit timing shifts slightly between cadences too, not just resizing frequency), but it's consistent with daily cadence adding noise-driven resizing cost without a compensating benefit. It also lines up with the profile's own research (`claude/profile-3-quant-research.md`), which specifies every sleeve's rebalance clock at a monthly scale (momentum ~3mo, value ~3-4mo, quality ~4-5mo, low-vol ~5-6mo) — the 2026-12-10 switch to daily cadence was made to match Profile 1's shared launcher, not because anything in the research called for daily resolution.

**Decision: cadence reverted to weekly.** Since the launcher (`core/run_daily.py`) still invokes every profile's runner daily, `runner.py` gained a real per-scenario staleness gate (`WEEKLY_CADENCE_DAYS = 7`, tracked in `data/profile_3_cache/last_run_<scenario>.json`, written only on commit) rather than relying on a backtester-only setting — most daily invocations now print a skip message and return immediately. `--force` bypasses the gate for a one-off manual run without disturbing the schedule.

**Cap re-tested, reverted.** With cadence settled, a modest position-cap increase (`MAX_POSITION_WEIGHT` 0.05→0.08) was tested as a complementary idea, on the theory that with trimming off, a winner's effective ceiling is now set only at entry/top-up time (nothing resizes it down from organic price growth afterward), so a bigger initial allocation might let winners compound more. Result: 0.08 underperformed 0.05 at both cadences tested (7.98% vs. 8.39% daily; 9.40% vs. 10.28% weekly), on CAGR, Sharpe, and drawdown every single time. Combined with the earlier `hrp_no_cap` full-removal ablation (from the 12-11/12-13 runs) also coming back near-neutral, that's three independent results agreeing the cap isn't the lever worth pulling — reverted to 0.05.

**Drift band re-validated.** `REBALANCE_BAND_PCT=0.25` was built and tuned for daily-cadence noise suppression and never re-checked once cadence moved to weekly and trimming was disabled (leaving it to gate only top-ups in practice). Re-tested by comparing band=0.25 against band=0.0 at the final config (weekly, cap=0.05): 10.28% vs. 10.08% CAGR, 1.05 vs. 1.03 Sharpe, -10.54% vs. -10.63% drawdown — negligible difference, slight edge to keeping 0.25. Left unchanged; the entry/exit count difference between the two runs (108/47 vs. 81/36) was traced to top-ups and new entries competing for the same cash in the same priority queue, not to any instability — when the band allows top-ups through, they displace some new-entry capital, nothing more exotic than that.

**Final live configuration**: weekly cadence (real staleness gate in `runner.py`), 5% position cap (unchanged), trimming disabled (`ENABLE_TRIMMING = False`), 25% drift band (unchanged). Official backtested number for this configuration: CAGR 10.28%, Sharpe 1.05, max drawdown -10.54%, final value 35,706 from a 25,000 start over ~4 years, against benchmarks of 12.23% (Europe) and 17.96% (Global) — behind both on return, with a meaningfully shallower drawdown than either.

**Still open, not treated as settled**: *why* the regime-aware HRP weight solution swings so much day to day in the first place remains unresolved. Two candidate explanations, neither tested directly: (1) HRP's global clustering/recursive-bisection resolve may be oversensitive to any sleeve membership change; (2) the daily HMM regime refit may be unstable on heavily overlapping 2-year windows. The weekly-vs-daily cadence result is suggestive of the second but isn't a clean isolation of it. Tracked as a future improvement in `claude/development-backlog.md` item 7 — re-enabling trimming should wait for an actual fix to one or both of these, not just because the current workaround feels unsatisfying.

**Code changes made**: `profiles/profile_3/backtester.py` (`hrp_entry_only` sizing_mode, `--modes`/`--step` CLI), `profiles/profile_3/runner.py` (`ENABLE_TRIMMING`, weekly staleness gate + `--force` flag), `profiles/profile_3/sizing.py` (`MAX_POSITION_WEIGHT` tested at 0.08, reverted to 0.05 with the test documented in-comment). Not yet committed to git as of this recap — do that once the user has verified the weekly staleness gate works locally.

## Profile 4 and Profile 5: character/persona decided

Four previously-floated candidate directions (Macro Allocator, Event-Driven, Deep-Value/Contrarian, Skeptic/short-seller) were revisited. **Profile 4 = Event-Driven**, four sleeves: post-earnings-announcement drift (PEAD, build-first — reuses existing price/fundamentals infrastructure), merger arbitrage (needs a new M&A-announcement data feed, not yet sourced), spin-off special situations (needs a new corporate-action feed, not yet sourced), and a macro/geopolitical event-study sleeve added during discussion (the one sleeve needing an LLM read rather than clean structured data, since classifying whether a geopolitical development is genuinely market-moving isn't a structured-data problem the way a merger filing is).

**Profile 5 = a statistics-driven options-premium seller**, the deliberately riskiest and most structurally novel of the five profiles — grounded in the volatility risk premium (implied volatility's documented tendency to overstate realized volatility) rather than in either of the real-world sources (a YouTube channel, a public figure's tracked trades) that prompted the idea, since neither's actual methodology could be confirmed from public information. This is the one profile that needs genuinely new infrastructure (options-chain/IV data, strike/expiry position-management, assignment handling, margin modeling) rather than new rules on the existing long-equity chassis Profiles 1-4 all share.

Both directions are documented in full in `claude/trader-profiles/profile-4-event-driven.md` and `claude/trader-profiles/profile-5-options-income.md`, each explicitly flagged as character-decided-but-not-yet-researched — a dedicated research log per profile (mirroring `claude/profile-3-quant-research.md`'s literature-first process) is the agreed next step for each, deferred until the user is ready to pick that up.

`claude/development-backlog.md` updated throughout this session (item 3 records the Profile 4/5 decisions; item 7 records the full Profile 3 cadence/cap/band trail; the Status section reflects the current state of all of it).

## Pending for next session

- Commit `profiles/profile_3/{backtester,runner,sizing}.py` to git once the weekly staleness gate has been verified working locally (first live run should print a skip message if invoked again within 7 days of a commit).
- Root cause of the HRP/regime weight instability remains unresolved (see above) — not blocking, tracked as a future improvement.
- Profile 4 and Profile 5 research logs (literature review, data-sourcing feasibility) — explicitly deferred until the user is ready to start that phase.
