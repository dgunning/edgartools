"""Annual statements kept original values when later filings restated comparatives.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2184
"""

import json
from datetime import date
from pathlib import Path

import pytest

from edgar.entity.enhanced_statement import EnhancedStatementBuilder
from edgar.entity.models import FinancialFact
from edgar.entity.parser import EntityFactsParser

pytestmark = pytest.mark.fast

KHC_COMPANY_FACTS = Path(__file__).resolve().parents[2] / "fixtures/entity/statements_as_of/khc_income_companyfacts.json"
COST_CONCEPTS = ("CostOfGoodsAndServicesSold", "CostOfRevenue")


def _cost_value(statement, period="FY 2017"):
    rows = statement.index[statement.index.isin(COST_CONCEPTS)]
    assert len(rows) == 1
    assert "CostOfGoodsSold" not in statement.index
    return statement.loc[rows[0], period]


@pytest.mark.parametrize(
    "filed_by,operating_income,cost",
    [
        ("2019-06-06", 6_773_000_000, 16_529_000_000),
        ("2019-06-08", 6_057_000_000, 17_043_000_000),
        (None, 6_057_000_000, 17_043_000_000),
    ],
)
def test_khc_fy2017_comparatives_use_the_latest_filing_by_the_cutoff(filed_by, operating_income, cost):
    """KHC's original 10-K is 0001637459-18-000015, filed 2018-02-16.

    Its 10-K filed 2019-06-07 (0001637459-19-000049) restated both amounts.
    The values are verbatim in the SEC company-facts fixture.
    """
    facts = EntityFactsParser.parse_company_facts(json.loads(KHC_COMPANY_FACTS.read_text(encoding="utf-8")))
    kwargs = {} if filed_by is None else {"filed_by": filed_by}
    statement = facts.income_statement(periods=12, as_dataframe=True, **kwargs)

    assert statement.loc["OperatingIncomeLoss", "FY 2017"] == operating_income
    assert _cost_value(statement) == cost


def _fact(concept, value, *, fiscal_year, filed, end=date(2017, 12, 31)):
    return FinancialFact(
        concept=f"us-gaap:{concept}",
        taxonomy="us-gaap",
        label=concept,
        value=value,
        numeric_value=float(value),
        unit="USD",
        period_start=date(end.year, 1, 1),
        period_end=end,
        period_type="duration",
        fiscal_year=fiscal_year,
        fiscal_period="FY",
        filing_date=filed,
        form_type="10-K",
        accession=f"0000000000-{filed.year % 100:02d}-000001",
        statement_type="IncomeStatement",
    )


def _partial_comparative_facts():
    """A six-fact original year and a two-fact later comparative.

    The third fiscal-year group is deliberately sparse and ends on another date.
    Only original OperatingIncomeLoss and CostOfGoodsSold are repeated.
    """
    original = [
        _fact(concept, value, fiscal_year=2017, filed=date(2018, 2, 16))
        for concept, value in [
            ("Revenues", 100),
            ("CostOfGoodsSold", 60),
            ("GrossProfit", 40),
            ("OperatingIncomeLoss", 20),
            ("IncomeTaxExpenseBenefit", 4),
            ("NetIncomeLoss", 16),
        ]
    ]
    partial = [
        _fact(concept, value, fiscal_year=2018, filed=date(2019, 2, 15))
        for concept, value in [("OperatingIncomeLoss", 25), ("CostOfGoodsAndServicesSold", 65)]
    ]
    separate_sparse = [
        _fact(
            "OperatingIncomeLoss",
            50,
            fiscal_year=2018,
            filed=date(2019, 2, 15),
            end=date(2018, 12, 31),
        )
    ]
    return original + partial + separate_sparse


def _partial_statement(facts):
    builder = EnhancedStatementBuilder()
    statement = builder.build_multi_period_statement(facts, "IncomeStatement", periods=12, annual=True)
    return statement.to_dataframe()


@pytest.mark.parametrize("reverse", [False, True], ids=["filed_order", "reversed"])
def test_partial_comparative_overlays_only_the_selected_original_year(reverse):
    facts = _partial_comparative_facts()
    if reverse:
        facts.reverse()
    statement = _partial_statement(facts)

    assert "FY 2017" in statement.columns
    assert "FY 2018" not in statement.columns
    assert statement.loc["OperatingIncomeLoss", "FY 2017"] == 25
    assert _cost_value(statement) == 65
    assert statement.loc["Revenues", "FY 2017"] == 100
    assert statement.loc["NetIncomeLoss", "FY 2017"] == 16


@pytest.mark.parametrize("reverse", [False, True], ids=["annual_first", "quarterly_first"])
def test_quarterly_cost_retagging_does_not_drop_original_annual_cost(reverse):
    facts = _partial_comparative_facts()
    facts[7].period_start = date(2017, 10, 1)
    if reverse:
        facts.reverse()

    statement = _partial_statement(facts)

    assert statement.loc["OperatingIncomeLoss", "FY 2017"] == 25
    assert _cost_value(statement) == 60


def test_quarterly_facts_do_not_qualify_a_sparse_year():
    facts = _partial_comparative_facts()
    for concept in ("Revenues", "GrossProfit", "NetIncomeLoss", "CostOfRevenue"):
        quarter = _fact(concept, 10, fiscal_year=2018, filed=date(2019, 2, 15), end=date(2018, 12, 31))
        quarter.period_start = date(2018, 10, 1)
        facts.append(quarter)

    statement = _partial_statement(facts)
    assert "FY 2018" not in statement.columns
    assert statement.loc["OperatingIncomeLoss", "FY 2017"] == 25
