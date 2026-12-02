"""
core/verify_fundamentals.py

One-off audit: cross-checks yfinance's precomputed .info fields
(trailingPE, priceToBook, returnOnEquity, freeCashflow-derived yield)
against independently recomputed values from raw financial statements,
for the same tickers. Flags any field where the two disagree beyond a
tolerance -- this tells us WHICH .info fields to actually trust before
profile_2_screener.py relies on them for real decisions.

Not part of the daily pipeline. Run manually when auditing data quality.
"""

import yfinance as yf

TOLERANCE = 0.15  # 15% relative difference before flagging a mismatch


def _pct_diff(a, b):
    if a is None or b is None or b == 0:
        return None
    return abs(a - b) / abs(b)


def verify_ticker(ticker):
    t = yf.Ticker(ticker)
    info = t.info

    price = info.get("currentPrice") or info.get("regularMarketPrice")
    market_cap = info.get("marketCap")

    print(f"\n=== {ticker} ===")
    print(f"price={price}, market_cap={market_cap}")

    # P/E: recompute from trailing EPS
    info_pe = info.get("trailingPE")
    eps = info.get("trailingEps")
    recomputed_pe = (price / eps) if (price and eps) else None
    diff = _pct_diff(info_pe, recomputed_pe)
    flag = "  <-- MISMATCH" if diff is not None and diff > TOLERANCE else ""
    print(f"P/E: info={info_pe}, recomputed={recomputed_pe}, diff={diff}{flag}")

    # P/B: recompute from book value per share
    info_pb = info.get("priceToBook")
    book_value_per_share = info.get("bookValue")
    recomputed_pb = (price / book_value_per_share) if (price and book_value_per_share) else None
    diff = _pct_diff(info_pb, recomputed_pb)
    flag = "  <-- MISMATCH" if diff is not None and diff > TOLERANCE else ""
    print(f"P/B: info={info_pb}, recomputed={recomputed_pb}, diff={diff}{flag}")

    # ROE: recompute from net income / shareholder equity
    info_roe = info.get("returnOnEquity")
    try:
        net_income = t.financials.loc["Net Income"].iloc[0]
        equity = t.balance_sheet.loc["Stockholders Equity"].iloc[0]
        recomputed_roe = net_income / equity if equity else None
    except (KeyError, IndexError):
        recomputed_roe = None
    diff = _pct_diff(info_roe, recomputed_roe)
    flag = "  <-- MISMATCH" if diff is not None and diff > TOLERANCE else ""
    print(f"ROE: info={info_roe}, recomputed={recomputed_roe}, diff={diff}{flag}")

    # FCF yield: recompute from (operating cashflow - capex) / market cap
    info_free_cashflow = info.get("freeCashflow")
    info_fcf_yield = (info_free_cashflow / market_cap) if (info_free_cashflow is not None and market_cap) else None
    try:
        op_cashflow = t.cashflow.loc["Operating Cash Flow"].iloc[0]
        capex = t.cashflow.loc["Capital Expenditure"].iloc[0]  # usually reported negative
        recomputed_fcf = op_cashflow + capex
        recomputed_fcf_yield = (recomputed_fcf / market_cap) if market_cap else None
    except (KeyError, IndexError):
        recomputed_fcf_yield = None
    diff = _pct_diff(info_fcf_yield, recomputed_fcf_yield)
    flag = "  <-- MISMATCH" if diff is not None and diff > TOLERANCE else ""
    print(f"FCF yield: info={info_fcf_yield}, recomputed={recomputed_fcf_yield}, diff={diff}{flag}")


if __name__ == "__main__":
    for ticker in ["AAPL", "MSFT", "KO", "JNJ", "XOM"]:
        verify_ticker(ticker)