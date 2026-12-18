"""
tests/test_profile3_runner.py

Covers only the pure, side-effect-free pieces of profiles/profile_3/runner.py:
_blended_market_returns, _current_price, compute_exits, compute_trims,
compute_new_buy_candidates, compute_topup_candidates, allocate_trades, the
transaction-cost filter, and the fundamentals disk cache. None of these
touch yfinance, the portfolio state files, or stdin, so they're safe to run
anytime. run() itself (the orchestration + input() prompt) is intentionally
NOT unit tested here -- it's exercised as an integration smoke test by
actually running the module and answering 'n' at the commit prompt.
"""

import datetime
import pickle

import pandas as pd
import pytest

from profiles.profile_3.runner import (
    _blended_market_returns,
    _current_price,
    compute_exits,
    compute_trims,
    compute_new_buy_candidates,
    compute_topup_candidates,
    allocate_trades,
    get_fundamentals_cached,
    _load_fundamentals_cache,
    _save_fundamentals_cache,
    _estimate_fee,
    _passes_cost_filter,
    EXCHANGE_FEES,
    DEFAULT_EXCHANGE_FEE,
    US_EXCHANGE_FEE,
)
from core.fundamentals import Fundamentals


# ---------------------------------------------------------------------------
# _blended_market_returns
# ---------------------------------------------------------------------------

def _make_benchmark_df(closes):
    dates = pd.date_range("2026-01-01", periods=len(closes), freq="D")
    return pd.DataFrame({"Close": closes}, index=dates)


def test_blended_market_returns_averages_the_two_benchmarks():
    europe = _make_benchmark_df([100, 110, 121])   # +10%, +10%
    glob = _make_benchmark_df([200, 220, 198])      # +10%, -10%
    result = _blended_market_returns({"europe": europe, "global": glob})

    assert len(result) == 2  # first row dropped by pct_change
    assert result.iloc[0] == pytest.approx(0.10)
    assert result.iloc[1] == pytest.approx(0.0)  # (0.10 + -0.10) / 2


def test_blended_market_returns_only_uses_common_dates():
    dates_a = pd.date_range("2026-01-01", periods=3, freq="D")
    dates_b = pd.date_range("2026-01-02", periods=3, freq="D")  # offset by 1 day
    europe = pd.DataFrame({"Close": [100, 110, 121]}, index=dates_a)
    glob = pd.DataFrame({"Close": [200, 210, 220]}, index=dates_b)

    result = _blended_market_returns({"europe": europe, "global": glob})

    # Inner join leaves only 2026-01-02 and 2026-01-03 in common
    assert set(result.index) <= set(dates_a) & set(dates_b)


# ---------------------------------------------------------------------------
# _current_price
# ---------------------------------------------------------------------------

def test_current_price_returns_last_close():
    df = pd.DataFrame({"Close": [10.0, 11.0, 12.5]})
    assert _current_price({"AAA": df}, "AAA") == 12.5


def test_current_price_missing_ticker_returns_none():
    assert _current_price({}, "AAA") is None


def test_current_price_empty_dataframe_returns_none():
    assert _current_price({"AAA": pd.DataFrame({"Close": []})}, "AAA") is None


# ---------------------------------------------------------------------------
# compute_exits
# ---------------------------------------------------------------------------

def test_compute_exits_sells_tickers_dropped_from_target():
    held = {"AAA", "BBB"}
    target_tickers = {"AAA"}  # BBB fell out
    positions_by_ticker = {
        "BBB": {"ticker": "BBB", "shares": 10, "entry_price": 5.0},
    }
    price_data = {"BBB": pd.DataFrame({"Close": [6.0]})}

    exits, skipped = compute_exits(held, target_tickers, positions_by_ticker, price_data)

    assert skipped == []
    assert len(exits) == 1
    assert exits[0]["ticker"] == "BBB"
    assert exits[0]["shares"] == 10
    assert exits[0]["exit_price"] == 6.0
    assert exits[0]["proceeds"] == 60.0


