"""Up-to-date 12-month figures from SEC EDGAR's companyfacts API.

Used only for stocks where Yahoo is missing recent quarters.

  12 months = latest fiscal year + current year-to-date - same year-to-date last year

Companies use different XBRL tags, so nothing is assumed from a tag's name.
A tag is accepted only if its last two fiscal years equal the figures Yahoo
reports for the same years, which keeps one definition across the site. All
facts are matched on their start and end dates. If anything is missing,
ambiguous or restated, the result is None and the older figures are kept.

SEC asks for contact details with every request. They are read from the
SEC_USER_AGENT environment variable, e.g. "sp500-dashboard you@example.com".
"""

from __future__ import annotations

import os
import sys
import time
from datetime import date, timedelta

import requests

from rules import PRIOR_EQUITY_DAYS, SAME_DATE_DAYS, days_between, prior_equity_ok

URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{:010d}.json"
SECONDS_BETWEEN_REQUESTS = 0.25   # 4 a second; SEC's limit is 10
MATCH = 0.001                     # tag and Yahoo must agree within 0.1%
MAX_RESTATEMENT = 0.01            # of the 12-month figure

PPE = "PaymentsToAcquirePropertyPlantAndEquipment"
NET_INCOME = [["NetIncomeLossAvailableToCommonStockholdersBasic"], ["NetIncomeLoss"], ["ProfitLoss"]]
OPERATING_CASH_FLOW = [["NetCashProvidedByUsedInOperatingActivities"],
                       ["NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]]
CAPEX = [[PPE], ["PaymentsToAcquireProductiveAssets"], ["PaymentsToDevelopRealEstateAssets"],
         ["PaymentsToAcquireFurnitureAndFixtures"], ["PaymentsToAcquireIntangibleAssets"],
         [PPE, "PaymentsToAcquireIntangibleAssets"], [PPE, "PaymentsForSoftware"],
         [PPE, "PaymentsToAcquireLeasesHeldForInvestment"]]
EQUITY = ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]


# ---------------------------------------------------------------- download
class SecClient:
    """One request at a time, well under SEC's limit. Stops asking if refused."""

    def __init__(self):
        agent = os.environ.get("SEC_USER_AGENT", "").strip()
        self.available = "@" in agent
        self._last = 0.0
        self._session = requests.Session()
        self._session.headers["User-Agent"] = agent
        if not self.available:
            print("SEC_USER_AGENT is not set (it needs a contact email), so SEC figures are skipped")

    def company_facts(self, cik: int) -> dict | None:
        """The company's facts, or None if they can't be downloaded now."""
        for attempt in range(3):
            if not self.available:
                return None
            time.sleep(max(0.0, self._last + SECONDS_BETWEEN_REQUESTS - time.monotonic()))
            self._last = time.monotonic()
            try:
                r = self._session.get(URL.format(cik), timeout=30)
                if r.status_code == 403:
                    print("SEC refused the request; skipping SEC figures for this run", file=sys.stderr)
                    self.available = False
                    return None
                if r.status_code == 404:
                    return {"facts": {}}
                r.raise_for_status()
                return r.json()
            except (requests.RequestException, ValueError) as e:
                print(f"  SEC request for CIK {cik} failed ({type(e).__name__})", file=sys.stderr)
                time.sleep(5 + attempt * 10)
        return None


# ---------------------------------------------------------------- facts
def _facts(data: dict, tag: str) -> dict:
    """{(start, end): [(filed, value, form), ...]} in dollars, oldest filing first."""
    out: dict = {}
    for x in data.get("facts", {}).get("us-gaap", {}).get(tag, {}).get("units", {}).get("USD", []):
        out.setdefault((x.get("start"), x["end"]), []).append((x["filed"], x["val"], x["form"]))
    for filings in out.values():
        filings.sort(key=lambda f: f[0])
    return out


def _near(a: str, b: str) -> bool:
    return abs(days_between(a, b)) <= SAME_DATE_DAYS


def _shift(day: str, days: int) -> str:
    return str(date.fromisoformat(day) + timedelta(days=days))


def _find(facts: dict, start: str, end: str):
    """The one period with these start and end dates, or None if absent or ambiguous."""
    hits = [k for k in facts if k[0] and _near(k[0], start) and _near(k[1], end)]
    return hits[0] if len(hits) == 1 else None


def _fiscal_years(facts: dict) -> list:
    """Fiscal years from annual reports, newest first. (Amazon also reports rolling
    12-month figures in its quarterly reports; those are not fiscal years.)"""
    years = [k for k, filings in facts.items() if k[0] and 350 <= days_between(k[1], k[0]) <= 380
             and any(form.startswith("10-K") for _, _, form in filings)]
    return sorted(years, key=lambda k: k[1], reverse=True)


def twelve_months(facts: dict, end: str) -> dict | None:
    """Twelve months ending on `end`, for one tag."""
    years = [y for y in _fiscal_years(facts) if days_between(y[1], end) <= SAME_DATE_DAYS]
    if not years:
        return None
    year = years[0]
    filed, annual = facts[year][-1][:2]
    if _near(year[1], end):
        return {"value": annual, "end": year[1], "year": year, "parts": [annual]}

    ytd = _find(facts, _shift(year[1], 1), end)
    if ytd is None:
        return None
    prior = _find(facts, year[0], _shift(ytd[1], -365))
    if prior is None:
        return None
    new, old = facts[ytd][-1][1], facts[prior][-1][1]
    value = annual + new - old

    # If last year's figure was restated after the annual report, the two no longer
    # describe the same business (e.g. after a spin-off) and can't be combined.
    before = [v for f, v, _ in facts[prior] if f <= filed]
    if before and abs(old - before[-1]) > MAX_RESTATEMENT * abs(value):
        return None
    return {"value": value, "end": ytd[1], "year": year, "parts": [annual, new, old]}


def _matches_yahoo(facts: list[dict], yahoo: dict, year: tuple) -> bool:
    """True if the tags add up to Yahoo's figures for two fiscal years, including `year`."""
    if len(yahoo) < 2 or not any(_near(d, year[1]) for d in yahoo):
        return False
    for day, expected in yahoo.items():
        total = 0.0
        for f in facts:
            hit = [y for y in _fiscal_years(f) if _near(y[1], day)]
            if not hit:
                return False
            total += f[hit[0]][-1][1]
        if abs(total - expected) > MATCH * abs(expected):
            return False
    return True


def figure(data: dict, choices: list[list[str]], yahoo: dict, end: str) -> dict | None:
    """Twelve months to `end`, using the first tags that match Yahoo's definition."""
    for tags in choices:
        facts = [_facts(data, t) for t in tags]
        parts = [twelve_months(f, end) for f in facts]
        if any(p is None for p in parts) or len({p["end"] for p in parts}) != 1:
            continue
        if _matches_yahoo(facts, yahoo, parts[0]["year"]):
            return {"value": float(sum(p["value"] for p in parts)), "end": parts[0]["end"], "tags": tags,
                    "parts": [float(sum(x)) for x in zip(*(p["parts"] for p in parts))]}
    return None


# ---------------------------------------------------------------- one stock
def update_flows(entry: dict, data: dict) -> bool:
    """Bring income and cash flow up to the balance sheet date. All or nothing.

    `entry["fy"]` holds Yahoo's last two fiscal years for each figure.
    """
    fy, end = entry["fy"], entry["equity_date"]
    ni = figure(data, NET_INCOME, fy["net_income"], end)
    if ni is None:
        return False
    found = {"net_income": ni}
    if entry["fcf_missing"] in (None, "matching period"):
        ocf = figure(data, OPERATING_CASH_FLOW, fy["ocf"], end)
        capex = figure(data, CAPEX, {d: -v for d, v in fy["capex"].items()}, end)
        if capex and capex["value"] < 0:
            capex = None  # negative spending means the inputs don't belong together
        if ocf and capex and ocf["end"] == capex["end"] == ni["end"]:
            capex = {**capex, "value": -capex["value"], "parts": [-p for p in capex["parts"]]}
            found |= {"ocf": ocf, "capex": capex}
            entry["fcf_missing"] = None
        elif entry["fcf_missing"] is None:
            return False  # don't lose FCF, and don't mix periods: keep the older set
    for key, f in found.items():
        entry[key] = f["value"]
    entry["ni_ends"] = [ni["end"]]
    entry["cf_ends"] = [ni["end"]] if "ocf" in found else []
    entry["flow_source"] = "SEC fiscal year" if len(ni["parts"]) == 1 else "SEC"
    entry["sec_detail"] = {k: {"tags": f["tags"], "parts": f["parts"]} for k, f in found.items()}
    return True


def update_prior_equity(entry: dict, data: dict) -> bool:
    """Year-earlier equity, from a tag whose latest value equals Yahoo's."""
    for tag in EQUITY:
        facts = {end: filings[-1][1] for (_, end), filings in _facts(data, tag).items()}
        latest = [d for d in facts if _near(d, entry["equity_date"])
                  and abs(facts[d] - entry["equity"]) <= MATCH * abs(entry["equity"])]
        if len(latest) != 1:
            continue
        ok = [d for d in facts if prior_equity_ok(latest[0], d)]
        if ok:
            best = min(ok, key=lambda d: abs(days_between(latest[0], d) - PRIOR_EQUITY_DAYS))
            entry["equity_prior"], entry["equity_prior_date"] = float(facts[best]), best
            entry["prior_source"] = "SEC"
            return True
    return False
