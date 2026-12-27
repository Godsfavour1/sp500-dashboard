"""Collect S&P 500 data and compute factor metrics.

Writes docs/data/metrics.json, which the dashboard reads.

Metrics
  Earnings yield   = net income / market cap
  FCF yield        = (operating cash flow - capex) / market cap
  Book-to-market   = shareholders' equity / market cap
  ROE              = net income / average shareholders' equity
  Debt-to-equity   = total debt / shareholders' equity
  Momentum (12-1)  = price 1 month ago / price 12 months ago - 1

Net income, operating cash flow and capex cover the same period: the newest
four consecutive quarters all three have, otherwise the same fiscal year. If
that ends before the latest balance sheet, edgar.py looks for newer figures
in SEC filings.

Market cap uses the latest official close (the previous session's close
when the dashboard is viewed the next day).
"""

from __future__ import annotations

import io
import json
import math
import sys
import time
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yfinance as yf

import edgar
from rules import (CAPEX_UNRELIABLE, DATA_VERSION, FCF_EXCLUDED, MAX_YEAR_LAG_DAYS, PRIOR_EQUITY_DAYS, days_between, is_full_period,
                   is_older, prior_equity_ok)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "data" / "metrics.json"
CACHE = ROOT / "data" / "fundamentals.json"
WIKI_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
NY = ZoneInfo("America/New_York")
MIN_OK = 450          # refuse to overwrite good data with a bad run
WORKERS = 4
SKIP_DAYS = 21        # ~1 trading month
LOOKBACK_DAYS = 252   # ~12 trading months

METRIC_KEYS = ["earnings_yield", "fcf_yield", "book_to_market", "roe", "debt_to_equity", "momentum"]


# ---------------------------------------------------------------- universe
def get_constituents() -> pd.DataFrame:
    html = requests.get(WIKI_URL, headers={"User-Agent": "Mozilla/5.0 (sp500-dashboard)"}, timeout=30).text
    table = pd.read_html(io.StringIO(html), attrs={"id": "constituents"})[0]
    df = pd.DataFrame({
        "symbol": table["Symbol"].astype(str).str.strip(),
        "name": table["Security"].astype(str).str.strip(),
        "sector": table["GICS Sector"].astype(str).str.strip(),
        "sub_industry": table["GICS Sub-Industry"].astype(str).str.strip(),
        "cik": table["CIK"].astype(int),
    })
    df["yahoo"] = df["symbol"].str.replace(".", "-", regex=False)
    return df


