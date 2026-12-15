# Profile 4 — The Event-Driven Specialist

(Obsidian vault trader-profile note — mirror this exact content into your vault at `Trader Profiles/Profile 4 - Event-Driven.md`)

> **Status note (2026-12-14): character/direction decided, detailed research and engineering not yet started.** This doc captures the persona and the design decisions made while planning it, same early-stage treatment the other three profiles got before their own dedicated research logs were written. A `claude/profile-4-quant-research.md` pass (literature on each sleeve's documented edge, same rigor standard Profile 3's research got) is still pending and should happen before any code is written — this doc is the character brief to build from, not a finished spec.

## Identity

Where Profile 3 maintains an ongoing, continuously-updated view across a diversified basket, Profile 4 holds no standing view at all between events. It waits for something to actually *happen* — a merger announcement, a spin-off filing, an earnings report that surprises the market, a geopolitical shock — and trades the documented pattern of what tends to happen next, on a defined horizon tied to that specific situation, then steps aside again. It has no opinion on a company until a dated trigger gives it one, and that opinion expires once the situation resolves (the deal closes or breaks, the drift plays out, the spin-off re-rates). This is "event study" methodology as an actual trading discipline rather than an academic exercise: measure what abnormal return has historically followed a given kind of dated trigger, size and time a position to capture it, and exit on the trigger's own natural clock rather than a portfolio-level rebalance schedule.

## Core principles

- **Trade the event, not a standing view.** Every position traces back to a specific, dated trigger. No sleeve holds a name just because it looks attractively valued or because a trend is intact — those are Profile 2's and Profile 1's jobs respectively. If the triggering situation has resolved, the position has no reason left to exist.
- **Mix, don't integrate — same lesson as Profile 3, different trigger types.** Each catalyst type (earnings drift, merger arbitrage, spin-offs, macro/geopolitical shocks) is its own sleeve with its own detection logic and its own holding-period clock, combined at the portfolio level rather than forced onto one shared signal or schedule. A merger-arb spread and a post-earnings drift trade have nothing in common mechanically (deal-break risk vs. directional continuation) and shouldn't be squeezed into one model.
- **Solve the easy data problem first; don't let the hard ones block it.** Build order is explicitly sequenced by data-sourcing difficulty, not by theoretical interest: PEAD first (reuses existing price/fundamentals infrastructure, no new feed needed), merger arb and spin-offs once a reliable feed for each exists, each added as an independent sleeve without needing to revisit what's already working.
- **A record of restraint matters here too.** Three of the four sleeves are fully rules-based, matching Profile 1 and 3's discipline rather than Profile 2's judgment-driven design. The fourth (macro/geopolitical) is a deliberate, acknowledged exception — not scope creep that quietly turns the whole profile qualitative.
- **Know which edge you're actually claiming, and know when it's already gone.** A public headline is not a fast signal — professional and algorithmic participants will have moved on anything obvious within minutes of it existing. Where this profile has a plausible edge, it's in patient capture of a *documented statistical pattern* over its typical resolution window (weeks, for drift and spin-offs; the deal timeline, for arb), not in reacting faster than anyone else to news.

## What this profile looks at (by sleeve)

