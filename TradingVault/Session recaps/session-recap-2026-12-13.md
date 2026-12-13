# Session recap — 2026-12-13 (Profile 3 sizing investigation)

## Context

Continuing from 2026-12-10's rebalance-event-gating fix (CAGR -10.62% → -0.75%/+0.19% depending on exact day). This session's goal: figure out why Profile 3 still trails both benchmarks heavily despite that fix, using the project's own research docs rather than guessing, and following a pre-agreed rule — if a fix doesn't clear a bar set *in advance*, treat the underlying hypothesis as wrong/incomplete, not the parameter as mistuned.

## What was built

**`profiles/profile_3/backtester.py`** — added a `sizing_mode` parameter to `replay_profile3` with four values, all run against the identical loaded data/sleeve membership timeline so only the sizing layer differs:
- `"hrp"` — the live mechanism (regime-aware HRP, 5% cap, continuous rebalance-event-gated trims/top-ups).
- `"hrp_no_cap"` — same, but `max_position_weight=1.0` (isolates the 5% cap's own effect).
- `"hrp_no_trim"` — same HRP weighting + cap, but a winner is never trimmed down (only new entries/top-ups still happen on a rebalance event) — isolates continuous trimming's own effect.
- `"equal_weight"` — naive control: flat 1/K split across the top-K tickers (K = 1/MAX_POSITION_WEIGHT ≈ 20) ranked by `combine_sleeves()`'s own naive weight, bought once, never resized, only sold in full when a sleeve drops it.

Found and fixed a real bug along the way: the first `equal_weight` implementation split cash across the *entire* combined sleeve membership (often 100+ names), which made every trade too small to clear the flat-EUR transaction-cost filter (`MIN_TRADE_VALUE`/`MAX_FEE_RATIO` in `runner.py`) — that produced 0 entries, 0 exits, flat starting cash for the whole 3.8-year backtest, which looked like "no selection edge" but was actually "never traded at all." Fixed by restricting equal-weight to the same top-K position count HRP actually funds, so trade sizes are comparable.

`run_selection_vs_sizing_comparison()` / `print_selection_vs_sizing_comparison()` run all four modes back to back against one data load and print a decomposition.

**`profiles/profile_3/runner.py`** — added `REBALANCE_BAND_PCT = 0.25`, a drift-threshold "no-trade band" in `compute_trims`/`compute_topup_candidates`: a position is only actually resized if its current weight has drifted from the fresh HRP target by more than 25% (relative) — otherwise left alone, even on an otherwise-qualifying rebalance-event cycle. This is a second, per-ticker gate layered on top of the existing per-cycle rebalance-event gate (unchanged). Grounded in the project's own `profile-3-quant-research.md` (Flint & Vermaak: momentum benefits from deviation-triggered rebalancing over fixed-interval), and the "5/25" institutional rebalancing convention's relative-drift half (the 5-percentage-point absolute half doesn't translate to Profile 3's ~5%-cap position sizes).

**Neither file has been committed to git yet** — both exist only as of this session's work, on top of the last commit `144fc3b`.

## Key empirical findings (two backtest runs, 2026-12-11 and 2026-12-13, ~3.8yr window ending at each run's "today")

| sizing_mode | CAGR | Max DD | Sharpe | Trims |
|---|---|---|---|---|
| `hrp` (live) | 0.19% → 1.35% (after drift band) | -12.07% → -11.08% | 0.06 → 0.21 | 886 → 832 |
| `hrp_no_cap` | -0.69% → 1.42% | -14.15% → -13.36% | -0.04 → 0.21 | 799 → 748 |
| `hrp_no_trim` | 8.94% → 8.67% | -10.20% → -10.65% | 0.96 → 0.92 | 0 → 0 |
| `equal_weight` (top-K, never resized) | 19.82% → 19.64% | -30.33% → -29.89% | 0.99 → 0.97 | 0 → 0 |
| Benchmark (europe) | 12.64% / 12.41% | -16.59% | 0.86 / 0.85 | — |
| Benchmark (global) | 17.63% / 17.72% | -23.03% | 1.08 / 1.09 | — |

**Confirmed: stock selection is good.** `equal_weight`'s 19.6-19.8% CAGR beats both benchmarks outright on the same picks, same membership timeline, same transaction-cost model — the four sleeves are finding real winners.

**Confirmed: the 5% position cap is not the problem.** Removing it (`hrp_no_cap`) barely moves the result either run (-0.88pp, then +0.07pp) — noise-level, not a real effect.

**Confirmed: continuous risk-parity trimming is a major, real drag.** Disabling it alone (`hrp_no_trim`) recovered +8.75pp then +7.32pp of CAGR — a large, repeatable effect, and the resulting Sharpe (0.92-0.96) and drawdown (better than both benchmarks) show it's a genuinely good risk-adjusted number, not just "line go up."

**The drift-band fix did NOT clear the pre-agreed bar.** It only recovered +1.16pp of live `hrp`'s CAGR (0.19%→1.35%), nowhere near `hrp_no_trim`'s demonstrated 8.67-8.94% ceiling. Trim count barely dropped (886→832, ~6%), meaning most executed trims clear a 25%-relative-drift bar easily — the day-to-day HRP weight solution is swinging by *more* than 25% routinely, not hovering just under it. This is evidence of real instability in the regime-aware HRP mechanism itself, not a mistuned threshold — raising the band further would be parameter-chasing against this one backtest, which we explicitly ruled out as a method.

**Residual, still-unexplained gap:** `hrp_no_trim` (8.67-8.94%) still trails `equal_weight` (19.6-19.8%) by ~10.7-10.9pp even with trimming fully disabled. Working theory, not yet tested: risk-parity sizing doesn't just sell winners down over time, it likely also *assigns them less capital to begin with* (HRP structurally downweights higher-volatility names, which the momentum sleeve's winners disproportionately are) — a different mechanism from trimming, untouched by the drift-band fix.

