"""Summarise docs/data/metrics.json and spot-check a few tickers.

Usage:
  python scripts/check_data.py                 # summary + default tickers
  python scripts/check_data.py AAPL NVDA MCD   # summary + chosen tickers
Exits with an error if any data-quality check is not 0.
"""

import json
import sys
from pathlib import Path

from rules import FCF_EXCLUDED, is_full_period, is_older, prior_equity_ok

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "docs" / "data" / "metrics.json"


def fmt(v):
    return "n/a" if v is None else f"{v:.4f}"


def quality_problems(stocks: list[dict]) -> dict[str, list[str]]:
    """Stocks that break the data rules. Every list should be empty."""
    out = {"Mismatched periods": [], "Prior equity outside the 45-day window": [], "FCF shown for excluded firms": []}
    for s in stocks:
        i = s["inputs"]
        # Net income needs a full period; cash flow, where used, needs the same one.
        bad_income = i["net_income"] is not None and not is_full_period(i["ni_ends"])
        has_cf = i["operating_cash_flow"] is not None or i["capex"] is not None or i["fcf"] is not None
        if bad_income or (has_cf and i["cf_ends"] != i["ni_ends"]):
            out["Mismatched periods"].append(s["ticker"])
        if i["equity_prior"] is not None and not prior_equity_ok(i["equity_date"], i["equity_prior_date"]):
            out["Prior equity outside the 45-day window"].append(s["ticker"])
        if s["sub_industry"] in FCF_EXCLUDED and (s["metrics"]["fcf_yield"] is not None or i["fcf"] is not None):
            out["FCF shown for excluded firms"].append(s["ticker"])
    return out


def older_data(stocks: list[dict]) -> list[str]:
    """Stocks whose income period ends before their latest balance sheet."""
    return [s["ticker"] for s in stocks if s["inputs"]["ni_ends"] and s["inputs"]["equity_date"]
            and is_older(s["inputs"]["ni_ends"][0], s["inputs"]["equity_date"])]


def main(tickers: list[str]) -> int:
    d = json.loads(DATA.read_text(encoding="utf-8"))
    stocks = d["stocks"]
    print(f"Prices as of {d['as_of']} | {d['count']} stocks | generated {d['generated_at']}")

    print("\nMissing values per metric:")
    for k in stocks[0]["metrics"]:
        missing = [s["ticker"] for s in stocks if s["metrics"][k] is None]
        sample = ", ".join(missing[:8]) + (" ..." if len(missing) > 8 else "")
        print(f"  {k:<16} {len(missing):>3}  {sample}")

    no_fund = [s["ticker"] for s in stocks if s["inputs"]["net_income"] is None or not s["shares"]]
    neg_eq = [s["ticker"] for s in stocks if (s["inputs"]["equity"] or 0) <= 0 and s["inputs"]["equity"] is not None]
    print(f"\nNo fundamentals: {len(no_fund)} {no_fund[:15]}")
    print(f"Negative equity: {len(neg_eq)} {neg_eq[:15]}")

    problems = quality_problems(stocks)
    print("\nData-quality checks (all should be 0):")
    for name, bad in problems.items():
        print(f"  {name:<40} {len(bad):>3}  {', '.join(bad[:8])}")

    older = older_data(stocks)
    sec = [s["ticker"] for s in stocks if s["inputs"]["flow_source"].startswith("SEC")]
    sec_equity = [s["ticker"] for s in stocks if s["inputs"]["prior_source"] == "SEC"]
    print(f"\nStill using older income data: {len(older)}  {', '.join(older)}")
    print(f"Income figures from SEC filings: {len(sec)}  {', '.join(sec)}")
    print(f"Year-earlier equity from SEC filings: {len(sec_equity)}  {', '.join(sec_equity)}")

    by = {s["ticker"]: s for s in stocks}
    print("\nSpot checks:")
    for t in tickers:
        s = by.get(t.upper())
        if not s:
            print(f"  {t}: not found")
            continue
        mcap = f"${s['market_cap'] / 1e9:,.1f}B" if s["market_cap"] else "n/a"
        m = "  ".join(f"{k}={fmt(v)}" for k, v in s["metrics"].items())
        print(f"  {s['ticker']:<6} close ${s['price']:,.2f}  mcap {mcap}\n         {m}")
    return 1 if any(problems.values()) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["AAPL", "JPM", "GOOGL", "BRK.B", "NVDA", "MCD"]))
