"""SEC figures, tested with small made-up filings. Nothing here uses the network."""

import copy

import pytest

import edgar
import fetch_data as fd

CAL = {"year": ("2025-01-01", "2025-12-31"), "before": ("2024-01-01", "2024-12-31"),
       "ytd": ("2026-01-01", "2026-09-30"), "prior": ("2025-01-01", "2025-09-30")}
# A 52-week year ending on the Saturday nearest the end of January.
FEB = {"year": ("2025-02-02", "2026-01-31"), "before": ("2024-02-04", "2025-02-01"),
       "ytd": ("2026-02-01", "2026-10-31"), "prior": ("2025-02-02", "2025-11-01")}
NI, OCF, CAPEX = "NetIncomeLoss", "NetCashProvidedByUsedInOperatingActivities", edgar.PPE


def fact(period, val, form="10-Q", filed="2026-11-01"):
    return {"start": period[0], "end": period[1], "val": val, "form": form, "filed": filed}


def tag(year, before, ytd, prior, cal=CAL):
    return [fact(cal["year"], year, "10-K", "2026-02-20"), fact(cal["before"], before, "10-K", "2025-02-20"),
            fact(cal["ytd"], ytd), fact(cal["prior"], prior)]


def filing(**tags):
    return {"facts": {"us-gaap": {t: {"units": {"USD": v}} for t, v in tags.items()}}}


def company(cal=CAL):
    return filing(**{NI: tag(1000, 900, 800, 700, cal), OCF: tag(2000, 1800, 1500, 1400, cal), CAPEX: tag(500, 400, 450, 350, cal)})


def entry(end="2026-09-30", fy=("2025-12-31", "2024-12-31"), **changes):
    """A stock whose June 2026 quarter is missing at Yahoo."""
    return {"net_income": 1.0, "ocf": 2.0, "capex": -3.0, "equity": 5000.0, "equity_date": end,
            "equity_prior": 4000.0, "equity_prior_date": "2025-09-30", "fcf_missing": None, "sec_checked": False,
            "ni_ends": ["2026-03-31", "2025-12-31", "2025-09-30", "2025-06-30"],
            "cf_ends": ["2026-03-31", "2025-12-31", "2025-09-30", "2025-06-30"], "flow_source": "Yahoo", "prior_source": "Yahoo",
            "fy": {"net_income": dict(zip(fy, (1000.0, 900.0))), "ocf": dict(zip(fy, (2000.0, 1800.0))),
                   "capex": dict(zip(fy, (-500.0, -400.0)))}, **changes}


# ------------------------------------------------------------ the formula
def test_missing_june_quarter_uses_year_plus_ytd_minus_prior_ytd():
    e = entry()
    assert edgar.update_flows(e, company())
    assert (e["net_income"], e["ocf"], e["capex"]) == (1100, 2100, -600)
    assert e["ni_ends"] == e["cf_ends"] == ["2026-09-30"]
    assert fd.period_label(e["ni_ends"], e["flow_source"]) == "12 months to 2026-09-30 (SEC filings)"


def test_non_calendar_fiscal_year():
    e = entry(end="2026-10-31", fy=("2026-01-31", "2025-01-31"))
    assert edgar.update_flows(e, company(FEB))
    assert (e["net_income"], e["ocf"], e["capex"]) == (1100, 2100, -600)
    assert e["ni_ends"] == ["2026-10-31"]


def test_annual_report_is_used_directly():
    e = entry(end="2025-12-31")
    assert edgar.update_flows(e, company())
    assert (e["net_income"], e["ocf"], e["capex"]) == (1000, 2000, -500)
    assert e["flow_source"] == "SEC fiscal year"


def test_rolling_twelve_months_in_a_quarterly_report_is_not_a_fiscal_year():
    d = company()
    d["facts"]["us-gaap"][NI]["units"]["USD"].append(fact(("2025-10-01", "2026-09-30"), 1100))
    e = entry()
    assert edgar.update_flows(e, d) and e["net_income"] == 1100
    assert e["sec_detail"]["net_income"]["parts"] == [1000, 800, 700]


# ------------------------------------------------------------ never guess
def unchanged(data, **changes):
    e = entry(**changes)
    before = copy.deepcopy(e)
    return not edgar.update_flows(e, data) and e == before


