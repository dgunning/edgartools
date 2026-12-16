"""Regression test: a non-accrual holding with no fair-value fact dropped out of the list.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2131

A holding written down to nothing often has no InvestmentOwnedAtFairValue fact:
the schedule prints "—" and tags cost and principal only. Trinity Capital's
10-Q for 2026-06-30 (0001193125-26-333907) links its non-accrual footnote to
six holdings at the period, and three of them have no fair value: two Nomad
Health, Inc. loans and 3DEO, Inc.'s equipment financing. The footnote resolved
links only to fair-value facts, so the list held three holdings at $27,279,000
of cost where the filer tags trin:NonAccrualCost = $41,000,000. With the three
it is $41,006,000. The fixture is real fact rows; see
tests/fixtures/bdc/nonaccrual_2131.
"""
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.bdc.nonaccrual import _extract_nonaccrual_from_xbrl

FIXTURE = (Path(__file__).resolve().parents[2] / "fixtures" / "bdc" / "nonaccrual_2131"
           / "trin_10q_0001193125-26-333907.json")


@pytest.fixture(scope="module")
def trin():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    footnotes = {fn["id"]: SimpleNamespace(text=fn["text"], lang=fn["lang"], related_fact_ids=fn["related_fact_ids"])
                 for fn in data["footnotes"]}
    xbrl = SimpleNamespace(footnotes=footnotes, element_catalog={})
    return _extract_nonaccrual_from_xbrl(xbrl, period=data["period"], all_facts=data["facts"])


def test_holdings_without_a_fair_value_are_listed_at_cost(trin):
    without = sorted((inv for inv in trin.investments if inv.fair_value is None), key=lambda inv: inv.cost)

    assert [(inv.company_name.split()[-2:], inv.cost) for inv in without] == [
        (["Health,", "Inc."], Decimal("500000")),
        (["3DEO,", "Inc."], Decimal("1826000")),
        (["Health,", "Inc."], Decimal("11401000")),
    ]
    assert [inv.investment_type for inv in without] == ["Secured Loan", "Equipment Financing", "Secured Loan"]


def test_the_list_meets_the_total_the_filer_tags(trin):
    assert trin.extraction_method == "footnote"
    assert len(trin.investments) == 6
    assert sum(inv.cost for inv in trin.investments) == Decimal("41006000")
    # trin:NonAccrualCost = 41,000,000: within the 1% the reconciliation allows, so no warning.
    assert trin.warnings == []


def test_the_fair_value_total_counts_only_stated_fair_values(trin):
    # Macrofab 16,116,000 + Zuum 1,185,000 + NextCar 1,428,000; the three without one add nothing.
    assert trin.nonaccrual_fair_value == Decimal("18729000")
