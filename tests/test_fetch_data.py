"""Tests with small made-up statements. Nothing here uses the network."""

import json
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

import fetch_data as fd
import rebuild_cache

Q = ["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30", "2025-06-30"]
FY = ["2025-12-31", "2024-12-31"]


def table(dates, **rows):
    names = {"ni": "Net Income", "ocf": "Operating Cash Flow", "capex": "Capital Expenditure", "eq": "Stockholders Equity"}
    return pd.DataFrame([v for v in rows.values()], index=[names[k] for k in rows],
                        columns=pd.to_datetime(dates), dtype=float)


ANNUAL_NI = table(FY, ni=[1000, 900])
ANNUAL_CF = table(FY, ocf=[2000, 1800], capex=[-500, -400])


# ------------------------------------------------------------ matching periods
def test_uses_the_newest_four_quarters_when_all_are_available():
    f = fd.select_flows(table(Q, ni=[1, 2, 3, 4, 5, 6]), ANNUAL_NI,
                        table(Q, ocf=[10, 20, 30, 40, 50, 60], capex=[-1, -1, -1, -1, -9, -9]), ANNUAL_CF)
    assert (f["net_income"], f["ocf"], f["capex"]) == (10, 100, -4)
    assert f["ni_ends"] == f["cf_ends"] == Q[:4]


def test_blank_newest_quarter_uses_the_four_before_it_for_all_three():
    f = fd.select_flows(table(Q, ni=[None, 2, 3, 4, 5, 6]), ANNUAL_NI,
                        table(Q, ocf=[10, 20, 30, 40, 50, 60], capex=[-1] * 6), ANNUAL_CF)
    assert (f["net_income"], f["ocf"], f["capex"]) == (14, 140, -4)
    assert f["ni_ends"] == f["cf_ends"] == Q[1:5]


def test_missing_middle_quarter_is_never_skipped_over():
    # June is blank in one table and absent from the other, as Yahoo does for AMZN.
    cf_dates = [Q[0]] + Q[2:]
    f = fd.select_flows(table(Q, ni=[1, None, 3, 4, 5, 6]), ANNUAL_NI,
                        table(cf_dates, ocf=[10, 30, 40, 50, 60], capex=[-1] * 5), ANNUAL_CF)
    assert f["ni_ends"] == f["cf_ends"] == Q[2:]
    assert (f["net_income"], f["ocf"]) == (18, 180)


def test_falls_back_to_the_same_fiscal_year_for_all_three():
    f = fd.select_flows(table(Q, ni=[1, 2, 3, 4, 5, 6]), ANNUAL_NI,
                        table(Q[:2], ocf=[10, 20], capex=[-1, -1]), ANNUAL_CF)
    assert (f["net_income"], f["ocf"], f["capex"]) == (1000, 2000, -500)
    assert f["ni_ends"] == f["cf_ends"] == ["2025-12-31"]


def test_fiscal_year_must_be_shared():
    f = fd.select_flows(None, ANNUAL_NI, None, table(FY, ocf=[None, 1800], capex=[-500, -400]))
    assert (f["net_income"], f["ocf"], f["capex"]) == (900, 1800, -400)


def test_no_shared_period_means_no_fcf():
    f = fd.select_flows(table(Q, ni=[1, 2, 3, 4, 5, 6]), None, table(Q[:2], ocf=[10, 20], capex=[-1, -1]), None)
    assert f["net_income"] == 10
    assert f["ocf"] is None and f["capex"] is None and f["fcf_missing"] == "matching period"


def test_missing_capex_is_not_treated_as_zero():
    f = fd.select_flows(table(Q, ni=[1, 2, 3, 4, 5, 6]), ANNUAL_NI, table(Q, ocf=[10] * 6), table(FY, ocf=[2000, 1800]))
    assert f["capex"] is None and f["ocf"] is None and f["fcf_missing"] == "capital expenditure"
    assert f["net_income"] == 10


