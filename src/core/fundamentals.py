"""
core/fundamentals.py

Fetches fundamental/valuation metrics per ticker via yfinance.

IMPORTANT (verified 2026-12-02 via core/verify_fundamentals.py):
- yfinance's precomputed info["trailingPE"] and info["priceToBook"] match
  an independent recomputation from price/EPS and price/book-value-per-
  share almost exactly (diffs ~1e-8) -- trustworthy, used as-is.
- yfinance's precomputed info["returnOnEquity"] and the FCF yield derived
  from info["freeCashflow"] did NOT reliably match independent
  recomputation from raw statements -- mismatches of 13-96% observed
  across a 5-ticker test, including MSFT's freeCashflow field being off
  by 95% from (operating cashflow - capex). These two are therefore
  computed directly from raw statements here, never taken from .info.
- yfinance sometimes returns float('nan') instead of omitting a missing
  field -- every field is sanitized through _clean() so NaN/inf are
  normalized to None, never silently propagated downstream.

Extended 2026-12-15 (Profile 4 / PEAD research, see
claude/profile-4-event-driven-research.md): market_cap, avg_volume, and
analyst_coverage added. market_cap was already being fetched internally
for the FCF-yield calc but never exposed on the Fundamentals object;
avg_volume and analyst_coverage are new .info reads, same _clean()
treatment, no extra network round-trip since .info is already fetched
once per ticker. These three are the "hard to arbitrage" proxies the
PEAD literature review ties the surviving drift to (small/illiquid/
low-analyst-coverage names) -- added here rather than as a
Profile-4-local fetch because they're generically useful size/liquidity/
coverage signals, not something specific to one profile's logic, same
reasoning that put pe/pb/roe/etc. here instead of in a profile module.
numberOfAnalystOpinions is known to be patchy in yfinance for some
tickers (frequently None) -- callers should treat a None here as "unknown
coverage," not "zero coverage," and fall back to size/liquidity alone if
it's missing often enough in practice to be unusable as a hard filter.
"""

import math
import yfinance as yf


def _clean(value):
    """Treats NaN/inf the same as missing."""
    if value is None:
        return None
    try:
        return value if math.isfinite(value) else None
    except TypeError:
        return value


class Fundamentals:
    def __init__(self, ticker, pe=None, pb=None, roe=None,
                 debt_to_equity=None, fcf_yield=None, earnings_growth=None,
                 market_cap=None, avg_volume=None, analyst_coverage=None):
        self.ticker = ticker
        self.pe = pe
        self.pb = pb
        self.roe = roe
        self.debt_to_equity = debt_to_equity
        self.fcf_yield = fcf_yield
        self.earnings_growth = earnings_growth
        self.market_cap = market_cap
        self.avg_volume = avg_volume
        self.analyst_coverage = analyst_coverage

    def __repr__(self):
        return (f"Fundamentals({self.ticker}: PE={self.pe}, PB={self.pb}, "
                f"ROE={self.roe}, D/E={self.debt_to_equity}, "
                f"FCF yield={self.fcf_yield}, earnings growth={self.earnings_growth}, "
                f"market cap={self.market_cap}, avg volume={self.avg_volume}, "
                f"analyst coverage={self.analyst_coverage})")


def fetch_fundamentals(ticker):
    """ROE and FCF yield are computed directly from raw statements (see
    module docstring); P/E, P/B, market cap, average volume, and analyst
    coverage are taken from .info (the first three cross-checked
    reliable; avg_volume/analyst_coverage are new as of 2026-12-15 and
    not independently cross-checked the way PE/PB were -- see module
    docstring's caveat on analyst_coverage specifically). Every field is
    NaN/inf-sanitized via _clean()."""
    t = yf.Ticker(ticker)
    info = t.info

    pe = _clean(info.get("trailingPE"))
    pb = _clean(info.get("priceToBook"))
    debt_to_equity = _clean(info.get("debtToEquity"))
    earnings_growth = _clean(info.get("earningsGrowth"))
    market_cap = _clean(info.get("marketCap"))
    avg_volume = _clean(info.get("averageVolume"))
    analyst_coverage = _clean(info.get("numberOfAnalystOpinions"))

    roe = None
    try:
        net_income = t.financials.loc["Net Income"].iloc[0]
        equity = t.balance_sheet.loc["Stockholders Equity"].iloc[0]
        roe = _clean(net_income / equity if equity else None)
    except (KeyError, IndexError):
        pass

    fcf_yield = None
    try:
        op_cashflow = t.cashflow.loc["Operating Cash Flow"].iloc[0]
        capex = t.cashflow.loc["Capital Expenditure"].iloc[0]  # usually negative
        free_cashflow = op_cashflow + capex
        fcf_yield = _clean(free_cashflow / market_cap if market_cap else None)
    except (KeyError, IndexError):
        pass

    return Fundamentals(
        ticker=ticker, pe=pe, pb=pb, roe=roe,
        debt_to_equity=debt_to_equity, fcf_yield=fcf_yield,
        earnings_growth=earnings_growth, market_cap=market_cap,
        avg_volume=avg_volume, analyst_coverage=analyst_coverage,
    )


if __name__ == "__main__":
    for ticker in ["AAPL", "MSFT", "KO"]:
        print(fetch_fundamentals(ticker))