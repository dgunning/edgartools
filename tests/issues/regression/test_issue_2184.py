"""Regression test for #2184: an annual statement ignored a later 10-K's restatement.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2184

Kraft Heinz restated FY2017 in the 10-K filed 2019-06-07 (accession 0001637459-19-000049).
SEC company facts label those comparatives fiscal year 2018, so the annual builder kept the
FY2017 key from the 10-K filed 2018-02-16 (0001637459-18-000015) and never showed the
restated lines, with or without a ``filed_by`` cutoff.

Values below were read from SEC company facts in the trimmed fixture (see its README):

- OperatingIncomeLoss, 2017-01-01 to 2017-12-30: $6,773M first reported, $6,057M restated.
- Cost of goods sold, same period: $16,529M first reported as CostOfGoodsSold, $17,043M
  restated as CostOfGoodsAndServicesSold.

Rule from the maintainer: when a later 10-K reports the same concept for the same period,
its value replaces the earlier one, line by line. Lines the later filing does not repeat
keep their original values.
"""
import json
from datetime import date
from pathlib import Path

import pytest

from edgar.entity.entity_facts import EntityFacts, get_company_facts
from edgar.entity.models import FinancialFact
from edgar.entity.parser import EntityFactsParser

KHC_COMPANY_FACTS = (Path(__file__).resolve().parents[2] / "fixtures" / "entity"
                     / "statements_as_of" / "khc_income_companyfacts.json")

OPERATING_INCOME_ORIGINAL, OPERATING_INCOME_RESTATED = 6_773_000_000, 6_057_000_000
COGS_ORIGINAL, COGS_RESTATED = 16_529_000_000, 17_043_000_000
COGS_ROWS = ("CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold")


@pytest.fixture(scope="module")
def khc_facts():
    return EntityFactsParser.parse_company_facts(json.loads(KHC_COMPANY_FACTS.read_text("utf-8")))


def _fy2017(df, rows):
    rows = (rows,) if isinstance(rows, str) else rows
    row = next(r for r in rows if r in df.index)
    return float(df.loc[row, "FY 2017"])


def test_cutoff_before_restating_10k_keeps_first_reported_values(khc_facts):
    df = khc_facts.income_statement(periods=3, as_dataframe=True, filed_by="2019-06-06")
    assert _fy2017(df, "OperatingIncomeLoss") == OPERATING_INCOME_ORIGINAL
    assert _fy2017(df, COGS_ROWS) == COGS_ORIGINAL


def test_cutoff_after_restating_10k_shows_restated_values(khc_facts):
    df = khc_facts.income_statement(periods=3, as_dataframe=True, filed_by="2019-06-08")
    assert _fy2017(df, "OperatingIncomeLoss") == OPERATING_INCOME_RESTATED
    assert _fy2017(df, COGS_ROWS) == COGS_RESTATED


def test_no_cutoff_shows_restated_values(khc_facts):
    df = khc_facts.income_statement(periods=12, as_dataframe=True)
    assert _fy2017(df, "OperatingIncomeLoss") == OPERATING_INCOME_RESTATED
    assert _fy2017(df, COGS_ROWS) == COGS_RESTATED


def _fact(concept, value, *, filed, fy, accession, start=date(2017, 1, 1)):
    return FinancialFact(
        concept="us-gaap:" + concept, taxonomy="us-gaap", label=concept,
        value=value, numeric_value=value, unit="USD",
        period_start=start, period_end=date(2017, 12, 31), period_type="duration",
        fiscal_year=fy, fiscal_period="FY", filing_date=filed,
        form_type="10-K", accession=accession, statement_type="IncomeStatement",
    )


ORIGINAL_FY2017 = {"Revenues": 100.0, "CostOfRevenue": 60.0, "GrossProfit": 40.0,
                   "OperatingIncomeLoss": 20.0, "IncomeTaxExpenseBenefit": 5.0, "NetIncomeLoss": 15.0}


def _original_fy2017():
    return [_fact(c, v, filed=date(2018, 2, 16), fy=2017, accession="0000000001-18-000001")
            for c, v in ORIGINAL_FY2017.items()]


def test_partial_comparative_replaces_only_the_lines_it_repeats():
    """A later 10-K that repeats only net income must not touch the other FY2017 lines,
    and a concept that appears only in the comparative is not added to the year."""
    facts = _original_fy2017() + [
        _fact("NetIncomeLoss", 12.0, filed=date(2019, 2, 15), fy=2018, accession="0000000001-19-000001"),
        _fact("InterestExpense", 3.0, filed=date(2019, 2, 15), fy=2018, accession="0000000001-19-000001"),
    ]
    df = EntityFacts(cik=1, name="Test Co", facts=facts).income_statement(periods=1, as_dataframe=True)

    assert float(df.loc["NetIncomeLoss", "FY 2017"]) == 12.0
    for concept in ("Revenues", "GrossProfit", "OperatingIncomeLoss"):
        assert float(df.loc[concept, "FY 2017"]) == ORIGINAL_FY2017[concept]
    assert "InterestExpense" not in df.index