# ---------------------------------------------------------------- prices
def get_prices(tickers: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (close, adj_close) daily frames, one column per ticker.

    close     = actual traded close (split-adjusted only). Used for the price
                shown, market cap and the monthly-average chart.
    adj_close = also adjusted for dividends. Used for momentum (total return).
    """
    data = yf.download(tickers, period="14mo", interval="1d", auto_adjust=False,
                       progress=False, threads=True, group_by="column")
    multi = isinstance(data.columns, pd.MultiIndex)
    close = (data["Close"] if multi else data[["Close"]]).sort_index().dropna(axis=1, how="all")
    adj = (data["Adj Close"] if multi else data[["Adj Close"]]).sort_index().reindex(columns=close.columns)
    if close.shape[1] < len(tickers) * 0.5:
        raise SystemExit(f"Price download failed for most tickers ({close.shape[1]}/{len(tickers)} ok). "
                         "Yahoo is probably rate-limiting this machine; try again later.")
    # Retry tickers whose batch download failed (rate limits / cache locks).
    missing = [t for t in tickers if t not in close.columns or close[t].dropna().empty]
    for t in missing:
        for attempt in range(3):
            try:
                h = yf.Ticker(t).history(period="14mo", interval="1d", auto_adjust=False)
                if len(h):
                    h.index = h.index.tz_localize(None).normalize()
                    close[t] = h["Close"].reindex(close.index)
                    adj[t] = h["Adj Close"].reindex(close.index)
                    break
            except Exception:
                pass
            time.sleep(2 + attempt * 3)
    # Drop a partial bar if run while today's session is still open.
    now_ny = datetime.now(NY)
    last = close.index[-1].date()
    if last == now_ny.date() and (now_ny.hour, now_ny.minute) < (16, 30):
        close, adj = close.iloc[:-1], adj.iloc[:-1]
    return close, adj


def monthly_averages(s: pd.Series, months: int = 12) -> list[dict]:
    """Average daily close per calendar month for the last `months` months.

    The latest month is flagged partial when trading days remain in it.
    """
    s = s.dropna()
    if s.empty:
        return []
    g = s.groupby(s.index.to_period("M"))
    avg, days = g.mean(), g.size()
    lo, hi = g.min(), g.max()
    out = [{"month": str(p), "avg": round(float(avg[p]), 2), "days": int(days[p]),
            "low": round(float(lo[p]), 2), "high": round(float(hi[p]), 2)} for p in avg.index[-months:]]
    last_date = s.index[-1]
    next_bday = last_date + pd.offsets.BDay(1)
    if next_bday.to_period("M") == last_date.to_period("M"):
        out[-1]["partial"] = True
        out[-1]["through"] = str(last_date.date())
    return out


# ---------------------------------------------------------------- fundamentals
NI_ROWS = ["Net Income Common Stockholders", "Net Income", "Net Income Including Noncontrolling Interests"]
OCF_ROWS = ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"]
CAPEX_ROWS = ["Capital Expenditure"]
EQUITY_ROWS = ["Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest"]


def _row(df: pd.DataFrame | None, names: list[str]) -> pd.Series | None:
    """First of the named rows that has any figures, newest first, blanks dropped."""
    if df is None or df.empty:
        return None
    for n in names:
        if n in df.index:
            s = df.loc[n]
            if isinstance(s, pd.DataFrame):
                s = s.iloc[0]
            s = pd.to_numeric(s, errors="coerce").dropna()
            if len(s):
                return s[sorted(s.index, reverse=True)]  # columns are period-end dates
    return None


def _latest(s: pd.Series | None):
    if s is None:
        return None, None
    return float(s.iloc[0]), str(s.index[0].date())


def _shared_dates(rows: list) -> list:
    """Dates for which every row has a figure, newest first."""
    if any(r is None for r in rows):
        return []
    return sorted(set.intersection(*(set(r.index) for r in rows)), reverse=True)


def select_period(quarterly: list, annual: list) -> tuple[str | None, list]:
    """Pick one reporting period that every row covers.

    Returns ("quarters", four consecutive quarter-ends) if there are any,
    otherwise ("year", [latest shared fiscal year-end]), otherwise (None, []).
    Yahoo sometimes leaves a quarter blank or omits it, so the dates are
    checked rather than assuming four columns make a year.
    """
    dates = _shared_dates(quarterly)
    for i in range(len(dates) - 3):
        window = dates[i:i + 4]
        if is_full_period([str(d.date()) for d in window]):
            return "quarters", window
    years = _shared_dates(annual)
    return ("year", years[:1]) if years else (None, [])


def _total(quarterly, annual, kind, dates):
    if kind is None:
        return None
    return float((quarterly if kind == "quarters" else annual)[dates].sum())


def period_label(ends: list[str], source: str = "Yahoo") -> str | None:
    if not ends:
        return None
    if source == "SEC":
        return f"12 months to {ends[0]} (SEC filings)"
    label = ("four quarters to %s" if len(ends) == 4 else "fiscal year ending %s") % ends[0]
    return label + (" (SEC filings)" if source == "SEC fiscal year" else "")


def _last_years(df: pd.DataFrame | None, names: list[str]) -> dict:
    """Yahoo's two newest fiscal years, used to check SEC tags against."""
    row = _row(df, names)
    return {} if row is None else {str(d.date()): float(v) for d, v in row.iloc[:2].items()}


def select_equity(qb: pd.DataFrame | None, ab: pd.DataFrame | None) -> dict:
    """Latest equity, plus the balance sheet closest to 365 days earlier.

    Quarterly statements are checked first, then annual. If neither has one
    inside the allowed window, the prior figure stays empty.
    """
    out = {"equity": None, "equity_date": None, "equity_prior": None, "equity_prior_date": None}
    latest = _row(qb, EQUITY_ROWS)
    if latest is None:
        latest = _row(ab, EQUITY_ROWS)
    if latest is None:
        return out
    out["equity"], out["equity_date"] = _latest(latest)
    for df in (qb, ab):
        row = _row(df, [latest.name])  # same line item, so the two are comparable
        if row is None:
            continue
        ok = [d for d in row.index if prior_equity_ok(out["equity_date"], str(d.date()))]
        if ok:
            best = min(ok, key=lambda d: abs((latest.index[0] - d).days - PRIOR_EQUITY_DAYS))
            out["equity_prior"], out["equity_prior_date"] = float(row[best]), str(best.date())
            break
    return out


def select_flows(qi, ai, qc, ac, fcf_excluded: bool = False, capex_unreliable: bool = False) -> dict:
    """Net income, operating cash flow and capex, all for the same period.

    If free cash flow can't be calculated, `fcf_missing` says why and net
    income uses its own best period. Nothing missing is filled in.
    """
    ni = _row(qi, NI_ROWS), _row(ai, NI_ROWS)
    ocf = _row(qc, OCF_ROWS), _row(ac, OCF_ROWS)
    capex = _row(qc, CAPEX_ROWS), _row(ac, CAPEX_ROWS)

    newest = max((r.index[0] for r in ni if r is not None), default=None)

    def pick(quarterly, annual):
        kind, dates = select_period(quarterly, annual)
        if kind == "year" and (newest - dates[0]).days > MAX_YEAR_LAG_DAYS:
            return None, []  # too old to compare with today's market cap
        return kind, dates

    missing, kind, dates = None, None, []
    if fcf_excluded:
        missing = "excluded"
    elif capex_unreliable:
        missing = "reliable capital expenditure"
    elif ocf[0] is None and ocf[1] is None:
        missing = "operating cash flow"
    elif capex[0] is None and capex[1] is None:
        missing = "capital expenditure"
    else:
        kind, dates = pick([ni[0], ocf[0], capex[0]], [ni[1], ocf[1], capex[1]])
        if kind is None:
            missing = "matching period"
    if missing:
        kind, dates = pick([ni[0]], [ni[1]])

    ends = [str(d.date()) for d in dates]
    has_cf = missing is None
    return {
        "net_income": _total(*ni, kind, dates), "ni_ends": ends,
        "ocf": _total(*ocf, kind, dates) if has_cf else None,
        "capex": _total(*capex, kind, dates) if has_cf else None,
        "cf_ends": ends if has_cf else [],
        "fcf_missing": missing,
    }


def get_fundamentals(ticker: str, fcf_excluded: bool = False) -> dict:
    last_err = None
    for attempt in range(3):
        try:
            t = yf.Ticker(ticker)
            qi, ai = t.quarterly_income_stmt, t.income_stmt
            qc, ac = t.quarterly_cashflow, t.cashflow
            qb, ab = t.quarterly_balance_sheet, t.balance_sheet
            # Yahoo throttling shows up as silently empty statements: retry.
            if (qi is None or qi.empty) and (ai is None or ai.empty) or (qb is None or qb.empty) and (ab is None or ab.empty):
                raise RuntimeError("empty financial statements (likely rate-limited)")
            # One empty table may be throttling or a real gap: retry, then accept it.
            if attempt < 2 and any(df is None or df.empty for df in (qi, ai, qb, ab) + (() if fcf_excluded else (qc, ac))):
                time.sleep(5 + attempt * 10)
                continue

            flows = select_flows(qi, ai, qc, ac, fcf_excluded, ticker in CAPEX_UNRELIABLE)
            eq = select_equity(qb, ab)
            equity = eq["equity"]

            debt_row = _row(qb, ["Total Debt"])
            if debt_row is None:
                debt_row = _row(ab, ["Total Debt"])
            debt, _ = _latest(debt_row)
            if debt is None:
                debt = 0.0 if equity is not None else None

            shares, shares_src = _latest(_row(qb, ["Ordinary Shares Number", "Share Issued"]))
            shares_src = "balance sheet %s" % shares_src if shares else None
            try:
                fi_shares = t.fast_info.get("shares")
            except Exception:
                fi_shares = None
            if fi_shares and (not shares or abs(fi_shares - shares) / shares > 0.25 and fi_shares > shares):
                shares, shares_src = float(fi_shares), "Yahoo shares outstanding"
            if not shares and fi_shares:
                shares, shares_src = float(fi_shares), "Yahoo shares outstanding"

            return {
                **flows, **eq, "flow_source": "Yahoo", "prior_source": "Yahoo", "sec_checked": False,
                "fy": {"net_income": _last_years(ai, NI_ROWS), "ocf": _last_years(ac, OCF_ROWS),
                       "capex": _last_years(ac, CAPEX_ROWS)},
                "debt": debt, "shares": shares, "shares_src": shares_src,
            }
        except Exception as e:  # rate limits, transient HTTP errors
            last_err = e
            time.sleep(5 + attempt * 10)
    raise RuntimeError(f"{ticker}: {last_err}")


# ---------------------------------------------------------------- SEC figures
def has_older_income(f: dict) -> bool:
    return bool(f["equity_date"]) and (not f["ni_ends"] or is_older(f["ni_ends"][0], f["equity_date"]))


def needs_sec(f: dict) -> bool:
    return f["equity"] is not None and (has_older_income(f) or f["equity_prior"] is None)


def add_sec_figures(cache: dict, ciks: dict, before: dict, client=None) -> None:
    """Fill gaps in Yahoo's figures from SEC filings. Results are kept in the cache.

    `before` is the cache as it was before this run's refetch. If SEC can't be
    reached, a complete earlier entry for the same balance sheet is kept.
    """
    todo = [t for t in ciks if t in cache and needs_sec(cache[t]) and not cache[t]["sec_checked"]]
    if not todo:
        return
    client = client or edgar.SecClient()
    flows = prior = 0
    for t in todo:
        f, old = cache[t], before.get(t)
        data = client.company_facts(ciks[t])
        if data is None:
            if old and old["equity_date"] == f["equity_date"] and not needs_sec(old):
                cache[t] = old
            continue
        try:
            if has_older_income(f):
                flows += edgar.update_flows(f, data)
            if f["equity_prior"] is None:
                prior += edgar.update_prior_equity(f, data)
        except (KeyError, TypeError, ValueError) as e:
            print(f"  unexpected SEC data for {t}: {e!r}", file=sys.stderr)
        f["sec_checked"] = True
    print(f"SEC: checked {len(todo)} stocks; {flows} got newer income figures, {prior} got year-earlier equity")


# ---------------------------------------------------------------- metrics
FCF_MISSING_NOTES = {
    "excluded": "FCF yield is not shown for banks, brokers, asset managers, lenders and insurers. Customer deposits, loans, "
                "trading and policy money run through their operating cash flow, so free cash flow is not meaningful.",
    "operating cash flow": "FCF yield is n/a because Yahoo Finance has no operating cash flow figure for this company.",
    "capital expenditure": "FCF yield is n/a because Yahoo Finance has no capital expenditure figure for this company, "
                           "and treating it as zero would overstate free cash flow.",
    "reliable capital expenditure": "FCF yield is n/a because Yahoo Finance's capital expenditure figure for this company covers only "
                                    "capitalized interest, not its spending on properties.",
    "matching period": "FCF yield is n/a because Yahoo Finance does not have net income, operating cash flow "
                       "and capital expenditure for the same recent 12 months.",
}


DEBT_NOTE = ("Debt-to-equity is hard to compare for banks, brokers, asset managers, lenders and insurers, "
             "because borrowing and customer money are part of how they do business.")
HOLDING_NOTE = "This company owns large insurance businesses, so treat its FCF yield and debt-to-equity with care."


def ratio(a, b):
    if a is None or b is None or b == 0 or any(map(lambda x: isinstance(x, float) and math.isnan(x), (a, b))):
        return None
    return a / b


def build_record(row, closes: pd.Series, adj_closes: pd.Series, f: dict) -> dict:
    notes = []
    c = closes.dropna()
    price = float(c.iloc[-1]) if len(c) else None
    price_date = str(c.index[-1].date()) if len(c) else None

    # Momentum uses dividend-adjusted prices (total return); fall back to raw.
    s = adj_closes.dropna()
    if len(s) < len(c):
        s = c
    mom = None
    mom_inputs = None
    if len(s) > LOOKBACK_DAYS:
        p_end, p_start = float(s.iloc[-1 - SKIP_DAYS]), float(s.iloc[-1 - LOOKBACK_DAYS])
        mom = p_end / p_start - 1
        mom_inputs = {"price_start": p_start, "date_start": str(s.index[-1 - LOOKBACK_DAYS].date()),
                      "price_end": p_end, "date_end": str(s.index[-1 - SKIP_DAYS].date())}
    elif price is None:
        notes.append("No recent price data, so price-based metrics are not available.")
    else:
        notes.append("Less than 12 months of price history, so momentum is not available.")

    mcap = price * f["shares"] if price and f["shares"] else None
    fcf = f["ocf"] + f["capex"] if f["ocf"] is not None and f["capex"] is not None else None
    eq = f["equity"]
    avg_eq = (eq + f["equity_prior"]) / 2 if eq is not None and f["equity_prior"] is not None else eq

    if eq is not None and eq <= 0:
        notes.append("Shareholders' equity is negative, so book-to-market, ROE and debt-to-equity are not meaningful.")
    elif avg_eq is not None and avg_eq <= 0:
        notes.append("Average shareholders' equity is negative, so ROE is not meaningful.")
    elif eq is not None and f["equity_prior"] is None:
        notes.append("No balance sheet is available from about a year earlier (365 days, give or take 45), "
                     "so ROE uses the latest equity only, not an average.")
    if f["net_income"] is None:
        notes.append("Yahoo Finance has no recent 12 months of net income without gaps, so earnings yield and ROE are not available.")
    if fcf is None and f["fcf_missing"]:
        notes.append(FCF_MISSING_NOTES[f["fcf_missing"]])
    debt_note = None
    if row.sub_industry in FCF_EXCLUDED:
        debt_note = DEBT_NOTE
        notes.append(debt_note)
    elif row.sub_industry == "Multi-Sector Holdings":  # Berkshire Hathaway
        notes.append(HOLDING_NOTE)
    older = bool(f["ni_ends"]) and has_older_income(f)
    if older:
        notes.append(f"Older data: income (and cash flow, where shown) covers the {period_label(f['ni_ends'], f['flow_source'])}, "
                     f"but the balance sheet is from {f['equity_date']}. Matching newer figures could not be confirmed.")

    def label(ends):
        text = period_label(ends, f["flow_source"])
        return f"{text} (older data)" if text and older else text

    metrics = {
        "earnings_yield": ratio(f["net_income"], mcap),
        "fcf_yield": ratio(fcf, mcap),
        "book_to_market": ratio(eq, mcap) if eq and eq > 0 else None,
        "roe": ratio(f["net_income"], avg_eq) if eq and eq > 0 and avg_eq > 0 else None,
        "debt_to_equity": ratio(f["debt"], eq) if eq and eq > 0 else None,
        "momentum": mom,
    }
    return {
        "ticker": row.symbol, "name": row.name, "sector": row.sector, "sub_industry": row.sub_industry,
        "price": price, "price_date": price_date,
        "shares": f["shares"], "shares_src": f["shares_src"], "market_cap": mcap,
        "inputs": {
            "net_income": f["net_income"], "ni_period": label(f["ni_ends"]), "ni_ends": f["ni_ends"],
            "operating_cash_flow": f["ocf"], "capex": f["capex"], "fcf": fcf,
            "cf_period": label(f["cf_ends"]), "cf_ends": f["cf_ends"], "fcf_missing": f["fcf_missing"],
            "equity": eq, "equity_date": f["equity_date"],
            "equity_prior": f["equity_prior"], "equity_prior_date": f["equity_prior_date"],
            "older_data": older, "flow_source": f["flow_source"], "prior_source": f["prior_source"],
            "sec_checked": f["sec_checked"], "sec_detail": f.get("sec_detail"),
            "avg_equity": avg_eq, "debt": f["debt"],
            "momentum": mom_inputs,
        },
        "metrics": metrics,
        "monthly": monthly_averages(closes),
        "notes": notes,
        "fcf_note": FCF_MISSING_NOTES.get(f["fcf_missing"]), "debt_note": debt_note,
    }


def add_percentiles(stocks: list[dict]) -> None:
    for k in METRIC_KEYS:
        vals = sorted(v for v in (s["metrics"][k] for s in stocks) if v is not None)
        n = len(vals)
        for s in stocks:
            v = s["metrics"][k]
            if v is None or n < 2:
                s.setdefault("percentiles", {})[k] = None
                continue
            below = sum(1 for x in vals if x < v)
            s.setdefault("percentiles", {})[k] = round(100 * below / (n - 1))


def clean(o):
    if isinstance(o, float):
        return None if math.isnan(o) or math.isinf(o) else round(o, 6)
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [clean(v) for v in o]
    return o


# ---------------------------------------------------------------- fundamentals cache
# Statements change only when companies report, so each ticker is refetched
# every 5-9 days (staggered by ticker) instead of daily. This keeps the daily
# job well under Yahoo's rate limits.
def load_cache() -> dict:
    if CACHE.exists():
        data = json.loads(CACHE.read_text(encoding="utf-8"))
        if data.get("version") == DATA_VERSION:
            return data["stocks"]
        print("cache was calculated the old way; refetching every stock")
    return {}


def save_cache(cache: dict) -> None:
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(clean({"version": DATA_VERSION, "stocks": cache}), indent=0, sort_keys=True), encoding="utf-8")