# ------------------------------------------------------------ prior-year equity
def test_prior_equity_is_chosen_by_date_not_position():
    dates = [Q[0]] + Q[2:]  # with June missing, position 4 would be 15 months old
    e = fd.select_equity(table(dates, eq=[100, 90, 80, 70, 60]), None)
    assert (e["equity"], e["equity_prior"], e["equity_prior_date"]) == (100, 70, "2025-09-30")


def test_prior_equity_checks_annual_statements_next():
    e = fd.select_equity(table(["2026-01-31", "2025-10-31"], eq=[100, 90]), table(["2025-12-31", "2025-01-31"], eq=[95, 75]))
    assert (e["equity_prior"], e["equity_prior_date"]) == (75, "2025-01-31")


@pytest.mark.parametrize("prior, found", [("2025-11-14", True), ("2025-11-13", True), ("2025-08-16", True),
                                          ("2025-11-15", False), ("2025-08-15", False)])
def test_prior_equity_window_is_45_days(prior, found):
    e = fd.select_equity(table(["2026-09-30", prior], eq=[100, 80]), None)
    assert (e["equity_prior"] is not None) is found


# ------------------------------------------------------------ records
def prices(n=300, start=100.0, step=1.0):
    return pd.Series([start + step * i for i in range(n)], index=pd.bdate_range("2025-10-01", periods=n))


def record(closes=None, adj=None, sub="Software", **changes):
    f = {"net_income": 50.0, "ni_ends": Q[:4], "ocf": 80.0, "capex": -20.0, "cf_ends": Q[:4], "fcf_missing": None,
         "equity": 200.0, "equity_date": Q[0], "equity_prior": 100.0, "equity_prior_date": Q[4],
         "flow_source": "Yahoo", "prior_source": "Yahoo", "sec_checked": False, "sec_detail": None,
         "debt": 60.0, "shares": 10.0, "shares_src": "test", **changes}
    row = SimpleNamespace(symbol="TEST", name="Test Co", sector="Any", sub_industry=sub)
    closes = prices() if closes is None else closes
    return fd.build_record(row, closes, closes if adj is None else adj, f)


def test_metrics_use_average_equity():
    r = record()
    assert r["metrics"]["roe"] == pytest.approx(50 / 150)
    assert r["metrics"]["fcf_yield"] == pytest.approx(60 / r["market_cap"])


def test_without_prior_equity_roe_uses_latest_and_says_so():
    r = record(equity_prior=None, equity_prior_date=None)
    assert r["metrics"]["roe"] == pytest.approx(0.25)
    assert any("latest equity only" in n for n in r["notes"])


@pytest.mark.parametrize("prior", [-50.0, 500.0, None])
def test_negative_equity_has_no_equity_ratios(prior):
    r = record(equity=-10.0, equity_prior=prior)
    assert [r["metrics"][k] for k in ("book_to_market", "roe", "debt_to_equity")] == [None] * 3
    assert any("negative" in n for n in r["notes"])


def test_negative_average_equity_has_no_roe():
    r = record(equity=10.0, equity_prior=-50.0)
    assert r["metrics"]["roe"] is None and r["metrics"]["book_to_market"] is not None
    assert any("Average shareholders' equity" in n for n in r["notes"])


def test_older_income_period_is_explained():
    r = record(ni_ends=Q[2:], cf_ends=Q[2:])
    assert any(n.startswith("Older data") for n in r["notes"])
    assert r["inputs"]["ni_period"] == r["inputs"]["cf_period"] == "four quarters to 2026-03-31 (older data)"
    assert not record()["notes"]


# ------------------------------------------------------------ momentum
def test_momentum_skips_the_latest_month_and_uses_adjusted_prices():
    adj = prices(start=50.0)
    r = record(adj=adj)
    assert r["metrics"]["momentum"] == pytest.approx(adj.iloc[-22] / adj.iloc[-253] - 1)
    assert r["inputs"]["momentum"]["date_end"] == str(adj.index[-22].date())


def test_momentum_needs_twelve_months_of_prices():
    assert record(closes=prices(252))["metrics"]["momentum"] is None
    assert record(closes=prices(253))["metrics"]["momentum"] is not None


