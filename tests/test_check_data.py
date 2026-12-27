"""The three data-quality checks, on made-up records."""

import copy

from check_data import older_data, quality_problems

Q = ["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31"]
GOOD = {"ticker": "T", "sub_industry": "Software", "metrics": {"fcf_yield": 0.05},
        "inputs": {"net_income": 1, "operating_cash_flow": 1, "capex": -1, "fcf": 0, "ni_ends": Q, "cf_ends": Q,
                   "equity_date": Q[0], "equity_prior": 1, "equity_prior_date": "2025-09-30"}}


def counts(sub_industry="Software", **inputs):
    s = copy.deepcopy(GOOD)
    s["sub_industry"] = sub_industry
    s["inputs"].update(inputs)
    return [len(v) for v in quality_problems([s]).values()]


def test_good_record_passes():
    assert counts() == [0, 0, 0]


def test_each_problem_is_counted():
    assert counts(ni_ends=["2025-12-31"]) == [1, 0, 0]
    gap = ["2026-09-30", "2026-03-31", "2025-12-31", "2025-09-30"]
    assert counts(ni_ends=gap, cf_ends=gap) == [1, 0, 0]
    assert counts(equity_prior_date="2025-06-30") == [0, 1, 0]
    assert counts(sub_industry="Regional Banks") == [0, 0, 1]


def test_older_data_is_counted():
    old = copy.deepcopy(GOOD)
    old["ticker"], old["inputs"]["ni_ends"] = "OLD", ["2026-06-30"]
    rounded = copy.deepcopy(GOOD)  # Yahoo rounds Sep 27 to Sep 30: same period end
    rounded["inputs"]["ni_ends"] = ["2026-09-27"]
    assert older_data([GOOD, old, rounded]) == ["OLD"]
