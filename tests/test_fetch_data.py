"""Tests with small made-up statements. Nothing here uses the network."""

from types import SimpleNamespace

import pandas as pd
import pytest

import fetch_data as fd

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
    assert any("missing a more recent quarter" in n for n in record(ni_ends=Q[2:], cf_ends=Q[2:])["notes"])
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
