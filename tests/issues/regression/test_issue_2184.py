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

from edgar.entity.entity_facts import EntityFacts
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


def _fact(concept, value, *, filed, fy, accession):
    return FinancialFact(
        concept="us-gaap:" + concept, taxonomy="us-gaap", label=concept,
        value=value, numeric_value=value, unit="USD",
        period_start=date(2017, 1, 1), period_end=date(2017, 12, 31), period_type="duration",
        fiscal_year=fy, fiscal_period="FY", filing_date=filed,
        form_type="10-K", accession=accession, statement_type="IncomeStatement",
    )


def test_partial_comparative_replaces_only_the_lines_it_repeats():
    """A later 10-K that repeats only net income must not touch the other FY2017 lines,
    and a concept that appears only in the comparative is not added to the year."""
    original = {"Revenues": 100.0, "CostOfRevenue": 60.0, "GrossProfit": 40.0,
                "OperatingIncomeLoss": 20.0, "IncomeTaxExpenseBenefit": 5.0, "NetIncomeLoss": 15.0}
    facts = [_fact(c, v, filed=date(2018, 2, 16), fy=2017, accession="0000000001-18-000001")
             for c, v in original.items()]
    facts += [
        _fact("NetIncomeLoss", 12.0, filed=date(2019, 2, 15), fy=2018, accession="0000000001-19-000001"),
        _fact("InterestExpense", 3.0, filed=date(2019, 2, 15), fy=2018, accession="0000000001-19-000001"),
    ]
    df = EntityFacts(cik=1, name="Test Co", facts=facts).income_statement(periods=1, as_dataframe=True)

    assert float(df.loc["NetIncomeLoss", "FY 2017"]) == 12.0
    for concept in ("Revenues", "GrossProfit", "OperatingIncomeLoss"):
        assert float(df.loc[concept, "FY 2017"]) == original[concept]
    assert "InterestExpense" not in df.index
