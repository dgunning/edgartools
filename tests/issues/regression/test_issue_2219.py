"""Regression test for #2219: an annual balance sheet showed a quarter-end's figures.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2219

Kraft Heinz's 10-K filed 2019-06-07 (accession 0001637459-19-000049) restated the 2018
quarters. SEC company facts carry four balance sheets from it (March 31, June 30,
September 29 and December 29, 2018), all labelled fiscal year 2018, FY, with one filing
date. The annual builder compared the fiscal year and the filing date, found a tie, and
kept the first one it met: March 31.

Expected values are the 2018-12-29 facts in SEC company facts (trimmed fixture, see its
README). The next 10-K, filed 2020-02-14 (0001637459-20-000027), repeats the same total assets.

The later date alone does not pick the year-end. TJX's 10-K filed 2020-03-27 (0000109198-20-000004)
also tags the opening balances of 2019-02-03, the day after year-end, so the balance sheet with
the most lines wins first.
"""
import json
from datetime import date
from itertools import permutations
from pathlib import Path

import pytest

from edgar.entity.entity_facts import EntityFacts
from edgar.entity.models import FinancialFact
from edgar.entity.parser import EntityFactsParser

pytestmark = pytest.mark.fast

ENTITY_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "entity"
KHC_COMPANY_FACTS = ENTITY_FIXTURES / "khc_balance_sheet" / "khc_balance_sheet_companyfacts.json"
TJX_COMPANY_FACTS = ENTITY_FIXTURES / "tjx_balance_sheet" / "tjx_balance_sheet_companyfacts.json"

YEAR_END_2018 = {
    "Assets": 103_461_000_000,
    "StockholdersEquity": 51_657_000_000,
    "Goodwill": 36_503_000_000,
    "RetainedEarningsAccumulatedDeficit": -4_853_000_000,
}


@pytest.fixture(scope="module")
def khc_facts():
    return EntityFactsParser.parse_company_facts(json.loads(KHC_COMPANY_FACTS.read_text("utf-8")))


@pytest.mark.parametrize("filed_by", [None, "2019-06-08"])
def test_fy2018_column_shows_the_year_end_balance_sheet(khc_facts, filed_by):
    df = khc_facts.balance_sheet(periods=10, as_dataframe=True, filed_by=filed_by)
    assert {row: float(df.loc[row, "FY 2018"]) for row in YEAR_END_2018} == YEAR_END_2018


def test_neighbouring_years_are_unchanged(khc_facts):
    """Year ends 2017-12-30 (as restated in 0001637459-19-000049) and 2019-12-28."""
    df = khc_facts.balance_sheet(periods=10, as_dataframe=True)
    assert float(df.loc["Assets", "FY 2017"]) == 120_092_000_000
    assert float(df.loc["Assets", "FY 2019"]) == 101_450_000_000


def test_no_fy2018_column_before_the_10k_was_filed(khc_facts):
    df = khc_facts.balance_sheet(periods=10, as_dataframe=True, filed_by="2019-06-06")
    assert "FY 2018" not in df.columns
    assert float(df.loc["Assets", "FY 2017"]) == 120_232_000_000


def test_opening_balances_the_day_after_year_end_do_not_replace_the_year_end():
    """TJX's year ended 2019-02-02 with assets of $14,326,029 thousand. The 2019-02-03 column
    ($22,570,137 thousand, with operating leases) has no current assets or inventory."""
    facts = EntityFactsParser.parse_company_facts(json.loads(TJX_COMPANY_FACTS.read_text("utf-8")))
    df = facts.balance_sheet(periods=5, as_dataframe=True)
    shown = {row: float(df.loc[row, "FY 2019"]) for row in ("Assets", "AssetsCurrent", "InventoryNet")}
    assert shown == {"Assets": 14_326_029_000, "AssetsCurrent": 8_469_222_000, "InventoryNet": 4_579_033_000}


def _balance_sheet(period_end, assets, fiscal_year=2018):
    """Five lines, the fewest the annual builder accepts for a year."""
    values = {"Assets": assets, "Liabilities": 60.0, "StockholdersEquity": assets - 60.0,
              "LiabilitiesAndStockholdersEquity": assets, "Goodwill": 10.0}
    return [FinancialFact(
        concept="us-gaap:" + concept, taxonomy="us-gaap", label=concept,
        value=value, numeric_value=value, unit="USD",
        period_start=None, period_end=period_end, period_type="instant",
        fiscal_year=fiscal_year, fiscal_period="FY", filing_date=date(fiscal_year + 1, 2, 15),
        form_type="10-K", accession=f"0000000001-{fiscal_year - 1999}-000001", statement_type="BalanceSheet",
    ) for concept, value in values.items()]


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_the_order_of_the_facts_does_not_matter(order):
    sheets = [_balance_sheet(date(2018, 6, 30), 200.0),
              _balance_sheet(date(2018, 9, 30), 300.0),
              _balance_sheet(date(2018, 12, 31), 100.0)]
    # Earlier year ends, so that December is clearly the company's year end
    earlier = [_balance_sheet(date(year, 12, 31), 90.0, fiscal_year=year) for year in (2014, 2015, 2016, 2017)]
    facts = [fact for sheet in earlier + [sheets[i] for i in order] for fact in sheet]
    df = EntityFacts(cik=1, name="Test Co", facts=facts).balance_sheet(periods=1, as_dataframe=True)
    assert float(df.loc["Assets", "FY 2018"]) == 100.0