def test_compute_exits_skips_tickers_with_no_price_data():
    held = {"BBB"}
    target_tickers = set()
    positions_by_ticker = {"BBB": {"ticker": "BBB", "shares": 10, "entry_price": 5.0}}
    price_data = {}  # no price for BBB

    exits, skipped = compute_exits(held, target_tickers, positions_by_ticker, price_data)

    assert exits == []
    assert skipped == ["BBB"]


def test_compute_exits_leaves_held_and_kept_tickers_alone():
    held = {"AAA"}
    target_tickers = {"AAA"}
    positions_by_ticker = {"AAA": {"ticker": "AAA", "shares": 5, "entry_price": 1.0}}
    price_data = {"AAA": pd.DataFrame({"Close": [1.5]})}

    exits, skipped = compute_exits(held, target_tickers, positions_by_ticker, price_data)

    assert exits == []
    assert skipped == []


# ---------------------------------------------------------------------------
# compute_trims
# ---------------------------------------------------------------------------

def test_compute_trims_shrinks_overweight_held_position():
    held = {"AAA"}
    target_tickers = {"AAA"}
    weights = pd.Series({"AAA": 0.1})  # target = 10% of 1000 = 100 -> 5 shares @ 20
    positions_by_ticker = {"AAA": {"ticker": "AAA", "shares": 20, "entry_price": 20.0}}
    price_data = {"AAA": pd.DataFrame({"Close": [20.0]})}

    trims, skipped = compute_trims(held, target_tickers, weights, price_data, positions_by_ticker, 1000.0)

    assert skipped == []
    assert len(trims) == 1
    assert trims[0]["ticker"] == "AAA"
    assert trims[0]["target_shares"] == 5
    assert trims[0]["shares_sold"] == 15
    assert trims[0]["proceeds"] == pytest.approx(300.0)


def test_compute_trims_ignores_positions_at_or_under_target():
    held = {"AAA"}
    target_tickers = {"AAA"}
    weights = pd.Series({"AAA": 0.5})  # target = 500 -> 50 shares @ 10, currently holding 20 (underweight)
    positions_by_ticker = {"AAA": {"ticker": "AAA", "shares": 20, "entry_price": 10.0}}
    price_data = {"AAA": pd.DataFrame({"Close": [10.0]})}

    trims, skipped = compute_trims(held, target_tickers, weights, price_data, positions_by_ticker, 1000.0)

    assert trims == []


def test_compute_trims_skips_missing_price():
    held = {"AAA"}
    target_tickers = {"AAA"}
    weights = pd.Series({"AAA": 0.1})
    positions_by_ticker = {"AAA": {"ticker": "AAA", "shares": 20, "entry_price": 10.0}}
    price_data = {}

    trims, skipped = compute_trims(held, target_tickers, weights, price_data, positions_by_ticker, 1000.0)

    assert trims == []
    assert skipped == ["AAA (no current price data)"]


def test_compute_trims_skips_cost_ineffective_trim():
    held = {"AAA"}
    target_tickers = {"AAA"}
    weights = pd.Series({"AAA": 0.1})  # target = 10 shares @ 10, current 11 -> trim 1 share = 10 EUR proceeds
    positions_by_ticker = {"AAA": {"ticker": "AAA", "shares": 11, "entry_price": 10.0}}
    price_data = {"AAA": pd.DataFrame({"Close": [10.0]})}

    trims, skipped = compute_trims(held, target_tickers, weights, price_data, positions_by_ticker, 1000.0)

    assert trims == []
    assert len(skipped) == 1
    assert "left at current size" in skipped[0]


# ---------------------------------------------------------------------------
# compute_new_buy_candidates
# ---------------------------------------------------------------------------

