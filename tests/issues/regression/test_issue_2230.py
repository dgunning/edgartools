"""Regression test for #2230: an annual balance sheet showed a quarter's figures after a 10-K/A.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2230

A 10-K reports the year-end balance sheet. A later 10-K/A restates it and also carries the
year's quarters, all labelled with the same fiscal year and FY. The annual builder dated each
balance sheet by its first fact, so the year end counted as filed with the 10-K, the quarters
as filed with the 10-K/A, and a quarter won for being newer.

Tyson's 10-K/A filed 2021-02-11 (0000100493-21-000009) restated the year ended 2020-10-03, first
filed on 2020-11-16 (0000100493-20-000132), and adds the first three quarters. FY 2020 showed June
27, 2020. Lyft's 10-K/A filed 2022-04-29 (0001759509-22-000032) restated the year ended 2021-12-31,
first filed on 2022-02-28 (0001759509-22-000016), and adds 2021-09-30, which FY 2021 showed.

Expected values are the year-end facts in SEC company facts (trimmed fixtures, see their READMEs).
Tyson's next 10-K, filed 2021-11-15 (0000100493-21-000122), repeats the restated total assets.
"""
import json
from datetime import date
from pathlib import Path

import pytest

from edgar.entity.entity_facts import EntityFacts
from edgar.entity.models import FinancialFact
from edgar.entity.parser import EntityFactsParser

pytestmark = pytest.mark.fast

ENTITY_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "entity"


def _company_facts(ticker):
    path = ENTITY_FIXTURES / f"{ticker}_balance_sheet" / f"{ticker}_balance_sheet_companyfacts.json"
    return EntityFactsParser.parse_company_facts(json.loads(path.read_text("utf-8")))


@pytest.fixture(scope="module")
def tyson_facts():
    return _company_facts("tsn")


@pytest.fixture(scope="module")
def lyft_facts():
    return _company_facts("lyft")


@pytest.mark.parametrize("filed_by", [None, "2021-02-11"])
def test_tyson_fy2020_column_shows_the_restated_year_end(tyson_facts, filed_by):
    df = tyson_facts.balance_sheet(periods=12, as_dataframe=True, filed_by=filed_by)
    expected = {"Assets": 34_456_000_000, "StockholdersEquity": 15_254_000_000,
                "Goodwill": 10_899_000_000, "RetainedEarningsAccumulatedDeficit": 15_100_000_000}
    assert {row: float(df.loc[row, "FY 2020"]) for row in expected} == expected


def test_tyson_before_the_10ka_shows_the_original_year_end(tyson_facts):
    df = tyson_facts.balance_sheet(periods=12, as_dataframe=True, filed_by="2021-02-10")
    assert float(df.loc["Assets", "FY 2020"]) == 34_741_000_000


def test_tyson_neighbouring_years_are_unchanged(tyson_facts):
    """Year ends 2019-09-28 (as restated in the 10-K/A) and 2021-10-02."""
    df = tyson_facts.balance_sheet(periods=12, as_dataframe=True)
    assert float(df.loc["Assets", "FY 2019"]) == 32_918_000_000
    assert float(df.loc["Assets", "FY 2021"]) == 36_309_000_000


@pytest.mark.parametrize("filed_by", [None, "2022-04-29"])
def test_lyft_fy2021_column_shows_the_restated_year_end(lyft_facts, filed_by):
    df = lyft_facts.balance_sheet(periods=10, as_dataframe=True, filed_by=filed_by)
    expected = {"Assets": 4_773_884_000, "CashAndCashEquivalentsAtCarryingValue": 457_325_000,
                "Liabilities": 3_432_671_000, "StockholdersEquity": 1_341_213_000,
                "RetainedEarningsAccumulatedDeficit": -8_362_572_000}
    assert {row: float(df.loc[row, "FY 2021"]) for row in expected} == expected


