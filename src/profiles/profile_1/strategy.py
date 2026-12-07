"""
profile_1_trend_momentum.py
Profile 1: trend-following with a momentum trigger.
Entry requires an established uptrend (price above a rising 50-day SMA)
plus a fresh momentum signal (RSI crossing above 50, or MACD crossing
above its signal line). Stop is set a fixed ATR multiple below price.

Also defines Profile 1's exit rules: a trailing stop (ratchets up with
the highest close since entry), a trend-break exit (price falls back
below the 50-day SMA), and a time-stop for positions that are neither
working nor stopped out after ~6 weeks. These exit rules, like the
entry rules, are specific to this profile -- a different profile would
define its own.
"""

import datetime

import pandas as pd
from core.signals import get_price_history, add_indicators
from core.risk import add_position_size

PROFILE_1_CONFIG = {
    "trend_lookback": 10,
    "rsi_threshold": 50,
    "atr_stop_multiplier": 2.0,            # entry stop distance -- drives position sizing, don't change for this experiment
    "trailing_stop_atr_multiplier": 2.5,   # trailing-stop distance -- confirmed optimal, bracketed both sides (1.5/2.5 in-sample, 2.25 via walk-forward) -- all regressions
    "min_holding_days_for_trailing_stop": 5,  # confirmed -- blocks the trailing stop from firing on entry-day noise (5: 9.59%/0.65 vs 0: 6.13%/0.45)
    "time_stop_trading_days": 20,  # confirmed in-sample (20 vs 30: 9.59%/0.65 vs 7.12%/0.50); walk-forward showed a 3-way tie with 25/30 -- likely insensitive, kept at 20
    "trend_break_buffer_pct": -0.01,  # confirmed -- triggers trend_break ~1% before a full SMA50 cross, cutting losses earlier  # NEW -- requires price to close this % below sma50, not just any touch; 0.0 = no-op, matches prior behavior  # ~6 weeks -- starting assumption, pending backtest validation
    "min_entry_cushion_pct": 0.0,  # NEW -- requires price to be at least this % above sma50 at entry; 0.0 = no-op, matches prior behavior
}



def add_entry_signal(df: pd.DataFrame, config: dict = PROFILE_1_CONFIG) -> pd.DataFrame:
    df = df.copy()

    sma_rising = df["sma50"] > df["sma50"].shift(config["trend_lookback"])
    price_above_sma = df["Close"] > df["sma50"]
    trend_ok = price_above_sma & sma_rising

    rsi_cross_up = (df["rsi14"] >= config["rsi_threshold"]) & (df["rsi14"].shift(1) < config["rsi_threshold"])
    macd_cross_up = (df["macd"] > df["macd_signal"]) & (df["macd"].shift(1) <= df["macd_signal"].shift(1))
    momentum_trigger = rsi_cross_up | macd_cross_up

    cushion_pct = (df["Close"] - df["sma50"]) / df["sma50"]
    cushion_ok = cushion_pct >= config.get("min_entry_cushion_pct", 0.0)
    df["entry_signal"] = trend_ok & momentum_trigger & cushion_ok
    df["stop_price"] = df["Close"] - config["atr_stop_multiplier"] * df["atr14"]

    return df


def trading_days_held(entry_date: str, as_of_date: datetime.date = None) -> int:
    entry = datetime.date.fromisoformat(entry_date)
    reference = as_of_date or datetime.date.today()
    calendar_days = (reference - entry).days
    return int(calendar_days * 5 / 7)  # rough trading-day approximation, ignores holidays


