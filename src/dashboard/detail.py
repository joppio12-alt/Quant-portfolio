"""
dashboard/detail.py
Scenario detail screen: built into the `detail_root` group that
dashboard.app creates and shows/hides. Everything here is read-only
except one thing -- fetching live prices for the scenario's currently
held tickers, done only when this screen's own Refresh button is
pressed (never automatically, never by the overview screen).
"""

import dearpygui.dearpygui as dpg

from dashboard.data import fetch_live_prices, latest_close
from dashboard.config import SCENARIOS

DETAIL_ROOT = "detail_root"

POSITIVE_COLOR = (80, 200, 120)
NEGATIVE_COLOR = (220, 90, 90)
NEUTRAL_COLOR = (200, 200, 205)
MUTED_COLOR = (140, 140, 148)


def _entry_for(scenario_key: str) -> dict:
    return next(e for e in SCENARIOS if e["scenario"] == scenario_key)


def _fmt_money(value) -> str:
    if value is None:
        return "--"
    return f"EUR {value:,.2f}"


def _fmt_pct(value) -> str:
    if value is None:
        return "--"
    sign = "+" if value >= 0 else ""
    return f"{sign}{value:.2f}%"


def _pnl_color(value) -> tuple:
    if value is None:
        return NEUTRAL_COLOR
    return POSITIVE_COLOR if value >= 0 else NEGATIVE_COLOR


def _build_equity_curve(curve) -> None:
    if len(curve) < 2:
        dpg.add_text("Not enough history yet for a chart", color=MUTED_COLOR)
        return
    xs = list(range(len(curve)))
    ys = [point[1] for point in curve]
    dates = [point[0] for point in curve]
    with dpg.plot(height=260, width=-1):
        xaxis = dpg.add_plot_axis(dpg.mvXAxis, label="Date")
        dpg.set_axis_ticks(xaxis, tuple(zip(dates, xs)))
        with dpg.plot_axis(dpg.mvYAxis, label="EUR"):
            dpg.add_line_series(xs, ys)


def _build_positions_table(snap, live_prices: dict) -> None:
    positions = snap.portfolio_state["positions"]
    if not positions:
        dpg.add_text("No open positions.", color=MUTED_COLOR)
        return

    total_market_value = snap.portfolio_state["cash"]
    rows = []
    for p in positions:
        price_df = live_prices.get(p["ticker"])
        current_price = latest_close(price_df)
        market_value = p["shares"] * current_price if current_price is not None else p["cost"]
        total_market_value += market_value
        rows.append((p, current_price, market_value))

    with dpg.table(header_row=True, borders_innerV=True, borders_outerV=True,
                   borders_outerH=True, resizable=True, policy=dpg.mvTable_SizingStretchProp):
        dpg.add_table_column(label="Ticker")
        dpg.add_table_column(label="Sector")
        dpg.add_table_column(label="Shares")
        dpg.add_table_column(label="Entry price")
        dpg.add_table_column(label="Entry date")
        dpg.add_table_column(label="Current price")
        dpg.add_table_column(label="Market value")
        dpg.add_table_column(label="Unrealized P&L")
        dpg.add_table_column(label="Weight")

        for p, current_price, market_value in rows:
            with dpg.table_row():
                dpg.add_text(p["ticker"])
                dpg.add_text(p["sector"])
                dpg.add_text(str(p["shares"]))
                dpg.add_text(f"{p['entry_price']:.2f}")
                dpg.add_text(p["entry_date"])
                if current_price is None:
                    dpg.add_text("--", color=MUTED_COLOR)
                else:
                    dpg.add_text(f"{current_price:.2f}")
                dpg.add_text(_fmt_money(market_value))
                pnl = market_value - p["cost"]
                pnl_pct = (pnl / p["cost"] * 100.0) if p["cost"] else 0.0
                dpg.add_text(f"{_fmt_money(pnl)} ({_fmt_pct(pnl_pct)})", color=_pnl_color(pnl))
                weight = (market_value / total_market_value * 100.0) if total_market_value else 0.0
                dpg.add_text(f"{weight:.1f}%")


def build(scenario_key: str, snap, on_back, refresh_prices: bool = True) -> None:
    """(Re)builds the detail screen's content for scenario_key inside
    DETAIL_ROOT. on_back is dashboard.app's callback to switch back to
    the overview screen."""
    dpg.delete_item(DETAIL_ROOT, children_only=True)

    entry = _entry_for(scenario_key)
    held_tickers = [p["ticker"] for p in snap.portfolio_state["positions"]]
    live_prices = fetch_live_prices(held_tickers) if refresh_prices else {}

    with dpg.group(parent=DETAIL_ROOT):
        with dpg.group(horizontal=True):
            dpg.add_button(label="< Back", callback=lambda s, a: on_back())
            dpg.add_spacer(width=20)
            dpg.add_text(f"{entry['profile_label']}  --  {entry['scenario_label']}")
            dpg.add_spacer(width=20)
            dpg.add_button(label="Refresh prices",
                            callback=lambda s, a: build(scenario_key, snap, on_back, refresh_prices=True))
        dpg.add_separator()

        with dpg.group(horizontal=True):
            dpg.add_text(f"Value: {_fmt_money(snap.current_total_value)}")
            dpg.add_spacer(width=20)
            dpg.add_text(f"P&L: {_fmt_money(snap.current_unrealized_pnl)} ({_fmt_pct(snap.total_return_pct)})",
                         color=_pnl_color(snap.current_unrealized_pnl))
            dpg.add_spacer(width=20)
            dd = snap.max_drawdown_pct
            dpg.add_text(f"Max drawdown: {_fmt_pct(dd) if dd is not None else '--'}", color=MUTED_COLOR)
            dpg.add_spacer(width=20)
            dpg.add_text(f"Open positions: {snap.open_position_count}", color=MUTED_COLOR)

        dpg.add_spacer(height=8)
        _build_equity_curve(snap.equity_curve())
        dpg.add_spacer(height=12)
        dpg.add_text("Open positions", color=(230, 230, 235))
        _build_positions_table(snap, live_prices)