def test_compute_new_buy_candidates_sorts_by_weight_descending():
    target_tickers = {"AAA", "BBB", "CCC"}
    held = set()
    weights = pd.Series({"AAA": 0.1, "BBB": 0.5, "CCC": 0.3})
    sectors = {"AAA": "Tech", "BBB": "Health", "CCC": "Energy"}
    price_data = {
        "AAA": pd.DataFrame({"Close": [10.0]}),
        "BBB": pd.DataFrame({"Close": [20.0]}),
        "CCC": pd.DataFrame({"Close": [30.0]}),
    }

    candidates, skipped = compute_new_buy_candidates(
        target_tickers, held, weights, sectors, price_data, 10000.0,
    )

    assert skipped == []
    assert [c["ticker"] for c in candidates] == ["BBB", "CCC", "AAA"]
    assert all(c["kind"] == "new" for c in candidates)


def test_compute_new_buy_candidates_excludes_already_held():
    target_tickers = {"AAA", "BBB"}
    held = {"AAA"}
    weights = pd.Series({"AAA": 0.5, "BBB": 0.5})
    sectors = {}
    price_data = {
        "AAA": pd.DataFrame({"Close": [10.0]}),
        "BBB": pd.DataFrame({"Close": [10.0]}),
    }

    candidates, skipped = compute_new_buy_candidates(
        target_tickers, held, weights, sectors, price_data, 1000.0,
    )

    assert [c["ticker"] for c in candidates] == ["BBB"]


def test_compute_new_buy_candidates_skips_missing_or_zero_price():
    target_tickers = {"AAA", "BBB"}
    held = set()
    weights = pd.Series({"AAA": 0.5, "BBB": 0.5})
    sectors = {}
    price_data = {
        "AAA": pd.DataFrame({"Close": [0.0]}),  # zero price -- excluded
        # BBB missing entirely
    }

    candidates, skipped = compute_new_buy_candidates(
        target_tickers, held, weights, sectors, price_data, 1000.0,
    )

    assert candidates == []
    assert len(skipped) == 2


def test_compute_new_buy_candidates_skips_too_small_for_one_share():
    target_tickers = {"AAA"}
    held = set()
    weights = pd.Series({"AAA": 0.001})
    sectors = {}
    price_data = {"AAA": pd.DataFrame({"Close": [1000.0]})}

    candidates, skipped = compute_new_buy_candidates(
        target_tickers, held, weights, sectors, price_data, 1000.0,
    )

    assert candidates == []
    assert "too small for one share" in skipped[0]


def test_compute_new_buy_candidates_sector_defaults_to_unknown():
    target_tickers = {"AAA"}
    held = set()
    weights = pd.Series({"AAA": 0.5})
    sectors = {}
    price_data = {"AAA": pd.DataFrame({"Close": [10.0]})}

    candidates, _ = compute_new_buy_candidates(target_tickers, held, weights, sectors, price_data, 1000.0)

    assert candidates[0]["sector"] == "Unknown"


def test_compute_new_buy_candidates_skips_cost_ineffective_trade():
    target_tickers = {"AAA"}
    held = set()
    weights = pd.Series({"AAA": 0.05})  # target = 50 -> 5 shares @ 10 = 50 EUR, fee ratio too high
    sectors = {}
    price_data = {"AAA": pd.DataFrame({"Close": [10.0]})}

    candidates, skipped = compute_new_buy_candidates(target_tickers, held, weights, sectors, price_data, 1000.0)

    assert candidates == []
    assert len(skipped) == 1
    assert "AAA" in skipped[0]
    assert "not cost-effective" in skipped[0]


# ---------------------------------------------------------------------------
# compute_topup_candidates
# ---------------------------------------------------------------------------

def test_compute_topup_candidates_grows_underweight_held_position():
    held = {"AAA"}
    target_tickers = {"AAA"}
    weights = pd.Series({"AAA": 0.5})  # target = 500 -> 50 shares @ 10
    positions_by_ticker = {"AAA": {"ticker": "AAA", "shares": 20, "entry_price": 10.0}}
    price_data = {"AAA": pd.DataFrame({"Close": [10.0]})}

    candidates, skipped = compute_topup_candidates(
        held, target_tickers, weights, price_data, positions_by_ticker, 1000.0,
    )

    assert skipped == []
    assert len(candidates) == 1
    assert candidates[0]["ticker"] == "AAA"
    assert candidates[0]["kind"] == "topup"
    assert candidates[0]["shares"] == 30
    assert candidates[0]["target_shares"] == 50
    assert candidates[0]["cost"] == 300.0


