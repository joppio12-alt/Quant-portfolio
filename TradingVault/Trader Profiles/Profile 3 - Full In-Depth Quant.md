# Profile 3 — The Full In-Depth Quant

(Obsidian vault trader-profile note — mirror this exact content into your vault at `Trader Profiles/Profile 3 - Full In-Depth Quant.md`)

## Identity

Where Profile 1 follows one trend signal and Profile 2 reasons qualitatively about businesses, Profile 3 runs a diversified, multi-factor, regime-aware systematic process — closer in spirit to how an institutional quant desk would actually build a long-only equity strategy. It is fully deterministic and rules-based like Profile 1 (no LLM judgment calls, unlike Profile 2), but considerably more sophisticated: instead of one signal and one sizing rule, it blends four independently-evidenced factors and sizes positions by risk contribution rather than by a flat per-trade risk percentage. It has no opinions about individual companies or the news — its "judgment" is entirely the product of which factors it's built from and how they're combined, not any discretionary read of market conditions.

## Core principles

- **Diversify across factors, not just assets.** A single factor (even a well-evidenced one like momentum) has a crash profile a quant should respect. Value, quality, momentum, and low-volatility are blended because each is backed by its own independent body of literature, and their blend is more robust than any one alone.
- **Mix, don't integrate.** Each factor is its own sleeve with its own rank and its own rebalance clock, combined at the portfolio level — not collapsed into one composite score. At this project's universe size (587 tickers), mixing is better evidenced on turnover, diversification, and net-of-cost performance than forcing everything onto one shared score and schedule.
- **Risk contribution, not just position count, drives sizing.** Positions are sized by Equal Risk Contribution (full ERC/HRP), not flat per-trade risk or naive inverse-volatility — each held name contributes an equal share of portfolio risk, accounting for correlation between holdings, not just each name's own volatility in isolation.
- **Respect regime, but earn the complexity.** The covariance matrix behind sizing is a probability-weighted blend across a simple 2-state regime model, using only real-time-safe (filtered) probabilities — never a smoothed, look-ahead-contaminated estimate, and never a hard binary switch. Added sophistication (3+ states, ML-based prediction, multi-period optimization) was tested against in the research and consistently failed to clearly pay for itself — so it's deliberately left out. Simplicity that has an evidenced result beats complexity that doesn't.
- **Momentum gets a crash brake; nothing else does.** Momentum is the one factor in this set with a well-documented, well-understood crash mode (sharp market rebounds after a bear market), so it alone gets a rule-based crash indicator that can flip its sign and scale its size. Value, quality, and low-volatility don't have the same evidenced on/off trigger, so they aren't given one — adding a switch without evidence behind it would be false sophistication.
- **Trade the signal, not the whole rebalance, at once.** When a sleeve's rebalance date arrives, trades are executed in priority order (strongest/most time-decayed signals first), not by moving every position to its new target simultaneously — this retains more of each factor's premium per unit of turnover.
- **A record of restraint is as important as a record of what's built.** Every piece of complexity that didn't make it into this design (general HMM regime-switching, a standalone detect-and-abstain regime gate, ex-ante ML regime prediction, multi-period portfolio optimization, pairs trading) was evaluated against real evidence and set aside for a documented reason, not skipped by default.

## What this profile looks at

- **Value** and **quality**: fundamentals from `core/fundamentals.py` (P/E, P/B, ROE, debt/equity, FCF yield, earnings growth consistency) — the same data Profile 2 already pulls.
- **Momentum**: 12-month cumulative return formation, skipping the most recent month, held for roughly 3 months before the sleeve re-ranks (the "12-2" convention). Subject to the Dierkes & Krupski crash indicator before entering the cross-sectional rank.
- **Low-volatility**: trailing 252-day realized volatility of daily returns (S&P Dow Jones methodology) — new to the codebase, not yet computed anywhere.
- **Regime state**: a 2-state Markov-switching model over market/factor returns, used only to build a probability-weighted covariance matrix for sizing — not surfaced as a standalone buy/sell signal.
- Explicitly NOT: news, qualitative judgment, single-indicator technical signals (RSI/MACD/ADX as used by Profile 1 are not part of this profile's ranking logic, though the underlying price data pipeline is shared).

## Engineering dependencies (not yet built)

Everything here is new relative to Profiles 1 and 2:

1. **Low-volatility factor computation** — trailing 252-day realized vol per ticker, nothing in the codebase computes this yet.
2. **Cross-sectional ranking across 587 tickers, per sleeve** — Profile 1 and 2 both evaluate single tickers against entry rules; Profile 3 needs to rank the whole universe (or an eligible subset) on each factor and track four independent sleeves with four independent rebalance clocks.
3. **A risk-parity/HRP solver** — `PyPortfolioOpt`'s `HRPOpt` or `Riskfolio-Lib`'s direct ERC solver, neither currently a project dependency.
4. **A Markov-switching regime model** — `hmmlearn` or `statsmodels.tsa.regime_switching`, estimated on an appropriate return series (market or factor returns), producing filtered (not smoothed) transition probabilities for the regime-weighted covariance step. New statistical machinery, not currently in the project.
5. **Per-sleeve rebalance scheduling inside the daily runner** — `core/daily_runner.py` currently runs one shared daily cycle for Profile 1; Profile 3 needs each sleeve to track its own last-rebalanced date and only refresh target weights when its own interval has elapsed, while still recomputing raw signals every cycle.
6. **Priority-best trade execution** — when a sleeve rebalances, trades need to be sequenced by signal strength/decay rather than executed as a simultaneous full rebalance.

## Validation approach

Unlike Profile 2, this profile is fully deterministic and backtestable the same way Profile 1 was — same inputs will always produce the same outputs, so a proper historical backtest (and ideally a walk-forward parameter validation, as was done for Profile 1) is expected and should be run before going live, not skipped the way it had to be for Profile 2's LLM-judgment design.

## Revision history

- 2026-12-03: research and design phase completed across two sessions — direction (multi-factor ranking + risk-parity sizing), factor set, regime-detection approach (Costa & Kwon probability-weighted covariance + Dierkes & Krupski momentum crash indicator), combination method (mixing), and rebalance-cadence reconciliation (per-sleeve clocks + priority-best execution) all resolved and documented in `claude/profile-3-quant-research.md`. Stat-arb/pairs trading, general HMM switching, standalone KAMA+MSR gate, ex-ante ML regime prediction, and MPC optimization all considered and explicitly excluded, each for a documented evidence-based reason.
