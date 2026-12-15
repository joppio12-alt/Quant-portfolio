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
  triggers a price-history fetch for the sanity check). This is what
  actually validates extract_deal_terms()/_sanity_check_terms() against
  real filing text at scale -- the 2026-12-15 run this way found the
  WAB 881.5464 and WM -62%-premium false positives that led to adding
  the sanity check in the first place. Not run by default -- pass
  --full to include it.

Every line printed is ALSO written to a file (default
data/profile_4_cache/edgar_feed_test_output.txt, relative to the repo
root), since terminal scrollback silently drops the start of a long run
-- this bit us twice (2026-12-15) before this was added. Read the saved
file directly rather than relying on a terminal copy-paste for anything
long.

Run from src/:
    python -m tests.test_edgar_feed            # smoke test only
    python -m tests.test_edgar_feed --full      # smoke test + full universe scan
"""

import argparse
from pathlib import Path

from core.daily_runner import load_latest_universe
from profiles.profile_4.edgar_feed import (
    load_cik_mapping, scan_universe_for_new_deals, _is_us_listed,
)

OUTPUT_FILE = Path("../data/profile_4_cache/edgar_feed_test_output.txt")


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


def full_universe_scan(out: _Tee, mapping: dict) -> None:
    universe = load_latest_universe()
    all_tickers = list(set(universe["europe"] + universe["global"]))
    us_tickers = [t for t in all_tickers if _is_us_listed(t)]
    out.write(f"\n[full scan] {len(us_tickers)} of {len(all_tickers)} universe tickers "
              f"are US-listed (in scope for this sleeve)")

    deals, _ = scan_universe_for_new_deals(us_tickers, cik_mapping=mapping, state={})
    confident = [d for d in deals if d["confident"]]
    unparsed = [d for d in deals if not d["confident"]]
    out.write(f"\n[full scan] {len(deals)} total merger-related 8-K(s) found: "
              f"{len(confident)} confident, {len(unparsed)} unparsed/downgraded")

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
    parser.add_argument("--output", default=str(OUTPUT_FILE),
                         help=f"Where to save a copy of everything printed (default: {OUTPUT_FILE}).")
    args = parser.parse_args()

    out = _Tee()
    mapping = load_cik_mapping()
    out.write(f"Loaded CIK mapping for {len(mapping)} tickers.")

    smoke_test(out, mapping)
    if args.full:
        full_universe_scan(out, mapping)

    output_path = Path(args.output)
    out.save(output_path)
    print(f"\nFull output also saved to: {output_path.resolve()}")


if __name__ == "__main__":
    main()