def test_compute_topup_candidates_ignores_overweight_or_atsize_positions():
    held = {"AAA"}
    target_tickers = {"AAA"}
    weights = pd.Series({"AAA": 0.1})  # target = 100 -> 10 shares, currently holding 20 (overweight)
    positions_by_ticker = {"AAA": {"ticker": "AAA", "shares": 20, "entry_price": 10.0}}
    price_data = {"AAA": pd.DataFrame({"Close": [10.0]})}

    candidates, skipped = compute_topup_candidates(
        held, target_tickers, weights, price_data, positions_by_ticker, 1000.0,
    )

    assert candidates == []
    assert skipped == []


def test_compute_topup_candidates_sorted_by_weight_descending():
    held = {"AAA", "BBB"}
    target_tickers = {"AAA", "BBB"}
    weights = pd.Series({"AAA": 0.2, "BBB": 0.6})
    positions_by_ticker = {
        "AAA": {"ticker": "AAA", "shares": 1, "entry_price": 10.0},
        "BBB": {"ticker": "BBB", "shares": 1, "entry_price": 10.0},
    }
    price_data = {
        "AAA": pd.DataFrame({"Close": [10.0]}),
        "BBB": pd.DataFrame({"Close": [10.0]}),
    }

    candidates, skipped = compute_topup_candidates(
        held, target_tickers, weights, price_data, positions_by_ticker, 1000.0,
    )

    assert skipped == []
    assert [c["ticker"] for c in candidates] == ["BBB", "AAA"]


def test_compute_topup_candidates_skips_cost_ineffective_topup():
    held = {"AAA"}
    target_tickers = {"AAA"}
    # target 13 shares @ 10, current 9 -> add 4 shares = 40 EUR (< MIN_TRADE_VALUE=50,
    # so the cost filter should reject it). Weight is also chosen so the drift
    # (target vs. current weight, ~30.8%) clears REBALANCE_BAND_PCT (25%) on its
    # own -- otherwise the drift-band gate skips the candidate first and this
    # test never actually reaches the cost-filter path it's meant to check.
    weights = pd.Series({"AAA": 0.13})
    positions_by_ticker = {"AAA": {"ticker": "AAA", "shares": 9, "entry_price": 10.0}}
    price_data = {"AAA": pd.DataFrame({"Close": [10.0]})}

    candidates, skipped = compute_topup_candidates(
        held, target_tickers, weights, price_data, positions_by_ticker, 1000.0,
    )

    assert candidates == []
    assert len(skipped) == 1
    assert "not cost-effective" in skipped[0]


# ---------------------------------------------------------------------------
# Transaction cost filter
# ---------------------------------------------------------------------------

def test_estimate_fee_us_ticker_no_suffix():
    assert _estimate_fee("AAPL") == US_EXCHANGE_FEE


def test_estimate_fee_amsterdam_suffix():
    assert _estimate_fee("KPN.AS") == EXCHANGE_FEES[".AS"]


def test_estimate_fee_other_european_suffix_uses_default():
    assert _estimate_fee("BN.PA") == DEFAULT_EXCHANGE_FEE
    assert _estimate_fee("ENI.MI") == DEFAULT_EXCHANGE_FEE
    assert _estimate_fee("BAYN.DE") == DEFAULT_EXCHANGE_FEE


def test_passes_cost_filter_rejects_below_min_trade_value():
    assert _passes_cost_filter("AAPL", 10.0) is False


def test_passes_cost_filter_rejects_high_fee_ratio_even_above_min_value():
    # 100 EUR trade, US fee 2.00 -> ratio 2% > 1.5% cap
    assert _passes_cost_filter("AAPL", 100.0) is False


