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

Always includes a full portfolio snapshot (cash, invested, total value,
every open position) in addition to whatever day-specific lines the
caller passes in -- so the note is a complete daily picture even on a
day with zero transactions, not just a transaction log.
"""

import datetime
from pathlib import Path

from core.portfolio import total_invested, position_count

VAULT_ROOT = Path(r"C:\Users\Job\Desktop\Quant-portfolio\TradingVault")
SCENARIOS_DIR = VAULT_ROOT / "Scenarios"

# Maps the profile_name string each runner passes in (used for the folder
# name and header) to the exact title of its Trader Profiles note, so the
# generated log can link back to it with a real [[wiki-link]].
PROFILE_NOTE_LINKS = {
    "Profile 1": "Profile 1 - Trend Momentum",
    "Profile 2 (Buffett)": "Profile 2 - Warren Buffett",
    "Profile 3 (Full Quant)": "Profile 3 - Full In-Depth Quant",
}


def _format_snapshot(portfolio_state: dict) -> str:
    invested = total_invested(portfolio_state)
    cash = portfolio_state["cash"]
    lines = [
        "## Portfolio snapshot",
        f"- Cash: {cash:.2f}",
        f"- Invested: {invested:.2f}",
        f"- Total portfolio value: {cash + invested:.2f}",
        f"- Open positions: {position_count(portfolio_state)}",
    ]
    positions = portfolio_state.get("positions", [])
    if positions:
        lines.append("")
        lines.append("| Ticker | Sector | Shares | Entry price | Entry date | Cost |")
        lines.append("|---|---|---|---|---|---|")
        for p in positions:
            lines.append(
                f"| {p['ticker']} | {p.get('sector', 'Unknown')} | {p['shares']} | "
                f"{p['entry_price']:.2f} | {p['entry_date']} | {p['cost']:.2f} |"
            )
    return "\n".join(lines)


def write_vault_log(scenario: str, profile_name: str, lines: list, portfolio_state: dict, as_of: str = None) -> Path:
    """Writes a dated markdown note: TradingVault/Scenarios/<profile_name>/<scenario>/<date>.md.
    `lines` is the day-specific body (transactions, Profile 2's reasoning, etc.) the caller
    builds; `portfolio_state` is used to always append a full snapshot section after it."""
    as_of = as_of or datetime.date.today().isoformat()
    scenario_dir = SCENARIOS_DIR / profile_name / scenario
    scenario_dir.mkdir(parents=True, exist_ok=True)
    note_path = scenario_dir / f"{as_of}.md"

    header = f"# {scenario} -- {as_of} ({profile_name})\n"
    profile_link = PROFILE_NOTE_LINKS.get(profile_name, profile_name)
    link_line = f"Profile: [[{profile_link}]]\n"
    body = "\n".join(lines)
    snapshot = _format_snapshot(portfolio_state)

    note_path.write_text(header + "\n" + link_line + "\n" + body + "\n\n" + snapshot + "\n", encoding="utf-8")
    return note_path