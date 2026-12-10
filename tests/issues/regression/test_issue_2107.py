"""A change in year-end month must not drop either era of quarterly results.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2107
"""
from datetime import date

import pytest

from edgar.entity.enhanced_statement import EnhancedStatementBuilder
from edgar.entity.models import FinancialFact

pytestmark = pytest.mark.fast

REVENUE = "RevenueFromContractWithCustomerExcludingAssessedTax"


def financial_fact(start, end, year, period, filed, amount, form="10-K", concept=REVENUE):
    return FinancialFact(
        concept=concept,
        taxonomy="us-gaap",
        label=concept,
        value=amount,
        numeric_value=amount,
        unit="USD",
        period_start=date.fromisoformat(start),
        period_end=date.fromisoformat(end),
        period_type="duration",
        fiscal_year=year,
        fiscal_period=period,
        filing_date=date.fromisoformat(filed),
        form_type=form,
        statement_type="IncomeStatement",
    )


def test_l3harris_quarterly_revenue_survives_fiscal_year_end_change():
    # Dates and values selected from SEC Company Facts, CIK 202058. In
    # 2020-Q2's 10-Q (0000202058-20-000053), the three-month revenue
    # ending July 3 is $4,445m, not the six-month $9,071m.
    facts = [
        financial_fact("2017-07-01", "2018-06-29", 2018, "FY", "2018-08-27", 6_182_000_000, concept="Revenues"),
        financial_fact("2018-06-30", "2019-06-28", 2019, "FY", "2019-08-22", 6_801_000_000),
        financial_fact("2019-06-29", "2020-01-03", 2020, "FY", "2020-03-03", 9_263_000_000, "10-KT"),
        financial_fact("2020-01-04", "2021-01-01", 2020, "FY", "2021-03-01", 18_194_000_000),
        financial_fact("2018-09-29", "2018-12-28", 2019, "Q2", "2019-01-30", 1_666_000_000, "10-Q"),
        financial_fact("2020-04-04", "2020-07-03", 2020, "Q2", "2020-08-04", 4_445_000_000, "10-Q"),
        financial_fact("2020-01-04", "2020-07-03", 2020, "Q2", "2020-08-04", 9_071_000_000, "10-Q"),
    ]

    statement = EnhancedStatementBuilder().build_multi_period_statement(
        facts, "IncomeStatement", annual=False
    )
    df = statement.to_dataframe()
    assert statement.periods == ["Q2 2020", "Q2 2019"]
    assert df.loc[REVENUE, "Q2 2020"] == 4_445_000_000
    assert df.loc[REVENUE, "Q2 2019"] == 1_666_000_000


def test_vf_fiscal_year_moves_from_december_to_march():
    # SEC Company Facts, CIK 103379. The three-month net income is
    # $109,889,000 in 0000103379-17-000006 and $507,121,000 in
    # 0000103379-18-000013. The new FY started in April 2018.
    ni = "NetIncomeLoss"
    facts = [
        financial_fact("2016-01-03", "2016-12-31", 2016, "FY", "2017-03-01", 1_074_106_000, concept=ni),
        financial_fact("2017-01-01", "2017-12-30", 2017, "FY", "2018-02-28", 614_923_000, concept=ni),
        financial_fact("2018-04-01", "2019-03-30", 2019, "FY", "2019-05-24", 1_259_792_000, concept=ni),
        financial_fact("2017-04-02", "2017-07-01", 2017, "Q2", "2017-08-02", 109_889_000, "10-Q", ni),
        financial_fact("2018-07-01", "2018-09-29", 2019, "Q2", "2018-10-31", 507_121_000, "10-Q", ni),
    ]

    statement = EnhancedStatementBuilder().build_multi_period_statement(
        facts, "IncomeStatement", annual=False
    )
    df = statement.to_dataframe()
    assert statement.periods == ["Q2 2019", "Q2 2017"]
    assert df.loc[ni, "Q2 2019"] == 507_121_000
    assert df.loc[ni, "Q2 2017"] == 109_889_000


def test_l3harris_transition_quarter_does_not_replace_first_calendar_quarter():
    # SEC Company Facts (CIK 202058) and the original 10-Qs:
    # 0000202058-19-000103 reports $4,431m for the September 2019 stub
    # quarter; 0000202058-20-000040 reports $4,626m for April 2020.
    # The original transition report is 0000202058-20-000011 (10-KT).
    facts = [
        financial_fact("2018-06-30", "2019-06-28", 2019, "FY", "2019-08-22", 6_801_000_000),
        financial_fact("2019-06-29", "2019-09-27", 2020, "Q1", "2019-10-31", 4_431_000_000, "10-Q"),
        financial_fact("2019-06-29", "2020-01-03", 2020, "FY", "2020-03-03", 9_263_000_000, "10-KT"),
        financial_fact("2020-01-04", "2020-04-03", 2020, "Q1", "2020-05-07", 4_626_000_000, "10-Q"),
        financial_fact("2020-01-04", "2021-01-01", 2020, "FY", "2021-03-01", 18_194_000_000),
    ]

    statement = EnhancedStatementBuilder().build_multi_period_statement(
        facts, "IncomeStatement", annual=False
    )
    df = statement.to_dataframe()
    assert df.loc[REVENUE, "Q1 2020"] == 4_626_000_000
    assert 4_431_000_000 not in df.loc[REVENUE].values


def test_short_expense_fact_in_regular_10k_does_not_exclude_quarter():
    # Synthetic counterexample: a regular 10-K expense covers exactly the
    # gap between the full-year anchors but is not a transition report.
    facts = [
        financial_fact("2018-07-01", "2019-06-30", 2019, "FY", "2019-08-15", 800_000_000),
        financial_fact("2019-07-01", "2019-09-30", 2020, "Q1", "2019-11-01", 220_000_000, "10-Q"),
        financial_fact(
            "2019-07-01", "2019-12-31", 2019, "FY", "2020-02-20", 12_000_000,
            concept="AdvertisingExpense",
        ),
        financial_fact("2020-01-01", "2020-12-31", 2020, "FY", "2021-02-20", 970_000_000),
        financial_fact("2020-04-01", "2020-06-30", 2020, "Q2", "2020-08-03", 245_000_000, "10-Q"),
    ]

    statement = EnhancedStatementBuilder().build_multi_period_statement(
        facts, "IncomeStatement", annual=False
    )
    df = statement.to_dataframe()
    assert df.loc[REVENUE, "Q1 2020"] == 220_000_000
    assert df.loc[REVENUE, "Q2 2020"] == 245_000_000