# ------------------------------------------------------------ FCF exclusion
@pytest.mark.parametrize("sub, excluded", [
    ("Diversified Banks", True), ("Investment Banking & Brokerage", True), ("Property & Casualty Insurance", True),
    ("Transaction & Payment Processing Services", False), ("Financial Exchanges & Data", False), ("Insurance Brokers", False)])
def test_only_some_financials_are_excluded(sub, excluded):
    assert (sub in fd.FCF_EXCLUDED) is excluded


def test_excluded_firm_ignores_missing_cash_flow():
    f = fd.select_flows(table(Q, ni=[1, 2, 3, 4, 5, 6]), ANNUAL_NI, table(Q[:1], ocf=[10]), None, fcf_excluded=True)
    assert f["net_income"] == 10 and f["ni_ends"] == Q[:4]
    r = record(sub="Diversified Banks", **f)
    assert r["metrics"]["fcf_yield"] is None and r["inputs"]["fcf"] is None
    assert "not meaningful" in r["fcf_note"] and "hard to compare" in r["debt_note"]


def test_excluded_firm_is_left_out_of_the_ranking():
    bank = record(sub="Diversified Banks", ocf=None, capex=None, cf_ends=[], fcf_missing="excluded")
    low, high = record(ocf=30.0), record(ocf=90.0)
    fd.add_percentiles([bank, low, high])
    assert [s["percentiles"]["fcf_yield"] for s in (bank, low, high)] == [None, 0, 100]


# ------------------------------------------------------------ cache
@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(fd, "CACHE", tmp_path / "cache.json")
    monkeypatch.setattr(rebuild_cache, "CACHE", tmp_path / "cache.json")
    monkeypatch.setattr(rebuild_cache, "METRICS", tmp_path / "metrics.json")
    return tmp_path


def test_old_cache_is_ignored(files):
    (files / "cache.json").write_text('{"AAPL": {"net_income": 1}}')
    assert fd.load_cache() == {}


def test_rebuilt_cache_gives_the_same_record(files):
    first = record()
    (files / "metrics.json").write_text(json.dumps({"version": fd.DATA_VERSION, "generated_at": "2026-12-27", "stocks": [first]}))
    rebuild_cache.main()
    entry = fd.load_cache()["TEST"]
    assert not fd.is_stale("TEST", entry, date(2026, 12, 28))
    assert fd.is_stale("TEST", entry, date(2026, 12, 28), fcf_excluded=True)
    assert record(**entry) == first


def test_rebuild_refuses_old_metrics(files):
    (files / "metrics.json").write_text('{"stocks": []}')
    with pytest.raises(SystemExit):
        rebuild_cache.main()


def test_very_old_shared_year_is_not_used():
    # Capex stops at 2024, so the only shared year is far behind net income.
    f = fd.select_flows(table(Q, ni=[1, 2, 3, 4, 5, 6]), ANNUAL_NI, table(Q, ocf=[10] * 6),
                        table(FY, ocf=[2000, 1800], capex=[None, -400]))
    assert f["net_income"] == 10 and f["ocf"] is None and f["fcf_missing"] == "matching period"


def test_very_old_net_income_is_not_used():
    gap = [Q[0], Q[1], Q[2], "2025-06-30", "2025-03-31"]
    f = fd.select_flows(table(gap, ni=[1, 2, 3, 4, 5]), table(["2024-12-31"], ni=[-900]), None, None)
    assert f["net_income"] is None and f["ni_ends"] == []
    r = record(**f)
    assert r["metrics"]["earnings_yield"] is None and r["metrics"]["roe"] is None
    assert any("without gaps" in n for n in r["notes"])


def test_unreliable_capex_means_no_fcf():
    f = fd.select_flows(table(Q, ni=[1, 2, 3, 4, 5, 6]), ANNUAL_NI, table(Q, ocf=[10] * 6, capex=[-1] * 6), ANNUAL_CF,
                        capex_unreliable=True)
    r = record(**f)
    assert f["net_income"] == 10 and r["metrics"]["fcf_yield"] is None and "capitalized interest" in r["fcf_note"]
