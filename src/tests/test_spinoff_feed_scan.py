"""
tests/test_spinoff_feed_scan.py

Verification script for profiles/profile_4/spinoff_feed.py -- same shape
and discipline as tests/test_edgar_feed.py (the merger-arb module's own
verification script), kept as a SEPARATE file rather than folded into
that one, since these are two independent sleeves' data feeds with
independent state files.

Two checks, run separately since they're very different in cost:

- smoke_test(): a handful of well-known US tickers with real historical
  spin-offs in their filing history (HON spun off Honeywell Aerospace in
  2026; ADP spun off CDK Global in 2014), fast, safe to run any time.
  Confirms the CIK lookup -> submissions fetch -> item-filtering pipeline
  runs end to end without errors, AND gives an early real signal of
  whether extraction actually works against live EDGAR text (not just
  the hand-built fixtures in tests/test_spinoff_feed.py).

- full_universe_scan(): every US-listed ticker in the project's actual
  universe. This is what actually validates extract_ratio()/extract_
  spinoff_dates() against real filing text at scale -- same reasoning
  as the merger module's full-universe validation, which caught real
  false positives (WAB, WM) that hand-written fixtures alone never
  would have. Not run by default -- pass --full to include it.

LLM-assisted fallback (see spinoff_feed.py's own "LLM-assisted
extraction fallback" section) is ON by default here, same as the
merger module's own script -- pass --no-llm to measure regex-only
coverage in isolation (e.g. to re-check the base rate after a regex
fix, the way this script was used on 2026-12-18 to confirm the
possessive-apostrophe fix before deciding the LLM fallback was worth
building at all). --max-llm-calls raises the per-scan safety cap
(default 50, same as spinoff_feed.scan_universe_for_new_spinoffs'
own default) for a deliberate full-coverage backfill run.

Every line printed is ALSO written to a file (default
data/profile_4_cache/spinoff_feed_test_output.txt, relative to the repo
root), same reasoning as the merger module's own script -- terminal
scrollback silently drops the start of a long run.

--sample-pct lets a scan cover a random fraction of the universe instead
of all of it, same fixed-seed reproducibility discipline as the merger
module's script (see SAMPLE_SEED -- a DIFFERENT fixed seed than the
merger script's, so a shared --sample-pct value across both scripts
still draws independent samples rather than coincidentally re-scanning
the exact same tickers every time).

--backfill makes a --full run's resulting state actually PERSIST (via
run_historical_backfill_scan()) instead of being discarded -- same
"deliberate, not a routine validation habit" framing as the merger
module's --backfill flag. Without it, this script is a pure read-only
validation tool, safe to run repeatedly, never touches
data/profile_4_cache/spinoff_state.json.

Run from src/:
    python -m tests.test_spinoff_feed_scan                        # smoke test only
    python -m tests.test_spinoff_feed_scan --full                  # smoke test + full universe scan
    python -m tests.test_spinoff_feed_scan --full --sample-pct 10   # same, but only ~10% of universe (cheap dry run)
    python -m tests.test_spinoff_feed_scan --full --backfill        # same, but PERSISTS state afterward
    python -m tests.test_spinoff_feed_scan --full --no-llm           # regex-only, no LLM fallback spend
    python -m tests.test_spinoff_feed_scan --full --backfill --max-llm-calls 500  # full LLM coverage
"""

import argparse
import random
from pathlib import Path

from core.daily_runner import load_latest_universe
from profiles.profile_4.spinoff_feed import (
    load_cik_mapping, scan_universe_for_new_spinoffs, run_historical_backfill_scan,
    _is_us_listed,
)

DEFAULT_MAX_LLM_CALLS = 50  # matches spinoff_feed.scan_universe_for_new_spinoffs' own default

OUTPUT_FILE = Path("../data/profile_4_cache/spinoff_feed_test_output.txt")
SAMPLE_SEED = 20261218  # fixed seed for --sample-pct, independent of the merger module's own
                        # SAMPLE_SEED (20261216) -- see module docstring for why


