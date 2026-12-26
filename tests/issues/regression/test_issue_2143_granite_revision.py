"""Opt-in: a later restatement is the one value after as_of(), once per period.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2143

Granite Construction (CIK 861459), FY2017 NetIncomeLoss. The FY2017 10-K (filed
2018-02-16) and the FY2018 10-K (filed 2019-02-22) both report 69,098,000. The
FY2019 10-K (filed 2021-02-22) restates the FY2017 value to 34,116,000. Values and
accessions were read from SEC companyconcept data for NetIncomeLoss.

Without the call, ``as_of()`` returns every filing of the period. With
``latest_filed_per_period()``, a cutoff after 2021-02-22 returns only the restated value.
"""
from datetime import date

import pytest

from edgar.entity.models import FinancialFact
from edgar.entity.query import FactQuery

pytestmark = pytest.mark.fast


def _fact(value, filing_date, accession):
    return FinancialFact(
        concept='us-gaap:NetIncomeLoss', taxonomy='us-gaap', label='Net income (loss)',
        value=value, numeric_value=float(value), unit='USD',
        period_start=date(2017, 1, 1), period_end=date(2017, 12, 31),
        period_type='duration', filing_date=filing_date, form_type='10-K',
        accession=accession,
    )


@pytest.fixture
def granite_facts():
    return [
        _fact(69098000, date(2018, 2, 16), '0000861459-18-000008'),
        _fact(69098000, date(2019, 2, 22), '0001564590-19-003791'),
        _fact(34116000, date(2021, 2, 22), '0001437749-21-003662'),
    ]


def test_default_keeps_every_filing_of_the_period(granite_facts):
    rows = FactQuery(granite_facts, indices={}).as_of(date(2022, 1, 1)).execute()
    assert sorted(f.value for f in rows) == [34116000, 69098000, 69098000]


def test_latest_filed_per_period_keeps_the_restatement(granite_facts):
    rows = FactQuery(granite_facts, indices={}).as_of(date(2022, 1, 1)).latest_filed_per_period().execute()
    assert [f.value for f in rows] == [34116000]
    assert [f.accession for f in rows] == ['0001437749-21-003662']


def test_cutoff_before_restatement_keeps_latest_original(granite_facts):
    rows = FactQuery(granite_facts, indices={}).as_of(date(2020, 6, 30)).latest_filed_per_period().execute()
    assert [f.accession for f in rows] == ['0001564590-19-003791']
    assert [f.value for f in rows] == [69098000]
