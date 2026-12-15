# Profile 5 — The Statistics-Driven Premium Seller

(Obsidian vault trader-profile note — mirror this exact content into your vault at `Trader Profiles/Profile 5 - Options Premium Seller.md`)

> **Status note (2026-12-14): character/direction decided, detailed research and engineering not yet started.** This doc captures the persona and the design decisions made while planning it, same early-stage treatment the other profiles got before their own dedicated research logs were written. A `claude/profile-5-quant-research.md` pass (volatility-risk-premium literature, options-selling risk/return evidence, same rigor standard Profile 3's research got) is still pending and should happen before any code is written — this doc is the character brief to build from, not a finished spec.

## Identity

Where every other profile in this project buys and holds shares, Profile 5 sells options premium — collecting a statistically-estimated edge rather than betting on price direction. It's deliberately the riskiest profile here, and deliberately the most structurally different: a different instrument class (contracts with a strike and an expiration, not shares held indefinitely), a different P&L shape (collect premium now, manage the obligation it creates until expiration or assignment), and a different sizing philosophy (a smaller number of larger, statistically-justified bets, rather than Profile 3's many small, evenly-risk-weighted ones). The character is "takes real risk, but the risk-taking is justified by concrete numbers, not nerve" — probability of profit and expected value are the actual decision inputs, not a gut read of a chart or a company story.

**Origin note, for the record:** this direction grew out of a conversation about retail traders/public figures (a YouTube channel, a public figure's tracked trades) who are perceived as using "statistics" to justify riskier bets. Neither source's actual methodology could be pinned down with any confidence from public information — one showed marketing-style account-growth claims with no stated rules, the other showed tracked trades with no described method beyond one old mention of options activity. This profile is **not** built to imitate either of them; it's grounded instead in a real, independently-documented market pattern (below), because the point was the *character* they evoked (statistics-justified risk-taking), not their specific unverified claims.

## Core principles

- **Size by probability and expected value, not risk parity.** Where Profile 3 deliberately avoids concentrating into high-conviction names, this profile deliberately does concentrate — fewer, larger positions, each justified by an explicit probability-of-profit and expected-value calculation at entry, not by balancing risk contribution across a diversified basket.
- **The edge being claimed is real and has a name: the volatility risk premium.** Implied volatility has a documented tendency to overstate subsequent realized volatility on average — i.e., options tend to be priced for more movement than typically materializes, which is the structural reason selling premium has a persistent (if not guaranteed, and not free of tail risk) statistical edge. This needs its own literature confirmation before being taken as settled (see research log, not yet written), not just asserted because it's a commonly-repeated claim in options-trading content.
- **Defined risk over undefined risk, even in the "riskier" profile.** Selling naked/undefined-risk positions on an unmonitored systematic account is a real blow-up vector that a statistics-driven trader should respect, not a sophistication to dismiss. Credit spreads (defined maximum loss) over naked puts/calls (theoretically unlimited loss) is the working assumption — matches Profile 3's own "earn the complexity, respect real risk" ethos even though this profile's risk tolerance is otherwise higher.
- **Prefer selling when the statistic actually favors selling.** Sell premium when implied volatility is elevated relative to the underlying's own recent history (IV rank/percentile), not as a constant, unconditional income strategy regardless of market conditions — the edge claim is conditional on IV actually being rich, not a standing assumption that selling premium always pays.
- **A real, explicit stance on the tail, stated up front, not discovered the hard way.** Premium-selling strategies look great until a sharp, sudden move realizes the tail the statistics said was unlikely. This profile needs an explicit, pre-committed answer for assignment handling and tail-event response before it ever goes live — not an improvised one after the first bad week.

## What this profile looks at

- **Implied volatility rank/percentile** of the underlying relative to its own trailing history — the primary "is premium actually rich right now" signal, not yet sourced anywhere in the project (no options-chain or IV data currently flows through this pipeline at all).
- **Probability of profit / delta** as the literal statistical input to position selection and sizing — a short option's delta is a real (if model-dependent) estimate of its probability of expiring in-the-money; this profile's entire sizing logic hangs on taking that number seriously rather than decoratively.
- **Expected value per trade**, accounting for premium collected, probability of max loss, and the defined max-loss amount on a credit spread — the actual bet-sizing arithmetic, analogous to how a disciplined gambler would size a +EV bet, which is the literal thing the user described wanting to emulate.
- Explicitly **not** yet decided: which underlyings/expirations/strategies specifically (covered calls on existing long positions? cash-secured puts? credit spreads on index ETFs vs. single names?) — a real design decision for the dedicated research pass, not sketched here.

## Engineering dependencies (not yet built)

The largest lift of any profile in this project, by a clear margin — genuinely new infrastructure, not new rules on the existing chassis:

1. **Options-chain data source** — strikes, expirations, bid/ask, open interest. Nothing in the project currently has this at all.
2. **Implied volatility / Greeks data or calculation** — delta, IV, and IV rank/percentile per underlying; either sourced directly or computed from chain data (e.g. via a Black-Scholes/binomial implementation) — a new statistical/pricing layer, not currently a project dependency.
3. **A fundamentally different position-management model** — `core/portfolio.py`'s add_position/remove_position/resize_position assumes a share count held until sold; an options position has a strike, an expiration, and a defined terminal event (expiration or assignment) with its own P&L mechanics (premium received up front, not capital paid in) — this needs new data structures and new lifecycle logic, not an extension of the existing ones.
4. **Assignment/exercise handling** — what happens mechanically (and in the paper-portfolio bookkeeping) when a short option is assigned — entirely new logic.
5. **Margin/buying-power modeling for defined-risk spreads** — even a credit spread needs its max-loss amount reserved against available capital in some way; no analog exists in the current cash-reserve-floor logic built for simple long-equity positions.
6. **Expected-value/probability-based sizing logic** — a new sizing paradigm distinct from both Profile 1's flat-risk sizing and Profile 3's risk-parity/HRP sizing.

## Validation approach

Fully rules-based in principle (unlike Profile 2, unlike Profile 4's macro sleeve), so a historical backtest is the right target — but a harder one to build honestly than Profiles 1/3's: it needs real historical options-chain/IV data (not just underlying price history, which is all the current backtesters use), and tail-risk periods (sharp vol spikes) are exactly the scenarios a short-premium strategy's backtest needs to handle carefully rather than conveniently excluding. Not designed yet; flag for the dedicated research pass, with explicit attention to making sure the backtest doesn't flatter the strategy by starting after a historical tail event or using a data window too short to contain one.

## Open questions / research still needed

- Confirm the volatility-risk-premium literature actually supports this as a real, persistent edge (and under what conditions it fails) before assuming it — not yet done.
- Decide the specific strategy scope (covered calls only? cash-secured puts? defined-risk spreads? some combination?) and which underlyings are in-universe.
- Source options-chain/IV data — cost, reliability, and whether it's even available for the DEGIRO-style universe this project otherwise trades, or whether this profile needs a different, options-liquid universe (likely large-cap US names/index ETFs rather than the full 587-ticker European+Global universe the other profiles use).
- Design the new position-management/margin/assignment infrastructure listed above — the single biggest open item in the whole project's engineering backlog.
- Pre-commit an explicit tail-risk/assignment response policy before ever considering this live, even in paper form.

## Revision history

- 2026-12-14: direction decided (statistics-driven options-premium seller, grounded in the volatility risk premium rather than in either real-world figure's specific unverified claims), explicitly framed as the riskiest and most structurally novel of the five profiles. Detailed research log not yet started.