1. **Post-earnings-announcement drift (PEAD) — build first.** Earnings-surprise magnitude (actual vs. consensus) layered on existing price history. A well-documented anomaly (going back to Ball & Brown's original observation that earnings-related price adjustment is slower than efficient-market theory predicts, and later quantified specifically as drift by Bernard & Thomas) — exact parameterization (surprise threshold, holding period, position sizing) is for the dedicated research pass, not decided yet.
2. **Merger arbitrage.** Announced-but-unclosed M&A deals; position in the target at a discount to the offer price, sized by estimated deal-break probability and time-to-close, not by a flat weight. Needs a live feed of deal announcements and terms — not yet sourced.
3. **Spin-off special situations.** Newly-separated spin-off entities, which the Greenblatt-era special-situations literature documents as systematically under-followed and mispriced for a period post-separation (indiscriminate selling by index/institutional holders uninterested in holding the smaller entity). Needs a corporate-action/spin-off-announcement feed — not yet sourced.
4. **Macro/geopolitical event-study sleeve.** Dated geopolitical/macro shocks (wars, terror events, major central-bank surprises) as the trigger instead of a corporate filing, trading the documented second-order sector/company exposure rather than chasing the obvious first-moment trade (which is almost certainly already priced in by the time of a public headline). **The one sleeve in this profile needing an LLM read**, since classifying whether a development is genuinely market-moving and which names are actually exposed (vs. just narratively associated) isn't a clean structured-data problem the way the other three sleeves' triggers are. Needs its own literature pass on documented market reactions to historical geopolitical/macro shocks before any design work — not yet done, and the weakest-evidenced of the four sleeves until that happens.

## Engineering dependencies (not yet built)

Everything here is new relative to Profiles 1–3, in roughly build order:

1. **Earnings-surprise detection** — consensus-vs-actual EPS/revenue comparison, probably extending `core/fundamentals.py` or a new earnings-calendar source. The one dependency closest to already existing.
2. **Per-sleeve rebalance/holding-period tracking distinct from Profile 3's** — Profile 3's sleeves rebalance on a periodic clock; Profile 4's "clock" is triggered by a specific event and runs for a bounded holding period per position, not a portfolio-level cadence. Needs its own state-tracking design, not a reuse of Profile 3's.
3. **M&A announcement/deal-terms feed** — no current source; real sourcing problem, blocks the merger-arb sleeve specifically, not the others.
4. **Corporate-action/spin-off feed** — no current source; blocks the spin-off sleeve specifically.
5. **LLM-based geopolitical/macro event classifier** — new kind of dependency for this profile (the first non-Profile-2 use of LLM judgment in the project), needs its own prompt/validation design; blocks only the fourth sleeve.
6. **Deal-break / surprise-magnitude-driven position sizing** — unlike Profile 3's risk-parity sizing, each sleeve likely needs its own situation-specific sizing logic (e.g. merger-arb position size driven by estimated deal-break probability and spread, not portfolio covariance) — not designed yet.

## Validation approach

Three of the four sleeves (PEAD, merger arb, spin-offs) are fully deterministic and rules-based, so the same backtest-before-live discipline Profile 1 and Profile 3 followed applies directly once each sleeve's data dependency is solved. The macro/geopolitical sleeve is different: like Profile 2's LLM-judgment design, it can't be cleanly backtested the same way (an LLM reading historical headlines in isolation doesn't have access to what the market actually knew in real time at that moment, and sample size for major geopolitical shocks is inherently small) — its validation approach needs its own thinking, not inherited wholesale from either Profile 1/3's backtester or Profile 2's "can't really backtest it, so paper-trade and watch closely" approach. Not resolved yet; flag for the dedicated research pass.

## Open questions / research still needed

- Full literature review per sleeve (PEAD parameterization, merger-arb risk/return literature, spin-off literature, and — separately, lowest priority — geopolitical/macro event-study literature) before any code, same standard Profile 3 held itself to.
- Where to actually source M&A and spin-off announcement data cheaply/reliably — unresolved, blocks two of the four sleeves entirely.
- How to design and validate the LLM-based macro-event classifier, and whether its documented edge (if any) survives honest scrutiny once researched, given the "already priced in by the time of the headline" concern raised during planning.
- Whether all four sleeves launch together or PEAD ships alone first while the other three's data problems are solved — current lean is the latter, not yet finalized.

## Revision history

- 2026-12-14: direction decided (Event-Driven, four sleeves: PEAD/merger-arb/spin-offs/macro-geopolitical), PEAD picked as build-first sleeve on data-availability grounds, macro sleeve's LLM-judgment exception explicitly acknowledged rather than treated as scope creep. Detailed research log not yet started.
