"""Opt-in: an annual period keeps the annual report's value over a later 10-Q.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2220

Spirit AeroSystems Holdings (CIK 1364885), FY2024 NetIncomeLoss. The FY2024 10-K
(accession 0001628280-25-009088, filed 2025-02-28) reports -2,139,800,000. A later
10-Q (accession 0001364885-25-000011, filed 2025-10-31) reports the same annual
period as +2,139,800,000. ``latest_filed_per_period()`` used to keep the 10-Q
because it was filed last, so the sign flipped. An annual period now prefers the
annual report. Quarterly periods are still resolved by filing date.
"""
from datetime import date

import pytest

from edgar.entity.models import FinancialFact
from edgar.entity.query import FactQuery

pytestmark = pytest.mark.fast


def _fact(value, form_type, filing_date, accession, period_start, period_end):
    return FinancialFact(
        concept='us-gaap:NetIncomeLoss', taxonomy='us-gaap', label='Net income (loss)',
        value=value, numeric_value=float(value), unit='USD',
        period_start=period_start, period_end=period_end,
        period_type='duration', filing_date=filing_date, form_type=form_type,
        accession=accession, dimensions=None,
    )


FY2024 = (date(2024, 1, 1), date(2024, 12, 31))
Q3_2024 = (date(2024, 7, 1), date(2024, 9, 30))


@pytest.fixture
def spirit_facts():
    return [
        _fact(-2139800000, '10-K', date(2025, 2, 28), '0001628280-25-009088', *FY2024),
        _fact(2139800000, '10-Q', date(2025, 10, 31), '0001364885-25-000011', *FY2024),
    ]


def _query(facts):
    return FactQuery(facts, indices={})


def test_annual_period_keeps_the_10k_value_over_later_10q(spirit_facts):
    rows = _query(spirit_facts).latest_filed_per_period().execute()
    assert len(rows) == 1
    assert rows[0].value == -2139800000
    assert rows[0].form_type == '10-K'
    assert rows[0].accession == '0001628280-25-009088'


def test_annual_period_keeps_the_10k_value_regardless_of_order(spirit_facts):
    rows = _query(list(reversed(spirit_facts))).latest_filed_per_period().execute()
    assert [(f.value, f.form_type) for f in rows] == [(-2139800000, '10-K')]


def test_annual_amendment_still_supersedes_the_original_10k():
    facts = [
        _fact(-100, '10-K', date(2025, 2, 28), '0000000001-25-000001', *FY2024),
        _fact(-120, '10-K/A', date(2025, 6, 30), '0000000001-25-000002', *FY2024),
    ]
    rows = _query(facts).latest_filed_per_period().execute()
    assert [(f.value, f.form_type) for f in rows] == [(-120, '10-K/A')]


def test_quarterly_period_still_keeps_the_latest_filed_fact():
    facts = [
        _fact(5, '10-Q', date(2024, 11, 5), '0000000002-24-000001', *Q3_2024),
        _fact(7, '10-Q', date(2025, 2, 10), '0000000002-25-000001', *Q3_2024),
    ]
    rows = _query(facts).latest_filed_per_period().execute()
    assert [f.value for f in rows] == [7]
