"""
core/vault_log.py

Writes a dated markdown note into the Obsidian vault summarizing what
happened on a given trading day/cycle -- shared by both daily_runner.py
(Profile 1) and profiles/profile_2_runner.py (Profile 2), since the
file-writing mechanics are identical; only the content each profile
passes in differs.

Only ever called AFTER a transaction has actually been committed to the
saved portfolio state -- a discarded test run should never leave a note
behind, same discipline as the portfolio file itself.
"""

import datetime
from pathlib import Path

VAULT_ROOT = Path(r"C:\Users\Job\Desktop\Quant-portfolio\TradingVault")
SCENARIOS_DIR = VAULT_ROOT / "Scenarios"


def write_vault_log(scenario: str, profile_name: str, lines: list, as_of: str = None) -> Path:
    """Writes a dated markdown note: TradingVault/Scenarios/<profile_name>/<scenario>/<date>.md.
    `lines` is the note's body, already formatted as markdown-ready strings."""
    as_of = as_of or datetime.date.today().isoformat()
    scenario_dir = SCENARIOS_DIR / profile_name / scenario
    scenario_dir.mkdir(parents=True, exist_ok=True)
    note_path = scenario_dir / f"{as_of}.md"

    header = f"# {scenario} -- {as_of} ({profile_name})\n"
    body = "\n".join(lines)
    note_path.write_text(header + "\n" + body + "\n", encoding="utf-8")
    return note_path