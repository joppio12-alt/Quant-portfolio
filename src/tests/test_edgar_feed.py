"""
tests/test_edgar_feed.py

Verification script for profiles/profile_4/edgar_feed.py -- not a unit
test suite in the pytest sense (this project hasn't used one so far;
every module's own __main__ block has served as its smoke test instead),
just a dedicated, runnable home for the two checks this module's
development already relied on.

Two checks, run separately since they're very different in cost:

- smoke_test(): a handful of well-known US tickers, fast, safe to run
  any time. Expects 0 deals most days -- this just confirms the CIK
  lookup -> submissions fetch -> item-filtering pipeline runs end to end
  without errors, not that it finds anything.

- full_universe_scan(): every US-listed ticker in the project's actual
  universe, slow (throttled to ~6.7 req/s, so ~519 tickers takes a
  couple of minutes, longer once any confidently-parsed cash deal also
  triggers a price-history fetch for the sanity check, and longer still
  with the LLM-assisted fallback enabled -- see below). This is what
  actually validates extract_deal_terms()/_sanity_check_terms() against
  real filing text at scale -- the 2026-12-15 run this way found the
  WAB 881.5464 and WM -62%-premium false positives that led to adding
  the sanity check in the first place. Not run by default -- pass
  --full to include it.

By default, full_universe_scan() also runs profiles/profile_4/edgar_feed.
py's LLM-assisted extraction fallback on whatever the regex pipeline
can't resolve (see that module's own "LLM-assisted extraction fallback"
section for the token-cost discipline built into it: a bounded snippet,
a small output cap, a cheap model tier, and a hard per-scan call cap).
Pass --no-llm to disable it for a given run (e.g. a quick regex-only
check, or when deliberately avoiding API cost) -- the regex pipeline and
follow-up-filing recovery still run exactly as before either way.

Every line printed is ALSO written to a file (default
data/profile_4_cache/edgar_feed_test_output.txt, relative to the repo
root), since terminal scrollback silently drops the start of a long run
-- this bit us twice (2026-12-15) before this was added. Read the saved
file directly rather than relying on a terminal copy-paste for anything
long.

--sample-pct lets a scan cover a random fraction of the universe instead
of all of it -- useful for a cheap dry run of the LLM-assisted fallback
against REAL filings before committing to the full-universe token cost.
The sample is a fraction of ALL tickers, not of deals: each ticker's
ENTIRE filing history gets scanned either way (state={} means "nothing
seen yet," same as a full scan), so a 10% ticker sample still checks
roughly 10% of all the deals a full scan would find (518 deals across
519 tickers in the 2026-12-16 full scan means roughly 1 deal per ticker
on average, so a 52-ticker (10%) sample should turn up on the order of
50 deals, with real opportunities to exercise the LLM fallback -- not
just the regex pipeline). Uses a FIXED random seed (see SAMPLE_SEED) so
repeated runs at the same --sample-pct draw the same tickers, making
before/after comparisons (e.g. with vs. without the LLM fallback) mean
something rather than comparing two different random subsets.

--backfill makes a --full run's resulting state actually PERSIST (via the
new run_historical_backfill_scan(), see that function's own docstring)
instead of being discarded like every other run of this script. Added
2026-12-16 after a --sample-pct 10 validation run turned up a deal
(Norfolk Southern/Union Pacific) that wasn't just historical validation
fodder -- it was confirmed, via a live web search at the time, to still
be an open, pending merger (Surface Transportation Board review ongoing)
that this project's state-tracking had simply never looked for, since
the runner/live-scan wiring doesn't exist yet. Without --backfill, this
script is a pure read-only validation tool (safe to run repeatedly,
never touches data/profile_4_cache/edgar_state.json); WITH --backfill,
a run of it becomes a real, deliberate action that marks everything it
finds as "already seen" going forward -- run it once (or in sampled
chunks) when you're ready to actually start state-tracking this
universe, not as a routine validation habit.

Run from src/:
    python -m tests.test_edgar_feed                        # smoke test only
    python -m tests.test_edgar_feed --full                 # smoke test + full universe scan (LLM fallback on)
    python -m tests.test_edgar_feed --full --no-llm         # same, but regex-only (no LLM API calls/cost)
    python -m tests.test_edgar_feed --full --sample-pct 10  # same, but only ~10% of universe tickers (cheap dry run)
    python -m tests.test_edgar_feed --full --backfill       # same, but PERSISTS state afterward (see above)
    python -m tests.test_edgar_feed --full --backfill --max-llm-calls 500  # backfill with a high
                                                              # enough cap to not silently skip
                                                              # filings -- see --max-llm-calls help
"""