def check_exit(position: dict, today_row, config: dict = PROFILE_1_CONFIG, as_of_date: datetime.date = None) -> dict:
    close = today_row["Close"]
    sma50 = today_row["sma50"]

    highest_close = max(position.get("highest_close", position["entry_price"]), close)
    atr_at_entry = position.get("atr_at_entry", today_row["atr14"])
    trailing_multiplier = config.get("trailing_stop_atr_multiplier", config["atr_stop_multiplier"])
    trailing_stop = highest_close - trailing_multiplier * atr_at_entry

    days_held = trading_days_held(position["entry_date"], as_of_date)
    min_days_for_trailing = config.get("min_holding_days_for_trailing_stop", 0)

    if days_held >= min_days_for_trailing and close <= trailing_stop:
        return {"exit": True, "reason": "trailing_stop", "exit_price": close, "highest_close": highest_close}

    trend_break_buffer = config.get("trend_break_buffer_pct", 0.0)
    if close < sma50 * (1 - trend_break_buffer):
        return {"exit": True, "reason": "trend_break", "exit_price": close, "highest_close": highest_close}

    if days_held >= config["time_stop_trading_days"]:
        unrealized_pnl = (close - position["entry_price"]) * position["shares"]
        if unrealized_pnl <= 0:
            return {"exit": True, "reason": "time_stop", "exit_price": close, "highest_close": highest_close}

    return {"exit": False, "reason": None, "exit_price": None, "highest_close": highest_close}

def compute_volatility_trim_target(position: dict, today_row, portfolio_value: float,
                                    config: dict = PROFILE_1_CONFIG, risk_pct: float = 0.01):
    """NOT CALLED ANYWHERE -- built in advance in case Profile 1 ever wants
    a trim concept, deliberately left unwired (not imported by
    core/daily_runner.py, not referenced by check_exit). Needs a real
    design/backtest pass, like every other confirmed parameter in this
    profile, before ever being activated.

    This is NOT the same kind of trim as Profile 2's: Profile 2's TRIM is
    a conviction/margin-of-safety judgment call, which Profile 1 has no
    equivalent of at all -- it's fully rules-based, no qualitative
    judgment anywhere. This is a pure risk-control recalculation instead,
    so it doesn't contradict "a broken trend is cut decisively, not
    averaged into": it isn't a reaction to the trend weakening, only to
    volatility (ATR) having risen since entry. The idea: re-derive the
    share count that would keep this position's dollar risk at its
    current trailing-stop distance in line with the same risk_pct
    target used to size it when it was opened -- "risk defined upfront"
    extended to mean risk stays current, not reopened to judgment.

    Returns a lower target share count if today's ATR implies the
    position is now risking meaningfully more than its original budget,
    else None (no trim warranted). risk_pct is a placeholder here --
    reconcile with core/risk.py's actual RISK_PCT constant before ever
    activating this."""
    atr_at_entry = position.get("atr_at_entry", today_row["atr14"])
    atr_now = today_row["atr14"]
    if atr_at_entry is None or atr_at_entry <= 0 or atr_now <= atr_at_entry:
        return None  # volatility hasn't risen since entry -- nothing to correct

    trailing_multiplier = config.get("trailing_stop_atr_multiplier", config["atr_stop_multiplier"])
    risk_per_share_now = trailing_multiplier * atr_now
    if risk_per_share_now <= 0:
        return None

    current_shares = position["shares"]
    target_dollar_risk = risk_pct * portfolio_value
    target_shares = int(target_dollar_risk // risk_per_share_now)

    if target_shares < current_shares:
        return target_shares
    return None

if __name__ == "__main__":
    ticker = "ASML.AS"
    prices = get_price_history(ticker)
    result = add_indicators(prices)
    result = add_entry_signal(result)
    result = add_position_size(result, portfolio_value=20000)

    signals_found = result[result["entry_signal"]]
    print(f"Entry signals found for {ticker} in the last year:")
    print(signals_found[["Close", "sma50", "rsi14", "macd", "macd_signal", "stop_price", "position_shares", "position_cost"]])

    if not signals_found.empty:
        first_signal_date = signals_found.index[0]
        first_signal_row = signals_found.iloc[0]
        fake_position = {
            "entry_date": first_signal_date.date().isoformat(),
            "entry_price": first_signal_row["Close"],
            "shares": int(first_signal_row["position_shares"]),
            "highest_close": first_signal_row["Close"],
            "atr_at_entry": first_signal_row["atr14"],
        }
        latest_row = result.iloc[-1]
        exit_check = check_exit(fake_position, latest_row)
        print(f"\nExit check for a position opened on {first_signal_date.date()}: {exit_check}")