@pytest.mark.parametrize("newest_first", [False, True])
def test_latest_filing_wins_in_any_fact_order(newest_first):
    """Two later 10-Ks restate FY2017 net income. The last one filed is shown,
    whichever order the facts arrive in."""
    facts = _original_fy2017() + [
        _fact("NetIncomeLoss", 12.0, filed=date(2019, 2, 15), fy=2018, accession="0000000001-19-000001"),
        _fact("NetIncomeLoss", 11.0, filed=date(2020, 2, 14), fy=2019, accession="0000000001-20-000001"),
    ]
    if newest_first:
        facts.reverse()
    df = EntityFacts(cik=1, name="Test Co", facts=facts).income_statement(periods=1, as_dataframe=True)

    assert float(df.loc["NetIncomeLoss", "FY 2017"]) == 11.0


@pytest.mark.parametrize("newest_first", [False, True])
def test_fourth_quarter_tagged_as_full_year_does_not_replace_the_annual_value(newest_first):
    """SEC company facts can label a fourth-quarter figure FY. It ends on the same day as
    the year, but it must not replace the annual value of the same concept or of a
    retagged cost of sales line."""
    later = dict(filed=date(2019, 2, 15), fy=2018, accession="0000000001-19-000001", start=date(2017, 10, 1))
    facts = _original_fy2017() + [
        _fact("NetIncomeLoss", 3.0, **later),
        _fact("CostOfGoodsAndServicesSold", 16.0, **later),
    ]
    if newest_first:
        facts.reverse()
    df = EntityFacts(cik=1, name="Test Co", facts=facts).income_statement(periods=1, as_dataframe=True)

    assert float(df.loc["NetIncomeLoss", "FY 2017"]) == 15.0
    assert _fy2017(df, COGS_ROWS) == 60.0


# --- Lines that share a normalized name must not replace each other.
# These read the full company facts already recorded for #910.

CIKS = {"AAPL": 320193, "TSLA": 1318605}


@pytest.fixture
def vcr_cassette_name(request):
    callspec = getattr(request.node, "callspec", None)
    return f"test_issue_910_{callspec.params['ticker'].lower()}_company_facts" if callspec else None


@pytest.mark.vcr
@pytest.mark.parametrize("ticker", ["AAPL"])
def test_total_debt_does_not_replace_noncurrent_debt(ticker):
    """Apple's 10-K for FY2023 (0000320193-23-000106) and for FY2024 (0000320193-24-000123)
    both report $95,281M of non-current term debt at 2023-09-30. LongTermDebt is a larger
    total that later filings also report, and it blanked the non-current line."""
    df = get_company_facts(CIKS[ticker]).balance_sheet(periods=6, as_dataframe=True)
    assert float(df.loc["LongTermDebtNoncurrent", "FY 2023"]) == 95_281_000_000


@pytest.mark.vcr
@pytest.mark.parametrize("ticker", ["TSLA"])
def test_a_cost_component_does_not_replace_total_cost_of_revenue(ticker):
    """Tesla's FY2015 total cost of revenues is $3,122,522K (0001564590-16-013195). The next
    10-K (0001564590-17-003118) repeats it, and restates a narrower line, CostOfGoodsSold,
    to $2,639,926K. That line must not take the total's place."""
    df = get_company_facts(CIKS[ticker]).income_statement(periods=12, as_dataframe=True)
    assert float(df.loc["CostOfGoodsAndServicesSold", "FY 2015"]) == 3_122_522_000
    assert float(df.loc["CostOfGoodsSold", "FY 2015"]) == 2_639_926_000


@pytest.mark.vcr
@pytest.mark.parametrize("ticker", ["TSLA"])
def test_split_adjusted_eps_from_a_10k_two_years_later(ticker):
    """Tesla's FY2020 basic EPS was $0.74 in its 10-Ks for FY2020 and FY2021, and $0.25 in
    the FY2022 10-K (0000950170-23-001409), after the 2022 three-for-one split."""
    df = get_company_facts(CIKS[ticker]).income_statement(periods=12, as_dataframe=True)
    assert float(df.loc["EarningsPerShareBasic", "FY 2020"]) == 0.25
