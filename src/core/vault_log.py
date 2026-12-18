"""
core/vault_log.py

Writes a dated markdown note into the Obsidian vault summarizing what
happened on a given trading day/cycle -- shared by all three profiles,
since the file-writing mechanics are identical; only the content each
profile passes in differs.

Only ever called AFTER a transaction has actually been committed to the
saved portfolio state -- a discarded test run should never leave a note
behind, same discipline as the portfolio file itself.

Always includes a full portfolio snapshot (cash, invested, total value,
every open position) in addition to whatever day-specific lines the
caller passes in -- so the note is a complete daily picture even on a
day with zero transactions, not just a transaction log. When the caller
passes price_data (ticker -> OHLC DataFrame, same shape every runner
already fetches for its own trading logic), the snapshot also marks
every position to market and reports real unrealized P&L and
mark-to-market total value, not just cost basis.
"""

import datetime
import math
from pathlib import Path

from core.portfolio import total_invested, position_count, current_value, unrealized_pnl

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


def _format_snapshot(portfolio_state: dict, price_data: dict = None) -> str:
    invested = total_invested(portfolio_state)
    cash = portfolio_state["cash"]
    lines = [
        "## Portfolio snapshot",
        f"- Cash: {cash:.2f}",
        f"- Invested (cost basis): {invested:.2f}",
    ]

    if price_data is not None:
        market_value = current_value(portfolio_state, price_data)
        pnl = market_value - invested
        pnl_pct = (pnl / invested * 100) if invested > 0 else 0.0
        lines.append(f"- Market value of positions: {market_value:.2f} "
                      f"(unrealized P&L: {pnl:+.2f}, {pnl_pct:+.2f}%)")
        lines.append(f"- Total portfolio value (mark-to-market): {cash + market_value:.2f}")
    else:
        lines.append(f"- Total portfolio value (cost basis -- no live prices passed this call): "
                      f"{cash + invested:.2f}")

    lines.append(f"- Open positions: {position_count(portfolio_state)}")

    positions = portfolio_state.get("positions", [])
    if positions:
        lines.append("")
        if price_data is not None:
            lines.append("| Ticker | Sector | Shares | Entry price | Entry date | Cost | "
                          "Current price | Market value | Unrealized P&L |")
            lines.append("|---|---|---|---|---|---|---|---|---|")
            for p in positions:
                prices = price_data.get(p["ticker"])
                current_price = None
                if prices is not None and len(prices) > 0:
                    last_close = float(prices["Close"].iloc[-1])
                    if not math.isnan(last_close):
                        current_price = last_close
                if current_price is not None:
                    pos_value = p["shares"] * current_price
                    pos_pnl = pos_value - p["cost"]
                    pos_pnl_pct = (pos_pnl / p["cost"] * 100) if p["cost"] > 0 else 0.0
                    lines.append(
                        f"| {p['ticker']} | {p.get('sector', 'Unknown')} | {p['shares']} | "
                        f"{p['entry_price']:.2f} | {p['entry_date']} | {p['cost']:.2f} | "
                        f"{current_price:.2f} | {pos_value:.2f} | {pos_pnl:+.2f} ({pos_pnl_pct:+.2f}%) |"
                    )
                else:
                    lines.append(
                        f"| {p['ticker']} | {p.get('sector', 'Unknown')} | {p['shares']} | "
                        f"{p['entry_price']:.2f} | {p['entry_date']} | {p['cost']:.2f} | "
                        f"n/a | n/a | n/a |"
                    )
        else:
            lines.append("| Ticker | Sector | Shares | Entry price | Entry date | Cost |")
            lines.append("|---|---|---|---|---|---|")
            for p in positions:
                lines.append(
                    f"| {p['ticker']} | {p.get('sector', 'Unknown')} | {p['shares']} | "
                    f"{p['entry_price']:.2f} | {p['entry_date']} | {p['cost']:.2f} |"
                )
    return "\n".join(lines)


def write_vault_log(scenario: str, profile_name: str, lines: list, portfolio_state: dict,
                     as_of: str = None, price_data: dict = None) -> Path:
    """Writes a dated markdown note: TradingVault/Scenarios/<profile_name>/<scenario>/<date>.md.
    `lines` is the day-specific body (transactions, Profile 2's reasoning, etc.) the caller
    builds; `portfolio_state` is used to always append a full snapshot section after it.
    `price_data` (ticker -> OHLC DataFrame), when passed, lets the snapshot mark every
    position to its current price and report mark-to-market total value and unrealized
    P&L instead of only cost basis."""
    as_of = as_of or datetime.date.today().isoformat()
    scenario_dir = SCENARIOS_DIR / profile_name / scenario
    scenario_dir.mkdir(parents=True, exist_ok=True)
    note_path = scenario_dir / f"{as_of}.md"

    header = f"# {scenario} -- {as_of} ({profile_name})\n"
    profile_link = PROFILE_NOTE_LINKS.get(profile_name, profile_name)
    link_line = f"Profile: [[{profile_link}]]\n"
    body = "\n".join(lines)
    snapshot = _format_snapshot(portfolio_state, price_data)

    note_path.write_text(header + "\n" + link_line + "\n" + body + "\n\n" + snapshot + "\n", encoding="utf-8")
    return note_path