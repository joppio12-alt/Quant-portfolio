"""
dashboard/app.py
Overview screen: one column per profile (built dynamically from the
distinct profile_labels in dashboard.config.SCENARIOS, in the order they
first appear -- so Profile 4/5 just add new columns later with no layout
changes), each column stacking that profile's scenario cards vertically.
Column widths come from a Dear PyGui table with a stretch-same policy;
card HEIGHTS are computed from the current window size divided by how
many scenarios are in that column, recomputed on every resize so the
layout actually fills the window instead of leaving blank space or
clipping content. Data is only re-read from disk on an explicit Refresh
(or at startup) -- a window resize re-lays-out the cached snapshots,
never hits the data files again. No detail/drill-down screen yet
(step 4) and no trade history (step 5) -- just the mark-to-market
summary + an equity-curve sparkline.
"""

import dearpygui.dearpygui as dpg

from dashboard.data import load_all
from dashboard.config import SCENARIOS

MIN_CARD_HEIGHT = 170
CARD_SPACING = 10
HEADER_RESERVED = 100  # title row + separator + table header + margins (approx -- tune if things still don't quite fit)

POSITIVE_COLOR = (80, 200, 120)
NEGATIVE_COLOR = (220, 90, 90)
NEUTRAL_COLOR = (200, 200, 205)
MUTED_COLOR = (140, 140, 148)

TABLE_TAG = "profiles_table"

_last_snapshots = None  # cache: a window resize only re-lays-out this, never re-reads the data files


def _profile_order() -> list:
    seen = []
    for entry in SCENARIOS:
        if entry["profile_label"] not in seen:
            seen.append(entry["profile_label"])
    return seen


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


def _build_sparkline(parent_tag, curve, height: int) -> None:
    if len(curve) < 2:
        dpg.add_text("Not enough history yet for a chart", parent=parent_tag, color=MUTED_COLOR)
        return
    xs = list(range(len(curve)))
    ys = [point[1] for point in curve]
    with dpg.plot(height=height, width=-1, parent=parent_tag, no_title=True,
                  no_mouse_pos=True, no_menus=True, no_box_select=True):
        dpg.add_plot_axis(dpg.mvXAxis, no_tick_labels=True, no_tick_marks=True,
                           no_gridlines=True)
        with dpg.plot_axis(dpg.mvYAxis, no_tick_labels=True, no_tick_marks=True,
                            no_gridlines=True):
            dpg.add_line_series(xs, ys)


def _compute_card_height(scenarios_in_column: int) -> int:
    client_height = dpg.get_viewport_client_height() or dpg.get_viewport_height()
    available = client_height - HEADER_RESERVED
    spacing_total = CARD_SPACING * max(0, scenarios_in_column - 1)
    height = (available - spacing_total) / max(1, scenarios_in_column)
    return max(MIN_CARD_HEIGHT, int(height))


def _build_card(scenario_key: str, snap, card_height: int) -> None:
    card_tag = f"card_{scenario_key}"
    if dpg.does_item_exist(card_tag):
        dpg.delete_item(card_tag)
    with dpg.child_window(tag=card_tag, width=-1, height=card_height, border=True):
        dpg.add_text(snap.scenario_label)
        dpg.add_spacer(height=4)
        dpg.add_text(_fmt_money(snap.current_total_value))
        dpg.add_text(
            f"{_fmt_money(snap.current_unrealized_pnl)}  ({_fmt_pct(snap.total_return_pct)})",
            color=_pnl_color(snap.current_unrealized_pnl),
        )
        dpg.add_spacer(height=4)
        FIXED_CONTENT_HEIGHT = 170  # everything in the card except the chart: label, money, pnl, spacers, info row, button, padding
        chart_height = max(50, card_height - FIXED_CONTENT_HEIGHT)
        sparkline_parent = dpg.add_group()
        _build_sparkline(sparkline_parent, snap.equity_curve(), chart_height)
        dpg.add_spacer(height=4)
        with dpg.group(horizontal=True):
            dpg.add_text(f"{snap.open_position_count} open", color=MUTED_COLOR)
            dpg.add_text(f"  |  updated {snap.last_updated or '--'}", color=MUTED_COLOR)
        dpg.add_button(
            label="View details",
            width=-1,
            callback=lambda s, a, u=scenario_key: print(
                f"[dashboard] detail view for '{u}' not built yet (step 4)"
            ),
        )


def _build_overview() -> None:
    """Rebuilds the table purely from the cached _last_snapshots -- this
    is what the viewport resize callback calls, so dragging the window
    never re-reads the data files, only recomputes layout."""
    if _last_snapshots is None:
        return
    if dpg.does_item_exist(TABLE_TAG):
        dpg.delete_item(TABLE_TAG)

    profiles = _profile_order()

    with dpg.table(tag=TABLE_TAG, header_row=True, parent="primary_window",
                    policy=dpg.mvTable_SizingStretchSame,
                    borders_innerV=True, borders_outerV=True, borders_outerH=True,
                    resizable=False):
        for profile_label in profiles:
            dpg.add_table_column(label=profile_label)

        with dpg.table_row():
            for profile_label in profiles:
                with dpg.group():
                    scenarios_for_profile = [
                        e for e in SCENARIOS if e["profile_label"] == profile_label
                    ]
                    card_height = _compute_card_height(len(scenarios_for_profile))
                    for entry in scenarios_for_profile:
                        scenario_key = entry["scenario"]
                        _build_card(scenario_key, _last_snapshots[scenario_key], card_height)
                        dpg.add_spacer(height=CARD_SPACING)


def _load_and_rebuild() -> None:
    """Re-reads every scenario's files, then rebuilds. Use for Refresh /
    startup -- never bind this directly to the resize callback, or every
    frame of a window drag would hit disk 6 times."""
    global _last_snapshots
    _last_snapshots = load_all()
    _build_overview()


def main():
    dpg.create_context()
    dpg.create_viewport(title="Quant Portfolio Dashboard", width=1200, height=820)

    with dpg.theme() as global_theme:
        with dpg.theme_component(dpg.mvAll):
            dpg.add_theme_color(dpg.mvThemeCol_WindowBg, (16, 17, 22), category=dpg.mvThemeCat_Core)
            dpg.add_theme_color(dpg.mvThemeCol_ChildBg, (26, 28, 34), category=dpg.mvThemeCat_Core)
            dpg.add_theme_color(dpg.mvThemeCol_Border, (45, 48, 56), category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_ChildRounding, 8, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 4, category=dpg.mvThemeCat_Core)
    dpg.bind_theme(global_theme)

    with dpg.window(tag="primary_window"):
        with dpg.group(horizontal=True):
            dpg.add_text("Quant Portfolio Dashboard", color=(230, 230, 235))
            dpg.add_spacer(width=20)
            dpg.add_button(label="Refresh", callback=lambda s, a: _load_and_rebuild())
        dpg.add_separator()

    _load_and_rebuild()
    dpg.set_viewport_resize_callback(lambda s, a: _build_overview())

    dpg.setup_dearpygui()
    dpg.set_primary_window("primary_window", True)
    dpg.show_viewport()
    dpg.start_dearpygui()
    dpg.destroy_context()


if __name__ == "__main__":
    main()