import argparse
import random
from pathlib import Path

from core.daily_runner import load_latest_universe
from profiles.profile_4.edgar_feed import (
    load_cik_mapping, scan_universe_for_new_deals, run_historical_backfill_scan,
    _is_us_listed, DEFAULT_DAYS_TO_CLOSE, MAX_LLM_CALLS_PER_SCAN,
)

OUTPUT_FILE = Path("../data/profile_4_cache/edgar_feed_test_output.txt")
SAMPLE_SEED = 20261216  # fixed seed for --sample-pct -- see module docstring for why this
                         # needs to be fixed rather than left to vary run-to-run


class _Tee:
    """Writes every line to both stdout (so you still see live progress)
    and a growing list, saved to a file at the end -- no separate
    logging format to keep in sync with print(), the file is just
    whatever the console showed."""

    def __init__(self):
        self.lines = []

    def write(self, line: str) -> None:
        print(line)
        self.lines.append(line)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(self.lines) + "\n")


def smoke_test(out: _Tee, mapping: dict) -> None:
    test_tickers = ["AAPL", "MSFT", "KO", "UAL", "EXC"]
    deals, _ = scan_universe_for_new_deals(test_tickers, cik_mapping=mapping, state={})
    out.write(f"\n[smoke test] {len(deals)} new merger-related 8-K(s) found for {test_tickers} "
              f"(expect 0 most days -- this just confirms the pipeline runs end to end):")
    for d in deals:
        out.write(f"  {d}")