class _Tee:
    """Same pattern as tests/test_edgar_feed.py's own _Tee -- writes every
    line to both stdout and a growing list, saved to a file at the end."""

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
    # HON and ADP both have a real, known spin-off in their filing
    # history (Honeywell Aerospace 2026, CDK Global 2014) -- unlike the
    # merger module's smoke test (which expects 0 results most days),
    # this one is expected to find at least these two, giving an early
    # real-world correctness signal before the full-universe scan.
    test_tickers = ["HON", "ADP", "AAPL", "MSFT", "KO"]
    spinoffs, _ = scan_universe_for_new_spinoffs(test_tickers, cik_mapping=mapping, state={})
    out.write(f"\n[smoke test] {len(spinoffs)} spin-off-related 8-K(s) found for {test_tickers} "
              f"(HON and ADP are each expected to show at least one real, known spin-off; "
              f"AAPL/MSFT/KO are expected to show 0):")
    for s in spinoffs:
        out.write(f"  {s}")


def full_universe_scan(out: _Tee, mapping: dict, sample_pct: float = None,
                        backfill: bool = False, use_llm_fallback: bool = True,
                        max_llm_calls: int = DEFAULT_MAX_LLM_CALLS) -> None:
    universe = load_latest_universe()
    # sorted(), not list(set(...)) -- same hash-randomization reproducibility
    # fix the merger module's script needed (see its own docstring for the
    # concrete 53-vs-71 discrepancy that caught it).
    all_tickers = sorted(set(universe["europe"] + universe["global"]))
    us_tickers = [t for t in all_tickers if _is_us_listed(t)]
    out.write(f"\n[full scan] {len(us_tickers)} of {len(all_tickers)} universe tickers "
              f"are US-listed (in scope for this sleeve)")

    if sample_pct is not None:
        sample_size = max(1, round(len(us_tickers) * sample_pct / 100))
        rng = random.Random(SAMPLE_SEED)
        us_tickers = rng.sample(us_tickers, sample_size)
        out.write(f"[full scan] --sample-pct {sample_pct} passed: scanning a random "
                  f"{sample_size}-ticker sample (fixed seed {SAMPLE_SEED}) instead of the "
                  f"full {len(all_tickers)}-ticker universe -- counts below scale down "
                  f"roughly proportionally, they are not directly comparable to a full-scan run")

    if not use_llm_fallback:
        out.write("[full scan] --no-llm passed: regex-only, no LLM extraction calls will be made.")

    if backfill:
        out.write("[full scan] --backfill passed: this run's resulting state WILL BE SAVED "
                   "to data/profile_4_cache/spinoff_state.json via run_historical_backfill_"
                   "scan() -- future scans using load_spinoff_state() (the normal incremental "
                   "path, once the runner wiring exists) will only see filings newer than what "
                   "this run saw.")
        spinoffs = run_historical_backfill_scan(us_tickers, cik_mapping=mapping,
                                                 use_llm_fallback=use_llm_fallback,
                                                 max_llm_calls=max_llm_calls)
    else:
        spinoffs, _ = scan_universe_for_new_spinoffs(us_tickers, cik_mapping=mapping, state={},
                                                      use_llm_fallback=use_llm_fallback,
                                                      max_llm_calls=max_llm_calls)

    confident_ratio = [s for s in spinoffs if s["confident"]]
    unconfident_ratio = [s for s in spinoffs if not s["confident"]]
    llm_assisted = [s for s in spinoffs if s.get("terms_source") == "llm_assisted"]
    confident_record_date = [s for s in spinoffs if s["confident_record_date"]]
    confident_distribution_date = [s for s in spinoffs if s["confident_distribution_date"]]
    fully_confident = [s for s in spinoffs
                       if s["confident"] and s["confident_record_date"] and s["confident_distribution_date"]]

    out.write(f"\n[full scan] {len(spinoffs)} total spin-off-related 8-K(s) found: "
              f"{len(confident_ratio)} with a confident distribution ratio, "
              f"{len(unconfident_ratio)} unparsed/ambiguous ratio")
    if use_llm_fallback:
        out.write(f"[full scan] of those {len(confident_ratio)} confident ratios, "
                  f"{len(llm_assisted)} came from the LLM-assisted fallback "
                  f"(the rest were regex-confirmed)")
    out.write(f"[full scan] record date: {len(confident_record_date)} confidently extracted, "
              f"{len(spinoffs) - len(confident_record_date)} not found/ambiguous near the phrase "
              f"(no fallback default exists yet for this field, unlike the merger module's "
              f"expected-closing-date -- an unconfident record date is just left unconfident)")
    out.write(f"[full scan] distribution date: {len(confident_distribution_date)} confidently "
              f"extracted, {len(spinoffs) - len(confident_distribution_date)} not found/ambiguous")
    out.write(f"[full scan] {len(fully_confident)} of {len(spinoffs)} are confident on ALL THREE "
              f"fields (ratio + record date + distribution date) -- this is the real addressable "
              f"rate for this sleeve, not the {len(confident_ratio)}/{len(spinoffs)} ratio-only "
              f"figure above")

    out.write("\n-- confident ratio --")
    for s in confident_ratio:
        out.write(f"  {s}")
    out.write("\n-- unparsed/ambiguous ratio --")
    for s in unconfident_ratio:
        out.write(f"  {s}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Verification checks for profiles/profile_4/spinoff_feed.py.")
    parser.add_argument("--full", action="store_true",
                         help="Also run the slow full-universe scan (not run by default).")
    parser.add_argument("--sample-pct", type=float, default=None,
                         help="Only scan a random sample of this percentage of universe "
                              "tickers (e.g. 10 for ~10%%) instead of the whole universe -- "
                              "a fixed random seed makes repeated runs comparable (see "
                              "SAMPLE_SEED). No effect without --full.")
    parser.add_argument("--backfill", action="store_true",
                         help="Persist this run's resulting state (via "
                              "run_historical_backfill_scan(), saved to "
                              "data/profile_4_cache/spinoff_state.json) instead of discarding "
                              "it -- use this deliberately, once, to mark everything this scan "
                              "finds as 'already seen'. Safe to combine with --sample-pct for a "
                              "chunked backfill, but note that only the sampled tickers' state "
                              "gets saved in that case. No effect without --full.")
    parser.add_argument("--no-llm", action="store_true",
                         help="Disable the LLM-assisted extraction fallback -- regex-only, "
                              "for measuring the free-extraction base rate in isolation. "
                              "No effect without --full.")
    parser.add_argument("--max-llm-calls", type=int, default=DEFAULT_MAX_LLM_CALLS,
                         help=f"Hard cap on LLM extraction calls for the whole scan "
                              f"(default {DEFAULT_MAX_LLM_CALLS}). Raise this for a deliberate "
                              f"full-coverage backfill -- a cap reached mid-scan prints a "
                              f"warning. No effect without --full or with --no-llm.")
    parser.add_argument("--output", default=str(OUTPUT_FILE),
                         help=f"Where to save a copy of everything printed (default: {OUTPUT_FILE}).")
    args = parser.parse_args()

    if args.sample_pct is not None and not (0 < args.sample_pct <= 100):
        parser.error("--sample-pct must be greater than 0 and at most 100")

    out = _Tee()
    mapping = load_cik_mapping()
    out.write(f"Loaded CIK mapping for {len(mapping)} tickers.")

    smoke_test(out, mapping)
    if args.full:
        full_universe_scan(out, mapping, sample_pct=args.sample_pct, backfill=args.backfill,
                            use_llm_fallback=not args.no_llm, max_llm_calls=args.max_llm_calls)

    output_path = Path(args.output)
    out.save(output_path)
    print(f"\nFull output also saved to: {output_path.resolve()}")


if __name__ == "__main__":
    main()
