"""Rules shared by fetch_data.py, rebuild_cache.py and check_data.py.

Standard library only, so the small scripts don't need yfinance or pandas.
"""

from datetime import date

# Two quarter-ends this many days apart are consecutive. The range allows for
# 12- to 16-week quarters; a missing quarter leaves a gap of about 180 days.
QUARTER_GAP_DAYS = (75, 115)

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