def full_universe_scan(out: _Tee, mapping: dict, use_llm_fallback: bool = True,
                        sample_pct: float = None, backfill: bool = False,
                        max_llm_calls: int = MAX_LLM_CALLS_PER_SCAN) -> None:
    universe = load_latest_universe()
    # sorted(), not list(set(...)) -- a plain set-to-list conversion's
    # iteration order depends on Python's per-process string hash
    # randomization, so --sample-pct's "fixed seed" guarantee was
    # silently broken: rng.sample() drew from a differently-ordered
    # population each run, producing a DIFFERENT 52-ticker sample each
    # time despite the same seed (caught directly: two --sample-pct 10
    # runs on 2026-12-16 found 53 and 71 total deals respectively --  a
    # different number is only possible if a different set of tickers
    # was actually scanned). sorted() is deterministic across processes,
    # which is what SAMPLE_SEED-based reproducibility actually needs.
    all_tickers = sorted(set(universe["europe"] + universe["global"]))
    us_tickers = [t for t in all_tickers if _is_us_listed(t)]
    out.write(f"\n[full scan] {len(us_tickers)} of {len(all_tickers)} universe tickers "
              f"are US-listed (in scope for this sleeve)")

    if sample_pct is not None:
        sample_size = max(1, round(len(us_tickers) * sample_pct / 100))
        rng = random.Random(SAMPLE_SEED)  # fixed seed -- see module docstring
        us_tickers = rng.sample(us_tickers, sample_size)
        out.write(f"[full scan] --sample-pct {sample_pct} passed: scanning a random "
                  f"{sample_size}-ticker sample (fixed seed {SAMPLE_SEED}) instead of the "
                  f"full {len(all_tickers)}-ticker universe -- deal counts below scale down "
                  f"roughly proportionally, they are not directly comparable to a full-scan run")

    out.write(f"[full scan] LLM-assisted extraction fallback: "
              f"{'ENABLED (will call the Anthropic API for unresolved filings, cap ' + str(max_llm_calls) + ' calls)' if use_llm_fallback else 'DISABLED (--no-llm passed)'}")

    if backfill:
        out.write("[full scan] --backfill passed: this run's resulting state WILL BE SAVED "
                   "to data/profile_4_cache/edgar_state.json via run_historical_backfill_scan() "
                   "-- future scans using load_edgar_state() (the normal incremental path, once "
                   "the runner wiring exists) will only see filings newer than what this run saw.")
        deals = run_historical_backfill_scan(us_tickers, cik_mapping=mapping,
                                              use_llm_fallback=use_llm_fallback,
                                              max_llm_calls=max_llm_calls)
    else:
        deals, _ = scan_universe_for_new_deals(us_tickers, cik_mapping=mapping, state={},
                                                use_llm_fallback=use_llm_fallback,
                                                max_llm_calls=max_llm_calls)
    confident = [d for d in deals if d["confident"]]
    unparsed = [d for d in deals if not d["confident"]]
    close_confident = [d for d in deals if d["confident_close_date"]]
    recovered = [d for d in confident if not d["terms_source"].startswith("8-K")]
    llm_confident = [d for d in confident if d["terms_source"] == "llm_assisted"]
    llm_attempted_unconfident = [d for d in unparsed if d.get("llm_extraction_attempted")]
    total_llm_calls_made = len(llm_confident) + len(llm_attempted_unconfident)
    if use_llm_fallback and total_llm_calls_made >= max_llm_calls:
        out.write(f"[full scan] WARNING: the LLM call cap ({max_llm_calls}) was reached "
                  f"({total_llm_calls_made} calls made) -- some unparsed/unknown-role filings "
                  f"never got an LLM-assisted attempt at all (not even an unconfident one), "
                  f"since the budget ran out before the scan reached them in ticker order "
                  f"(which is NOT prioritized by deal recency, value, or role). Re-run with a "
                  f"higher --max-llm-calls if full coverage matters for this run (e.g. a "
                  f"--backfill run, where missing a still-open deal has a real cost -- see the "
                  f"Norfolk Southern/Union Pacific case in claude/profile-4-event-driven-"
                  f"research.md's 2026-12-16 engineering log).")
    targets = [d for d in deals if d["deal_role"] == "target"]
    acquirers = [d for d in deals if d["deal_role"] == "acquirer"]
    unknown_role = [d for d in deals if d["deal_role"] == "unknown"]
    target_confident = [d for d in targets if d["confident"]]
    out.write(f"\n[full scan] {len(deals)} total merger-related 8-K(s) found: "
              f"{len(confident)} confident, {len(unparsed)} unparsed/downgraded")
    out.write(f"[full scan] of the {len(confident)} confident, {len(recovered)} came from a "
              f"follow-up DEFM14A/SC 14D9/SC TO-T filing rather than the original 8-K, and "
              f"{len(llm_confident)} came from the LLM-assisted fallback rather than either "
              f"(the rest parsed confidently straight from the 8-K)")
    if use_llm_fallback:
        out.write(f"[full scan] of the {len(unparsed)} still unparsed, {len(llm_attempted_unconfident)} "
                  f"got an LLM-assisted attempt that also came back unconfident (vs. never being "
                  f"attempted -- e.g. already known acquirer-side, or the per-scan call cap was hit)")
    out.write(f"[full scan] deal role: {len(targets)} target-side (ticker is being acquired -- "
              f"the only side this sleeve can actually act on), {len(acquirers)} acquirer-side "
              f"(ticker is doing the acquiring -- structurally out of scope, not a parse failure), "
              f"{len(unknown_role)} unclassified")
    out.write(f"[full scan] of the {len(targets)} target-side deals specifically, "
              f"{len(target_confident)} are confident -- this is the real addressable rate for "
              f"this sleeve, not the {len(confident)}/{len(deals)} headline figure above")
    out.write(f"[full scan] expected-closing-date: {len(close_confident)} confidently extracted "
              f"from explicit filing text, {len(deals) - len(close_confident)} using the "
              f"{DEFAULT_DAYS_TO_CLOSE}-day SEC DERA fallback")

    out.write("\n-- confident --")
    for d in confident:
        out.write(f"  {d}")
    out.write("\n-- unparsed/downgraded --")
    for d in unparsed:
        out.write(f"  {d}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Verification checks for profiles/profile_4/edgar_feed.py.")
    parser.add_argument("--full", action="store_true",
                         help="Also run the slow full-universe scan (not run by default).")
    parser.add_argument("--no-llm", action="store_true",
                         help="Disable the LLM-assisted extraction fallback for this run "
                              "(regex pipeline + follow-up-filing recovery still run as "
                              "usual) -- no effect without --full.")
    parser.add_argument("--sample-pct", type=float, default=None,
                         help="Only scan a random sample of this percentage of universe "
                              "tickers (e.g. 10 for ~10%%) instead of the whole universe -- "
                              "a fixed random seed makes repeated runs comparable (see "
                              "SAMPLE_SEED). No effect without --full.")
    parser.add_argument("--backfill", action="store_true",
                         help="Persist this run's resulting state (via "
                              "run_historical_backfill_scan(), saved to "
                              "data/profile_4_cache/edgar_state.json) instead of discarding "
                              "it -- use this deliberately, once, to mark everything this scan "
                              "finds as 'already seen' so a future incremental scan (once the "
                              "runner wiring exists) only picks up genuinely new filings from "
                              "here on. Safe to combine with --sample-pct for a chunked "
                              "backfill, but note that only the sampled tickers' state gets "
                              "saved in that case -- the rest of the universe still needs its "
                              "own (sampled or full) --backfill run. No effect without --full.")
    parser.add_argument("--max-llm-calls", type=int, default=MAX_LLM_CALLS_PER_SCAN,
                         help=f"Hard cap on LLM-assisted extraction calls for this scan "
                              f"(default: {MAX_LLM_CALLS_PER_SCAN}, the module's own safety-"
                              f"valve default). The 2026-12-16 full-universe run hit this cap "
                              f"at its default and silently never attempted LLM extraction on "
                              f"some unparsed/unknown-role filings (including a confirmed-live "
                              f"real deal, Norfolk Southern/Union Pacific) -- raise this for a "
                              f"--backfill run or any run where full coverage matters more than "
                              f"strictly bounding cost. No effect without --full or if --no-llm "
                              f"is also passed.")
    parser.add_argument("--output", default=str(OUTPUT_FILE),
                         help=f"Where to save a copy of everything printed (default: {OUTPUT_FILE}).")
    args = parser.parse_args()

    if args.sample_pct is not None and not (0 < args.sample_pct <= 100):
        parser.error("--sample-pct must be greater than 0 and at most 100")
    if args.max_llm_calls <= 0:
        parser.error("--max-llm-calls must be a positive integer")

    out = _Tee()
    mapping = load_cik_mapping()
    out.write(f"Loaded CIK mapping for {len(mapping)} tickers.")

    smoke_test(out, mapping)
    if args.full:
        full_universe_scan(out, mapping, use_llm_fallback=not args.no_llm,
                            sample_pct=args.sample_pct, backfill=args.backfill,
                            max_llm_calls=args.max_llm_calls)

    output_path = Path(args.output)
    out.save(output_path)
    print(f"\nFull output also saved to: {output_path.resolve()}")


if __name__ == "__main__":
    main()