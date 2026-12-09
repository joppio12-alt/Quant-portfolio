"""
run_daily.py
Convenience launcher: runs the chosen profiles' scenario cycles (each as
its own subprocess, with its interactive commit y/n prompt passed
straight through to your terminal -- exactly like running the commands
by hand, so you still get the same review step before anything is
saved), then opens the dashboard once everything's done.

Scenario -> runner-command mapping lives in dashboard.config.SCENARIOS,
the same single source of truth the dashboard itself uses -- adding a
scenario there is the only thing needed to make it available here too.

Run from src/, same as every other command in this project:
    python run_daily.py                  # every scenario in dashboard.config.SCENARIOS
    python run_daily.py --profiles 1 3   # only Profile 1 and Profile 3's scenarios
    python run_daily.py --no-dashboard   # run the cycles but skip opening the dashboard after
"""

import argparse
import subprocess
import sys

from dashboard.config import SCENARIOS


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run one or more profiles' daily/weekly cycles, then open the dashboard."
    )
    parser.add_argument("--profiles", nargs="+", default=None,
                         help="Which profile numbers to run, e.g. --profiles 1 3. "
                              "Omit to run every scenario in dashboard.config.SCENARIOS.")
    parser.add_argument("--no-dashboard", action="store_true",
                         help="Run the chosen cycles but don't open the dashboard afterward.")
    return parser.parse_args()


def _matches(entry: dict, profiles) -> bool:
    if profiles is None:
        return True
    return entry["profile_key"] in {f"profile_{p}" for p in profiles}


def main() -> None:
    args = parse_args()
    to_run = [e for e in SCENARIOS if _matches(e, args.profiles)]

    if not to_run:
        print("No matching scenarios -- check the --profiles numbers you passed.")
        sys.exit(1)

    print(f"Running {len(to_run)} scenario(s): {', '.join(e['scenario'] for e in to_run)}")

    for entry in to_run:
        runner = entry["runner"]
        command = [sys.executable, "-m", runner["module"]] + runner["args"]
        print(f"\n{'=' * 70}\n{entry['profile_label']} / {entry['scenario_label']} "
              f"({entry['scenario']})\n{'=' * 70}")
        result = subprocess.run(command)
        if result.returncode != 0:
            print(f"\n'{entry['scenario']}' exited with an error (code {result.returncode}) -- "
                  f"stopping here rather than continuing to the next scenario.")
            sys.exit(result.returncode)

    if args.no_dashboard:
        print("\nAll done. Skipping dashboard (--no-dashboard was passed).")
        return

    print("\nAll done -- opening the dashboard...")
    subprocess.run([sys.executable, "-m", "dashboard.app"])


if __name__ == "__main__":
    main()