def test_lyft_before_the_10ka_shows_the_original_year_end(lyft_facts):
    df = lyft_facts.balance_sheet(periods=10, as_dataframe=True, filed_by="2022-04-28")
    assert float(df.loc["Assets", "FY 2021"]) == 4_773_884_000
    assert float(df.loc["StockholdersEquity", "FY 2021"]) == 1_393_998_000


def test_lyft_neighbouring_years_are_unchanged(lyft_facts):
    df = lyft_facts.balance_sheet(periods=10, as_dataframe=True)
    assert float(df.loc["Assets", "FY 2020"]) == 4_678_964_000
    assert float(df.loc["Assets", "FY 2022"]) == 4_556_431_000


FILED_10K = date(2020, 11, 16)
FILED_10KA = date(2021, 2, 11)
YEAR_END = date(2020, 9, 30)
QUARTER_ASSETS = {date(2019, 12, 31): 200.0, date(2020, 3, 31): 300.0, date(2020, 6, 30): 400.0}


def _balance_sheet(period_end, assets, filed, fiscal_year=2020, extra=()):
    """Five lines, the fewest the annual builder accepts for a year, and any extra ones."""
    values = {"Assets": assets, "Liabilities": 60.0, "StockholdersEquity": assets - 60.0,
              "LiabilitiesAndStockholdersEquity": assets, "Goodwill": 10.0, **dict.fromkeys(extra, 1.0)}
    amended = filed == FILED_10KA
    return [FinancialFact(
        concept="us-gaap:" + concept, taxonomy="us-gaap", label=concept,
        value=value, numeric_value=value, unit="USD",
        period_start=None, period_end=period_end, period_type="instant",
        fiscal_year=fiscal_year, fiscal_period="FY", filing_date=filed,
        form_type="10-K/A" if amended else "10-K",
        accession=f"0000000001-{filed:%y}-00000{2 if amended else 1}", statement_type="BalanceSheet",
    ) for concept, value in values.items()]


def _company(*sheets):
    # Earlier year ends, so that September is clearly the company's year end
    earlier = [_balance_sheet(date(year, 9, 30), 90.0, date(year, 11, 16), fiscal_year=year)
               for year in (2016, 2017, 2018, 2019)]
    return EntityFacts(cik=1, name="Test Co", facts=[f for sheet in [*earlier, *sheets] for f in sheet])


def _assets(facts, column="FY 2020", **kwargs):
    df = facts.balance_sheet(periods=5, as_dataframe=True, **kwargs)
    return float(df.loc["Assets", column]) if column in df.columns else None


ORIGINAL = _balance_sheet(YEAR_END, 100.0, FILED_10K, extra=["InventoryNet", "AccountsPayableCurrent"])
RESTATED = _balance_sheet(YEAR_END, 105.0, FILED_10KA, extra=["InventoryNet", "AccountsPayableCurrent"])
QUARTERS = [_balance_sheet(end, assets, FILED_10KA) for end, assets in QUARTER_ASSETS.items()]


@pytest.mark.parametrize("sheets", [
    [ORIGINAL, RESTATED, *QUARTERS],
    [*QUARTERS, ORIGINAL, RESTATED],
    [QUARTERS[1], ORIGINAL, QUARTERS[2], RESTATED, QUARTERS[0]],
], ids=["year-end-first", "quarters-first", "mixed"])
def test_the_restated_year_end_wins_over_the_quarters_in_the_same_10ka(sheets):
    assert _assets(_company(*sheets)) == 105.0


def test_filed_by_before_the_10ka_shows_the_original_year_end():
    facts = _company(ORIGINAL, RESTATED, *QUARTERS)
    assert _assets(facts, filed_by="2021-02-10") == 100.0
    assert _assets(facts, filed_by="2021-02-11") == 105.0


def test_no_fy2020_column_before_the_10k_was_filed():
    facts = _company(ORIGINAL, RESTATED, *QUARTERS)
    assert _assets(facts, filed_by="2020-11-15") is None
    assert _assets(facts, column="FY 2019", filed_by="2020-11-15") == 90.0
