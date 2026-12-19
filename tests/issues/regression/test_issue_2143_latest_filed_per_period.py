"""Opt-in: one fact per period after as_of(), the one filed last.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2143

After ``as_of(2012-03-30)`` on Integrated Electrical Services (CIK 1048268), both
the FY2011 10-K (-37,693,000) and its 10-K/A (-37,823,000) are returned for the
same period. ``latest_filed_per_period()`` keeps the one filed last. The default
(without the call) still returns both rows.
"""
from datetime import date

import pytest

from edgar.entity.models import FinancialFact
from edgar.entity.query import FactQuery

pytestmark = pytest.mark.fast


def _fact(value, filing_date, accession, dimensions=None):
    return FinancialFact(
        concept='us-gaap:NetIncomeLoss', taxonomy='us-gaap', label='Net loss',
        value=value, numeric_value=float(value), unit='USD',
        period_start=date(2010, 10, 1), period_end=date(2011, 9, 30),
        period_type='duration', filing_date=filing_date, form_type='10-K',
        accession=accession, dimensions=dimensions,
    )


@pytest.fixture
def ies_facts():
    return [
        _fact(-37693000, date(2011, 12, 15), '0001193125-11-346104'),
        _fact(-37823000, date(2012, 3, 30), '0001193125-12-143671'),
        _fact(-31000000, date(2011, 12, 15), '0001193125-11-346104', {'srt:Segment': 'X'}),
    ]


def _query(facts):
    return FactQuery(facts, indices={})


def test_default_keeps_every_filing_of_the_period(ies_facts):
    rows = _query(ies_facts).as_of(date(2012, 3, 30)).execute()
    assert sorted(f.accession for f in rows) == ['0001193125-11-346104', '0001193125-11-346104', '0001193125-12-143671']
    assert sorted(f.filing_date for f in rows) == [date(2011, 12, 15), date(2011, 12, 15), date(2012, 3, 30)]


def test_latest_filed_per_period_keeps_the_amendment(ies_facts):
    rows = _query(ies_facts).as_of(date(2012, 3, 30)).latest_filed_per_period().execute()
    values = sorted(f.value for f in rows)
    assert values == [-37823000, -31000000]  # the dimensioned fact is a different key and stays
    amendment = [f for f in rows if f.dimensions is None]
    assert [(f.accession, f.filing_date) for f in amendment] == [('0001193125-12-143671', date(2012, 3, 30))]


def test_cutoff_before_amendment_keeps_original(ies_facts):
    rows = _query(ies_facts).as_of(date(2012, 3, 29)).latest_filed_per_period().execute()
    assert [f.value for f in rows if f.dimensions is None] == [-37693000]
    assert [(f.accession, f.filing_date) for f in rows if f.dimensions is None] == [('0001193125-11-346104', date(2011, 12, 15))]
