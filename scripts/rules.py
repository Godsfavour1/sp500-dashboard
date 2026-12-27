"""Rules shared by fetch_data.py, rebuild_cache.py and check_data.py.

Standard library only, so the small scripts don't need yfinance or pandas.
"""

from datetime import date

# Raise this whenever the calculation of cached fundamentals changes. Older
# cache and metrics files are then ignored instead of being mixed in.
DATA_VERSION = 3

# GICS sub-industries where free cash flow isn't meaningful. Deposits, loans,
# trading positions and policy money run through operating cash flow. The rest
# of the Financials sector (Visa, S&P Global, insurance brokers) keeps FCF.
FCF_EXCLUDED = {
    "Diversified Banks", "Regional Banks",
    "Investment Banking & Brokerage",
    "Asset Management & Custody Banks",
    "Consumer Finance",
    "Commercial & Residential Mortgage Finance",
    "Life & Health Insurance", "Multi-line Insurance", "Property & Casualty Insurance", "Reinsurance",
}

# Yahoo tickers whose "Capital Expenditure" is not capital expenditure.
# WELL: it equals capitalized interest in Welltower's SEC filings ($34M in 2025),
# leaving out what the company spends on its properties.
CAPEX_UNRELIABLE = {"WELL"}

# Two quarter-ends this many days apart are consecutive. The range allows for
# 12- to 16-week quarters; a missing quarter leaves a gap of about 180 days.
QUARTER_GAP_DAYS = (75, 115)

# A shared fiscal year may end at most this long before the newest reported net
# income. Anything older is too out of date to compare with today's market cap.
MAX_YEAR_LAG_DAYS = 380

# "A year earlier" for average equity.
PRIOR_EQUITY_DAYS = 365
PRIOR_EQUITY_TOLERANCE = 45


def days_between(later: str, earlier: str) -> int:
    return (date.fromisoformat(later) - date.fromisoformat(earlier)).days


def is_full_period(ends: list[str]) -> bool:
    """True for one fiscal year-end, or four consecutive quarter-ends (newest first)."""
    if len(ends) == 1:
        return True
    lo, hi = QUARTER_GAP_DAYS
    return len(ends) == 4 and all(lo <= days_between(a, b) <= hi for a, b in zip(ends, ends[1:]))


def prior_equity_ok(latest: str, prior: str) -> bool:
    return abs(days_between(latest, prior) - PRIOR_EQUITY_DAYS) <= PRIOR_EQUITY_TOLERANCE


# Yahoo rounds period ends to the month end (Sep 27 becomes Sep 30), so dates
# this close together are the same period end.
SAME_DATE_DAYS = 10


def is_older(period_end: str, balance_date: str) -> bool:
    """True if an income period ends before the balance sheet it is used with."""
    return days_between(balance_date, period_end) > SAME_DATE_DAYS