def is_stale(ticker: str, entry: dict | None, today, fcf_excluded: bool = False) -> bool:
    if not entry or entry.get("equity") is None or entry.get("net_income") is None or not entry.get("shares"):
        return True
    if (entry["fcf_missing"] == "excluded") != fcf_excluded:  # reclassified since it was fetched
        return True
    age = (today - datetime.strptime(entry["fetched"], "%Y-%m-%d").date()).days
    return age >= 5 + zlib.crc32(ticker.encode()) % 5


# ---------------------------------------------------------------- main
def main(limit: int | None = None) -> int:
    cons = get_constituents()
    if limit:
        cons = cons.head(limit)
    tickers = cons["yahoo"].tolist()
    print(f"{len(tickers)} constituents")

    closes, adj_closes = get_prices(tickers)
    as_of = str(closes.index[-1].date())
    print(f"prices to {as_of}")

    cache = load_cache()
    before = dict(cache)
    today = datetime.now(timezone.utc).date()
    excluded = dict(zip(cons["yahoo"], cons["sub_industry"].isin(FCF_EXCLUDED).tolist()))
    todo = [t for t in tickers if is_stale(t, cache.get(t), today, excluded[t])]
    print(f"fundamentals: {len(tickers) - len(todo)} cached, {len(todo)} to fetch")

    failed = []
    with ThreadPoolExecutor(WORKERS) as ex:
        futs = {ex.submit(get_fundamentals, t, excluded[t]): t for t in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            t = futs[fut]
            try:
                cache[t] = {**fut.result(), "fetched": str(today)}
            except Exception as e:
                failed.append(t)
                print("  failed", e, file=sys.stderr)
            if i % 50 == 0:
                print(f"  fundamentals {i}/{len(todo)}")

    # Second, slower pass for anything that failed (usually rate limiting).
    if failed:
        print(f"retrying {len(failed)} tickers slowly")
        time.sleep(30)
        still = []
        for t in failed:
            try:
                cache[t] = {**get_fundamentals(t, excluded[t]), "fetched": str(today)}
            except Exception as e:
                still.append(t)
                print("  failed again", e, file=sys.stderr)
            time.sleep(1)
        failed = still
    save_cache(cache)
    add_sec_figures(cache, dict(zip(cons["yahoo"], cons["cik"].tolist())), before)
    save_cache(cache)
    fund = {t: cache[t] for t in tickers if t in cache}
    print(f"{len(failed)} could not be refreshed" + (" (older cached figures kept where available)" if failed else ""))

    # Previous output, used when a stock's price can't be downloaded today.
    previous = {}
    if OUT.exists():
        try:
            old_out = json.loads(OUT.read_text(encoding="utf-8"))
            if old_out.get("version") == DATA_VERSION:
                previous = {s["ticker"]: s for s in old_out["stocks"]}
        except Exception:
            pass

    stocks, stale, dropped = [], [], []
    for row in cons.itertuples(index=False):
        if row.yahoo in fund and row.yahoo in closes.columns:
            stocks.append(build_record(row, closes[row.yahoo], adj_closes[row.yahoo], fund[row.yahoo]))
        elif row.symbol in previous:
            old = previous[row.symbol]
            note = f"Today's price could not be downloaded, so these figures use the close on {old.get('price_date')}."
            old["notes"] = [n for n in old.get("notes", []) if not n.startswith("Today's price")] + [note]
            stocks.append(old)
            stale.append(row.symbol)
        else:
            dropped.append(row.symbol)
    add_percentiles(stocks)
    stocks.sort(key=lambda s: s["ticker"])

    print(f"{len(stocks)} stocks written")
    if stale:
        print(f"  {len(stale)} kept from the previous run (no price today): {', '.join(stale)}")
    if dropped:
        print(f"  {len(dropped)} left out (no price and no previous data): {', '.join(dropped)}")
    need = MIN_OK if not limit else max(1, int(limit * 0.8))
    if len(stocks) < need:
        print(f"Only {len(stocks)} stocks succeeded (need {need}); not writing output.", file=sys.stderr)
        return 1

    out = {
        "version": DATA_VERSION,
        "as_of": as_of,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "Prices and financial statements from Yahoo Finance via yfinance, with gaps filled from SEC EDGAR filings; constituents from Wikipedia.",
        "count": len(stocks),
        "stocks": stocks,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(clean(out), separators=(",", ":")), encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    lim = int(sys.argv[1]) if len(sys.argv) > 1 else None
    sys.exit(main(lim))
