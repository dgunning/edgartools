"""Regression test for #2230: Tyson FY 2020 balance sheet picked a quarter after a 10-K/A.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2230

Tyson's FY 2020 year-end balance sheet (2020-10-03, Assets $34,456M) appears in both
the original 10-K filed 2020-11-16 (0000100493-20-000132) and the 10-K/A filed
2021-02-11 (0000100493-21-000009), which also tags restated balance sheets for the
first three quarters of FY 2020 (including 2019-12-28 at $33,564M and 2020-06-27 at
$34,323M). Because `period_info` kept only the filing date of the first fact seen for
each period key, the year-end balance sheet kept the earlier 10-K filing date and lost
to the quarter balance sheets that only appeared in the 10-K/A.
"""
from datetime import date
from itertools import permutations

import pytest

from edgar.entity.entity_facts import EntityFacts
from edgar.entity.models import FinancialFact

pytestmark = pytest.mark.fast


def _balance_sheet(
    period_end,
    assets,
    filing_date,
    form_type,
    accession,
    *,
    fiscal_year=2020,
    extra=(),
):
    values = {
        "Assets": assets,
        "Liabilities": 20_000.0,
        "StockholdersEquity": assets - 20_000.0,
        "LiabilitiesAndStockholdersEquity": assets,
        "Goodwill": 10_000.0,
    }
    for name in extra:
        values[name] = 1_000.0
    return [
        FinancialFact(
            concept="us-gaap:" + concept,
            taxonomy="us-gaap",
            label=concept,
            value=value,
            numeric_value=value,
            unit="USD",
            period_start=None,
            period_end=period_end,
            period_type="instant",
            fiscal_year=fiscal_year,
            fiscal_period="FY",
            filing_date=filing_date,
            form_type=form_type,
            accession=accession,
            statement_type="BalanceSheet",
        )
        for concept, value in values.items()
    ]


@pytest.mark.parametrize("order", list(permutations(range(4))))
def test_year_end_wins_when_10ka_repeats_it_with_restated_quarters(order):
    """The year-end uses its latest filing date (10-K/A), tying the quarters and winning on line count."""
    earlier = [
        _balance_sheet(
            date(year, 9, 30),
            30_000.0,
            date(year, 11, 15),
            "10-K",
            f"0000100493-{year - 1999}-000001",
            fiscal_year=year,
        )
        for year in (2016, 2017, 2018, 2019)
    ]
    sheets = [
        _balance_sheet(
            date(2020, 10, 3),
            34_456.0,
            date(2020, 11, 16),
            "10-K",
            "0000100493-20-000132",
            extra=("InventoryNet",),
        ),
        _balance_sheet(
            date(2020, 10, 3),
            34_456.0,
            date(2021, 2, 11),
            "10-K/A",
            "0000100493-21-000009",
            extra=("InventoryNet",),
        ),
        _balance_sheet(
            date(2019, 12, 28),
            33_564.0,
            date(2021, 2, 11),
            "10-K/A",
            "0000100493-21-000009",
        ),
        _balance_sheet(
            date(2020, 6, 27),
            34_323.0,
            date(2021, 2, 11),
            "10-K/A",
            "0000100493-21-000009",
        ),
    ]
    facts = [fact for sheet in earlier + [sheets[i] for i in order] for fact in sheet]
    df = EntityFacts(cik=100493, name="Tyson Foods", facts=facts).balance_sheet(
        periods=1, as_dataframe=True
    )
    assert float(df.loc["Assets", "FY 2020"]) == 34_456.0


def test_earlier_filing_date_does_not_overwrite_latest_when_filed_by_set():
    """With filed_by after the original 10-K but before the 10-K/A, only the 10-K applies."""
    earlier = [
        _balance_sheet(
            date(year, 9, 30),
            30_000.0,
            date(year, 11, 15),
            "10-K",
            f"0000100493-{year - 1999}-000001",
            fiscal_year=year,
        )
        for year in (2016, 2017, 2018, 2019)
    ]
    sheets = [
        _balance_sheet(
            date(2020, 10, 3),
            34_456.0,
            date(2020, 11, 16),
            "10-K",
            "0000100493-20-000132",
            extra=("InventoryNet",),
        ),
        _balance_sheet(
            date(2020, 10, 3),
            34_456.0,
            date(2021, 2, 11),
            "10-K/A",
            "0000100493-21-000009",
            extra=("InventoryNet",),
        ),
        _balance_sheet(
            date(2020, 6, 27),
            34_323.0,
            date(2021, 2, 11),
            "10-K/A",
            "0000100493-21-000009",
        ),
    ]
    facts = [fact for sheet in earlier + sheets for fact in sheet]
    ef = EntityFacts(cik=100493, name="Tyson Foods", facts=facts)
    df_after = ef.balance_sheet(periods=1, as_dataframe=True, filed_by="2021-02-12")
    df_before = ef.balance_sheet(periods=1, as_dataframe=True, filed_by="2020-11-30")
    assert float(df_after.loc["Assets", "FY 2020"]) == 34_456.0
    assert float(df_before.loc["Assets", "FY 2020"]) == 34_456.0