def test_tag_must_match_yahoo_for_two_years():
    d = company()
    d["facts"]["us-gaap"]["NetIncomeLossAvailableToCommonStockholdersBasic"] = {"units": {"USD": tag(990, 890, 1, 1)}}
    e = entry()
    assert edgar.update_flows(e, d) and e["sec_detail"]["net_income"]["tags"] == [NI]
    d["facts"]["us-gaap"][NI]["units"]["USD"][1]["val"] = 850  # only one year agrees
    assert unchanged(d)


@pytest.mark.parametrize("name", [NI, OCF, CAPEX])
@pytest.mark.parametrize("missing", [2, 3])
def test_any_missing_figure_keeps_the_older_set(name, missing):
    d = company()
    del d["facts"]["us-gaap"][name]["units"]["USD"][missing]
    assert unchanged(d)


def test_latest_filing_wins_unless_restated_after_the_annual_report():
    d = company()
    facts = d["facts"]["us-gaap"][NI]["units"]["USD"]
    facts.append(fact(CAL["prior"], 705, filed="2025-11-01"))  # small correction since
    e = entry()
    assert edgar.update_flows(e, d) and e["net_income"] == 1100
    facts[-1]["val"] = 300  # a different business last year, e.g. before a spin-off
    assert unchanged(d)


def test_negative_capital_spending_is_rejected():
    d = company()
    d["facts"]["us-gaap"][CAPEX]["units"]["USD"][3]["val"] = 2000
    assert unchanged(d)


def test_two_tags_can_make_up_capex():
    d = company()
    d["facts"]["us-gaap"][CAPEX] = {"units": {"USD": tag(300, 250, 300, 200)}}
    d["facts"]["us-gaap"]["PaymentsForSoftware"] = {"units": {"USD": tag(200, 150, 150, 150)}}
    e = entry()
    assert edgar.update_flows(e, d) and e["capex"] == -600


def test_excluded_firm_only_needs_net_income():
    e = entry(fcf_missing="excluded", ocf=None, capex=None, cf_ends=[])
    assert edgar.update_flows(e, filing(**{NI: tag(1000, 900, 800, 700)}))
    assert e["net_income"] == 1100 and e["ocf"] is None and e["cf_ends"] == []


# ------------------------------------------------------------ equity
def equity(**values):
    return filing(StockholdersEquity=[{"end": d.replace("_", "-")[1:], "val": v, "form": "10-Q", "filed": "2026-11-01"}
                                      for d, v in values.items()])


def test_year_earlier_equity():
    e = entry(equity_prior=None, equity_prior_date=None)
    assert edgar.update_prior_equity(e, equity(d2026_09_30=5000, d2025_12_31=4600, d2025_09_30=4400))
    assert (e["equity_prior"], e["equity_prior_date"], e["prior_source"]) == (4400, "2025-09-30", "SEC")


def test_year_earlier_equity_needs_the_same_definition_and_date():
    for d in (equity(d2026_09_30=5100, d2025_09_30=4400), equity(d2026_09_30=5000, d2025_06_30=4400)):
        e = entry(equity_prior=None)
        assert not edgar.update_prior_equity(e, d) and e["equity_prior"] is None


# ------------------------------------------------------------ in the pipeline
class Client:
    def __init__(self, data):
        self.data, self.calls = data, 0

    def company_facts(self, cik):
        self.calls += 1
        return copy.deepcopy(self.data)


def test_only_stocks_with_gaps_are_looked_up_and_results_are_cached():
    fresh = entry(ni_ends=["2026-09-30"])
    cache, client = {"OLD": entry(), "OK": fresh}, Client(company())
    for _ in range(2):
        fd.add_sec_figures(cache, {"OLD": 1, "OK": 2}, {}, client)
    assert client.calls == 1 and cache["OLD"]["net_income"] == 1100 and cache["OK"]["net_income"] == 1.0


def test_sec_outage_keeps_the_complete_earlier_entry():
    done = entry()
    edgar.update_flows(done, company())
    cache = {"OLD": entry(), "NEW": entry()}
    fd.add_sec_figures(cache, {"OLD": 1, "NEW": 2}, {"OLD": done}, Client(None))
    assert cache["OLD"] is done
    assert cache["NEW"]["net_income"] == 1.0 and not cache["NEW"]["sec_checked"]  # tried again next run


def test_nothing_is_requested_without_contact_details(monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    client = edgar.SecClient()
    monkeypatch.setattr(client._session, "get", lambda *a, **k: pytest.fail("made a request"))
    assert client.company_facts(1) is None