def test_passes_cost_filter_accepts_large_enough_trade():
    # 300 EUR trade, US fee 2.00 -> ratio 0.67%, well under cap
    assert _passes_cost_filter("AAPL", 300.0) is True


# ---------------------------------------------------------------------------
# allocate_trades
# ---------------------------------------------------------------------------

def test_allocate_trades_fills_highest_priority_first():
    candidates = [
        {"kind": "new", "ticker": "BBB", "weight": 0.5, "price": 100.0, "shares": 50, "cost": 5000.0},
        {"kind": "new", "ticker": "CCC", "weight": 0.3, "price": 50.0, "shares": 60, "cost": 3000.0},
    ]
    to_execute, skipped = allocate_trades(
        candidates, portfolio_value=10000.0, available_cash=10000.0, cash_reserve_pct=0.05,
    )

    assert skipped == []
    assert [c["ticker"] for c in to_execute] == ["BBB", "CCC"]


def test_allocate_trades_skips_candidate_breaching_reserve_but_continues_to_next():
    candidates = [
        {"kind": "new", "ticker": "AAA", "weight": 0.99, "price": 1.0, "shares": 990, "cost": 990.0},
        {"kind": "new", "ticker": "BBB", "weight": 0.001, "price": 1.0, "shares": 1, "cost": 1.0},
    ]
    to_execute, skipped = allocate_trades(
        candidates, portfolio_value=1000.0, available_cash=1000.0, cash_reserve_pct=0.5,  # reserve=500
    )
    total_cost = sum(c["cost"] for c in to_execute)
    assert 1000.0 - total_cost >= 500.0 - 1e-9


def test_allocate_trades_handles_mixed_new_and_topup_kinds():
    candidates = [
        {"kind": "topup", "ticker": "AAA", "weight": 0.5, "price": 10.0, "shares": 10,
         "cost": 100.0, "target_shares": 30},
        {"kind": "new", "ticker": "BBB", "weight": 0.3, "price": 10.0, "shares": 20,
         "sector": "Tech", "cost": 200.0},
    ]
    to_execute, skipped = allocate_trades(
        candidates, portfolio_value=1000.0, available_cash=1000.0, cash_reserve_pct=0.05,
    )
    assert skipped == []
    kinds = {c["ticker"]: c["kind"] for c in to_execute}
    assert kinds == {"AAA": "topup", "BBB": "new"}


def test_allocate_trades_does_not_mutate_inputs():
    candidates = [{"kind": "new", "ticker": "AAA", "weight": 0.5, "price": 10.0, "shares": 50, "cost": 500.0}]
    original = [dict(c) for c in candidates]
    allocate_trades(candidates, portfolio_value=1000.0, available_cash=1000.0, cash_reserve_pct=0.05)
    assert candidates == original


# ---------------------------------------------------------------------------
# Fundamentals cache
# ---------------------------------------------------------------------------

def _fake_fundamentals(ticker):
    return Fundamentals(ticker=ticker, pe=10.0, pb=1.0, roe=0.1,
                         debt_to_equity=0.5, fcf_yield=0.05, earnings_growth=0.02)


def test_fundamentals_cache_miss_fetches_and_saves(tmp_path, monkeypatch):
    cache_path = tmp_path / "fundamentals_cache.pkl"
    monkeypatch.setattr("profiles.profile_3.runner.fetch_fundamentals", _fake_fundamentals)

    result = get_fundamentals_cached(["AAA", "BBB"], "2026-12-03", cache_path=cache_path)

    assert set(result.keys()) == {"AAA", "BBB"}
    assert cache_path.exists()