## Open candidate root causes for the trim-count finding (not yet tested)

1. **HRP's global recursive-bisection resolve may be oversensitive to membership churn.** With four independently-clocked sleeves, a rebalance event (any sleeve's own clock firing) likely happens often; each time, even one ticker entering/leaving the combined membership forces a full HRP resolve over the new asset set, which can reshuffle weights for completely unrelated, unchanged positions as a side effect of the clustering structure shifting.
2. **The daily HMM regime refit may itself be unstable day to day** — refitting a 2-state Markov-switching model from scratch on a heavily overlapping 2-year window could converge to meaningfully different state estimates on nearly identical data (a known EM/local-optimum sensitivity — consistent with why the degenerate-state guard existed in the first place).

Neither has been measured yet. The natural next step (not yet done, user chose to pause here) is to instrument the backtest to measure the actual drift-ratio distribution on trims that still fire, and whether large swings cluster on membership-change cycles vs. regime-confirmed cycles, to tell these two apart before writing any further fix.

## Decision point / where this is left

User correctly pushed back twice this session: (1) ending a multi-year backtest below starting cash (`hrp_no_cap`: 24,316 vs 25,000 start) is a real loss, not "lagging a bull market" — a framing correction worth remembering; (2) pre-committed, before seeing the drift-band result, to treat a result that doesn't clear a real bar as evidence the *hypothesis* (regime-aware HRP/risk-parity sizing as currently built) may be wrong, not just under-tuned — and then held to that when the result came back weak, rather than rationalizing it.

Given the drift-band fix didn't clear that bar, the user chose to **stop and think it over** rather than push into further diagnosis or a redesign immediately. Two directions were on the table and remain open for next session:
- Instrument the backtest to find the actual root cause (membership-churn sensitivity vs. HMM refit instability) before changing anything else.
- Pivot the sizing approach itself — e.g. a conviction-weighted blend with risk-parity instead of pure risk-parity, so a strongly-signaled winner isn't purely at the mercy of volatility-based downweighting.

## Pending for next session

- Decide instrumentation vs. redesign (above) and proceed.
- Commit `profiles/profile_3/backtester.py` (sizing_mode decomposition feature) and `profiles/profile_3/runner.py` (REBALANCE_BAND_PCT drift gate) to git — neither is committed yet.
- `claude/development-backlog.md` is still stale (describes Profile 3 as weekly-cadence, predates all of this week's fixes).
- Profile 4/5 persona direction (Macro Allocator / Skeptic-short-seller / Event-Driven / Deep-Value-Contrarian sketches) still undecided from earlier sessions.
