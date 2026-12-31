"""balance_sheet(as_of=...) prefers the latest-filed value (e.g. 10-K/A) per period.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2257

QuantumScape Corp (CIK 1811414) restated its 2020-12-31 balance sheet in a 10-K/A:
- 10-K   0001564590-21-007621 (filed 2021-02-23): us-gaap:Liabilities = 23,594,000 USD
- 10-K/A 0001564590-21-025287 (filed 2021-05-07): us-gaap:Liabilities = 713,293,000 USD

The next balance sheet is 2021-03-31, in the 10-Q 0001564590-21-028149 (filed 2021-05-17):
us-gaap:Liabilities = 320,737,000 USD.

Values and accessions were verified directly against SEC EDGAR filings.
Before the fix, ``balance_sheet(as_of=date(2021, 5, 10))`` called
``FactQuery.as_of(as_of).latest_instant()`` without ``latest_filed_per_period()``,
so ``latest_instant()`` kept whichever fact appeared first for the same ``period_end``
and returned the original 10-K value (23,594,000) instead of the 10-K/A value (713,293,000).
"""
from datetime import date

import pytest

from edgar.entity.entity_facts import EntityFacts
from edgar.entity.models import FinancialFact

pytestmark = [pytest.mark.fast, pytest.mark.regression]

ORIGINAL_LIABILITIES = 23_594_000.0
AMENDED_LIABILITIES = 713_293_000.0
Q1_2021_LIABILITIES = 320_737_000.0


def _instant_fact(
    concept: str,
    label: str,
    value: float,
    *,
    period_end: date,
    filing_date: date,
    form_type: str,
    accession: str,
    fiscal_year: int = 2020,
    fiscal_period: str = "FY",
) -> FinancialFact:
    return FinancialFact(
        concept=concept,
        taxonomy="us-gaap",
        label=label,
        value=value,
        numeric_value=value,
        unit="USD",
        period_start=None,
        period_end=period_end,
        period_type="instant",
        fiscal_year=fiscal_year,
        fiscal_period=fiscal_period,
        filing_date=filing_date,
        form_type=form_type,
        accession=accession,
        statement_type="BalanceSheet",
    )


def _quantumscape_facts(reversed_order: bool = False) -> EntityFacts:
    original = _instant_fact(
        "us-gaap:Liabilities",
        "Total Liabilities",
        ORIGINAL_LIABILITIES,
        period_end=date(2020, 12, 31),
        filing_date=date(2021, 2, 23),
        form_type="10-K",
        accession="0001564590-21-007621",
    )
    amended = _instant_fact(
        "us-gaap:Liabilities",
        "Total Liabilities",
        AMENDED_LIABILITIES,
        period_end=date(2020, 12, 31),
        filing_date=date(2021, 5, 7),
        form_type="10-K/A",
        accession="0001564590-21-025287",
    )
    q1_2021 = _instant_fact(
        "us-gaap:Liabilities",
        "Total Liabilities",
        Q1_2021_LIABILITIES,
        period_end=date(2021, 3, 31),
        filing_date=date(2021, 5, 17),
        form_type="10-Q",
        accession="0001564590-21-028149",
        fiscal_year=2021,
        fiscal_period="Q1",
    )
    pair = [amended, original] if reversed_order else [original, amended]
    return EntityFacts(cik=1811414, name="QuantumScape Corp", facts=[*pair, q1_2021])


@pytest.mark.parametrize("reversed_order", [False, True])
def test_balance_sheet_as_of_prefers_amended_10ka(reversed_order):
    ef = _quantumscape_facts(reversed_order=reversed_order)
    df = ef.balance_sheet(as_of=date(2021, 5, 10), as_dataframe=True)
    row = df[df["concept"] == "us-gaap:Liabilities"]
    assert len(row) == 1
    assert row.iloc[0]["raw_value"] == AMENDED_LIABILITIES
    assert row.iloc[0]["filing_date"] == date(2021, 5, 7)
    assert row.iloc[0]["form_type"] == "10-K/A"


def test_balance_sheet_as_of_inclusive_on_amendment_date():
    ef = _quantumscape_facts()
    df = ef.balance_sheet(as_of=date(2021, 5, 7), as_dataframe=True)
    row = df[df["concept"] == "us-gaap:Liabilities"]
    assert len(row) == 1
    assert row.iloc[0]["raw_value"] == AMENDED_LIABILITIES
    assert row.iloc[0]["form_type"] == "10-K/A"


def test_balance_sheet_as_of_before_amendment_keeps_original():
    ef = _quantumscape_facts()
    df = ef.balance_sheet(as_of=date(2021, 5, 6), as_dataframe=True)
    row = df[df["concept"] == "us-gaap:Liabilities"]
    assert len(row) == 1
    assert row.iloc[0]["raw_value"] == ORIGINAL_LIABILITIES
    assert row.iloc[0]["filing_date"] == date(2021, 2, 23)
    assert row.iloc[0]["form_type"] == "10-K"


def test_balance_sheet_as_of_with_filed_by_cutoff():
    ef = _quantumscape_facts()
    after = ef.balance_sheet(as_of=date(2021, 5, 10), filed_by=date(2021, 5, 10), as_dataframe=True)
    assert list(after[after["concept"] == "us-gaap:Liabilities"]["raw_value"]) == [AMENDED_LIABILITIES]

    before = ef.balance_sheet(as_of=date(2021, 5, 10), filed_by=date(2021, 5, 6), as_dataframe=True)
    assert list(before[before["concept"] == "us-gaap:Liabilities"]["raw_value"]) == [ORIGINAL_LIABILITIES]


def test_balance_sheet_as_of_advances_to_later_period_when_filed():
    ef = _quantumscape_facts()
    df = ef.balance_sheet(as_of=date(2021, 5, 20), as_dataframe=True)
    row = df[df["concept"] == "us-gaap:Liabilities"]
    assert len(row) == 1
    assert row.iloc[0]["raw_value"] == Q1_2021_LIABILITIES
    assert row.iloc[0]["period_end"] == date(2021, 3, 31)


def test_balance_sheet_as_of_statement_returns_amended_value():
    ef = _quantumscape_facts()
    stmt = ef.balance_sheet(as_of=date(2021, 5, 10))
    assert stmt.data.loc["Total Liabilities", "As of 2021-05-10"] == AMENDED_LIABILITIES