def test_fundamentals_cache_hit_reuses_fresh_cache(tmp_path, monkeypatch):
    cache_path = tmp_path / "fundamentals_cache.pkl"
    calls = []

    def tracking_fetch(ticker):
        calls.append(ticker)
        return _fake_fundamentals(ticker)

    monkeypatch.setattr("profiles.profile_3.runner.fetch_fundamentals", tracking_fetch)

    get_fundamentals_cached(["AAA"], "2026-12-03", cache_path=cache_path)
    assert calls == ["AAA"]

    get_fundamentals_cached(["AAA"], "2026-12-03", cache_path=cache_path)
    assert calls == ["AAA"]  # unchanged -- second call hit the cache


def test_fundamentals_cache_refetches_only_new_tickers(tmp_path, monkeypatch):
    cache_path = tmp_path / "fundamentals_cache.pkl"
    calls = []

    def tracking_fetch(ticker):
        calls.append(ticker)
        return _fake_fundamentals(ticker)

    monkeypatch.setattr("profiles.profile_3.runner.fetch_fundamentals", tracking_fetch)

    get_fundamentals_cached(["AAA"], "2026-12-03", cache_path=cache_path)
    result = get_fundamentals_cached(["AAA", "BBB"], "2026-12-03", cache_path=cache_path)

    assert calls == ["AAA", "BBB"]
    assert set(result.keys()) == {"AAA", "BBB"}


def test_fundamentals_cache_stale_cache_triggers_full_refetch(tmp_path, monkeypatch):
    cache_path = tmp_path / "fundamentals_cache.pkl"
    stale_date = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    _save_fundamentals_cache({"AAA": _fake_fundamentals("AAA")}, stale_date, cache_path)

    calls = []

    def tracking_fetch(ticker):
        calls.append(ticker)
        return _fake_fundamentals(ticker)

    monkeypatch.setattr("profiles.profile_3.runner.fetch_fundamentals", tracking_fetch)

    get_fundamentals_cached(["AAA"], datetime.date.today().isoformat(),
                             cache_path=cache_path, max_staleness_days=7)

    assert calls == ["AAA"]


def test_fundamentals_cache_corrupt_file_falls_back_to_fetch(tmp_path, monkeypatch):
    cache_path = tmp_path / "fundamentals_cache.pkl"
    cache_path.write_bytes(b"not a pickle")

    monkeypatch.setattr("profiles.profile_3.runner.fetch_fundamentals", _fake_fundamentals)

    result = get_fundamentals_cached(["AAA"], "2026-12-03", cache_path=cache_path)
    assert "AAA" in result


def test_fundamentals_cache_force_refresh_ignores_fresh_cache(tmp_path, monkeypatch):
    cache_path = tmp_path / "fundamentals_cache.pkl"
    calls = []

    def tracking_fetch(ticker):
        calls.append(ticker)
        return _fake_fundamentals(ticker)

    monkeypatch.setattr("profiles.profile_3.runner.fetch_fundamentals", tracking_fetch)

    get_fundamentals_cached(["AAA"], "2026-12-03", cache_path=cache_path)
    get_fundamentals_cached(["AAA"], "2026-12-03", cache_path=cache_path, force_refresh=True)

    assert calls == ["AAA", "AAA"]


def test_fundamentals_cache_fetch_failure_is_skipped_not_raised(tmp_path, monkeypatch):
    cache_path = tmp_path / "fundamentals_cache.pkl"

    def failing_fetch(ticker):
        if ticker == "BAD":
            raise ValueError("no data")
        return _fake_fundamentals(ticker)

    monkeypatch.setattr("profiles.profile_3.runner.fetch_fundamentals", failing_fetch)

    result = get_fundamentals_cached(["AAA", "BAD"], "2026-12-03", cache_path=cache_path)

    assert "AAA" in result
    assert "BAD" not in result


def test_load_fundamentals_cache_missing_file_returns_none(tmp_path):
    assert _load_fundamentals_cache(tmp_path / "nope.pkl") is None


def test_save_fundamentals_cache_does_not_persist_empty_result(tmp_path):
    cache_path = tmp_path / "fundamentals_cache.pkl"
    _save_fundamentals_cache({}, "2026-12-03", cache_path)
    assert not cache_path.exists()