"""shares_outstanding returned a years-old total as the current share count.

A company that starts reporting shares per class no longer files one total, and
Company Facts leaves the per-class numbers out. The last total stayed the newest
fact, so it was returned without any sign of its age: Visa's from 2010.

Ground truth, all from Company Facts:
- Hershey: 202,839,656 at 2025-12-31, 10-K 0001628280-26-008586. The dei total stops at 2014.
- Visa: no total after 2010. The 10-K 0001403161-26-000134 cover lists 1,724,473,215 class A alone.
- Apple: 14,532,182,000 at 2026-10-23, on the cover of its 10-K.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2335
"""
import warnings
from datetime import date

import pytest

from edgar.entity.entity_facts import EntityFacts
from edgar.entity.models import FinancialFact

DEI_SHARES = "dei:EntityCommonStockSharesOutstanding"
GAAP_SHARES = "us-gaap:CommonStockSharesOutstanding"


def _fact(concept, value, period_end, filing_date, form_type, unit="shares"):
    return FinancialFact(
        concept=concept,
        taxonomy=concept.split(":")[0],
        label=concept,
        value=value,
        numeric_value=float(value),
        unit=unit,
        period_end=period_end,
        period_type="instant",
        fiscal_year=period_end.year,
        fiscal_period="FY",
        filing_date=filing_date,
        form_type=form_type,
    )


VISA_2010 = _fact(DEI_SHARES, 469_280_842, date(2010, 1, 27), date(2010, 2, 3), "10-Q")


@pytest.mark.fast
def test_old_dei_total_gives_way_to_a_current_balance_sheet_total():
    hershey = EntityFacts(cik=47111, name="HERSHEY CO", facts=[
        _fact(DEI_SHARES, 223_805_223, date(2014, 2, 7), date(2014, 2, 21), "10-K"),
        _fact(GAAP_SHARES, 202_839_656, date(2025, 12, 31), date(2026, 2, 17), "10-K"),
        _fact("us-gaap:Assets", 13_892_827_000, date(2026, 9, 27), date(2026, 10, 29), "10-Q", "USD"),
    ])

    assert hershey.shares_outstanding == 202_839_656


@pytest.mark.fast
def test_old_total_is_not_returned_when_nothing_newer_exists():
    visa = EntityFacts(cik=1403161, name="VISA INC.", facts=[
        VISA_2010,
        _fact("dei:EntityPublicFloat", 501_700_000_000, date(2026, 3, 31), date(2026, 11, 5), "10-K", "USD"),
    ])

    with pytest.warns(UserWarning, match="469,280,842 as of 2010-01-27"):
        assert visa.shares_outstanding is None


@pytest.mark.fast
def test_current_dei_total_is_still_preferred():
    apple = EntityFacts(cik=320193, name="Apple Inc.", facts=[
        _fact(DEI_SHARES, 14_532_182_000, date(2026, 10, 23), date(2026, 11, 3), "10-K"),
        _fact(GAAP_SHARES, 14_532_259_000, date(2026, 9, 26), date(2026, 11, 3), "10-K"),
    ])

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert apple.shares_outstanding == 14_532_182_000


@pytest.mark.fast
def test_age_is_measured_from_the_last_filing_not_from_today():
    """A company that stopped filing keeps the last total it reported."""
    facts = EntityFacts(cik=1403161, name="VISA INC.", facts=[VISA_2010])

    assert facts.shares_outstanding == 469_280_842
