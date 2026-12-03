"""
tests/test_portfolio_resize.py

Covers the new partial-resize primitives added to core/portfolio.py for
Profile 3: add_to_position, trim_position, and resize_position. The
existing add_position/remove_position are untouched by this change and
already have their own coverage elsewhere (or are exercised indirectly by
Profile 1/2's own test suites) -- not re-tested here.
"""

import pytest

from core.portfolio import (
    add_position, add_to_position, trim_position, resize_position,
)


def _state_with_position(shares=10, entry_price=10.0, cash=1000.0):
    state = {"cash": cash, "positions": []}
    add_position(state, "AAA", "Tech", "2026-01-01", entry_price, shares)
    return state


# ---------------------------------------------------------------------------
# add_to_position
# ---------------------------------------------------------------------------

def test_add_to_position_increases_shares_and_cost():
    state = _state_with_position(shares=10, entry_price=10.0, cash=1000.0)  # cash after open: 1000-100=900
    add_to_position(state, "AAA", 5, 20.0)

    position = state["positions"][0]
    assert position["shares"] == 15
    assert position["cost"] == pytest.approx(100.0 + 100.0)  # 10@10 + 5@20
    assert state["cash"] == pytest.approx(900.0 - 100.0)


def test_add_to_position_recomputes_weighted_average_entry_price():
    state = _state_with_position(shares=10, entry_price=10.0)  # cost=100
    add_to_position(state, "AAA", 10, 20.0)  # cost += 200 -> total cost 300, shares 20

    position = state["positions"][0]
    assert position["entry_price"] == pytest.approx(300.0 / 20.0)  # 15.0


def test_add_to_position_leaves_entry_date_and_other_fields_untouched():
    state = _state_with_position()
    before = dict(state["positions"][0])
    add_to_position(state, "AAA", 5, 20.0)

    after = state["positions"][0]
    assert after["entry_date"] == before["entry_date"]
    assert after["sector"] == before["sector"]
    assert after["highest_close"] == before["highest_close"]


def test_add_to_position_raises_for_nonexistent_ticker():
    state = {"cash": 1000.0, "positions": []}
    with pytest.raises(ValueError):
        add_to_position(state, "ZZZ", 5, 20.0)


def test_add_to_position_raises_for_nonpositive_shares():
    state = _state_with_position()
    with pytest.raises(ValueError):
        add_to_position(state, "AAA", 0, 20.0)
    with pytest.raises(ValueError):
        add_to_position(state, "AAA", -5, 20.0)


# ---------------------------------------------------------------------------
# trim_position
# ---------------------------------------------------------------------------

def test_trim_position_decreases_shares_and_adds_cash():
    state = _state_with_position(shares=10, entry_price=10.0, cash=1000.0)  # cash after open: 900
    trim_position(state, "AAA", 4, 12.0)

    position = state["positions"][0]
    assert position["shares"] == 6
    assert state["cash"] == pytest.approx(900.0 + 4 * 12.0)


def test_trim_position_leaves_entry_price_unchanged():
    state = _state_with_position(shares=10, entry_price=10.0)
    trim_position(state, "AAA", 4, 999.0)  # trade price irrelevant to the remaining avg cost

    position = state["positions"][0]
    assert position["entry_price"] == pytest.approx(10.0)
    assert position["cost"] == pytest.approx(6 * 10.0)


def test_trim_position_raises_if_shares_to_sell_equals_or_exceeds_current():
    state = _state_with_position(shares=10)
    with pytest.raises(ValueError):
        trim_position(state, "AAA", 10, 12.0)
    with pytest.raises(ValueError):
        trim_position(state, "AAA", 15, 12.0)


def test_trim_position_raises_for_nonpositive_shares():
    state = _state_with_position()
    with pytest.raises(ValueError):
        trim_position(state, "AAA", 0, 12.0)


def test_trim_position_raises_for_nonexistent_ticker():
    state = {"cash": 1000.0, "positions": []}
    with pytest.raises(ValueError):
        trim_position(state, "ZZZ", 1, 12.0)


# ---------------------------------------------------------------------------
# resize_position
# ---------------------------------------------------------------------------

def test_resize_position_grows_when_target_is_higher():
    state = _state_with_position(shares=10, entry_price=10.0, cash=1000.0)
    resize_position(state, "AAA", 15, 20.0)

    position = state["positions"][0]
    assert position["shares"] == 15


def test_resize_position_shrinks_when_target_is_lower():
    state = _state_with_position(shares=10, entry_price=10.0, cash=1000.0)
    resize_position(state, "AAA", 4, 12.0)

    position = state["positions"][0]
    assert position["shares"] == 4


def test_resize_position_removes_entirely_when_target_is_zero():
    state = _state_with_position(shares=10, entry_price=10.0, cash=1000.0)
    resize_position(state, "AAA", 0, 12.0)

    assert state["positions"] == []
    assert state["cash"] == pytest.approx(900.0 + 10 * 12.0)


def test_resize_position_clamps_negative_target_to_full_exit():
    state = _state_with_position(shares=10, entry_price=10.0, cash=1000.0)
    resize_position(state, "AAA", -5, 12.0)

    assert state["positions"] == []


def test_resize_position_is_noop_when_target_equals_current():
    state = _state_with_position(shares=10, entry_price=10.0, cash=1000.0)
    before = dict(state["positions"][0])
    cash_before = state["cash"]

    resize_position(state, "AAA", 10, 999.0)

    assert state["positions"][0] == before
    assert state["cash"] == cash_before


def test_resize_position_raises_for_nonexistent_ticker():
    state = {"cash": 1000.0, "positions": []}
    with pytest.raises(ValueError):
        resize_position(state, "ZZZ", 5, 12.0)


def test_resize_position_round_trip_preserves_cash_accounting():
    """Grow then shrink back to the original size at the same price should
    leave cash exactly where it started (no phantom gain/loss from the
    resize machinery itself)."""
    state = _state_with_position(shares=10, entry_price=10.0, cash=1000.0)
    cash_after_open = state["cash"]

    resize_position(state, "AAA", 20, 10.0)
    resize_position(state, "AAA", 10, 10.0)

    assert state["cash"] == pytest.approx(cash_after_open)
    assert state["positions"][0]["shares"] == 10