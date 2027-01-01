"""Reported quarters can have a fiscal year one below the year of fiscal close.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2316
"""
from datetime import date

import pytest

from edgar.entity.entity_facts import EntityFacts
from edgar.entity.models import FinancialFact

pytestmark = pytest.mark.fast


def _income(start, end, fy, fp, filed, millions):
    return FinancialFact(
        concept="NetIncomeLoss", taxonomy="us-gaap", label="Net earnings",
        value=millions * 1_000_000, numeric_value=millions * 1_000_000, unit="USD",
        period_start=date.fromisoformat(start), period_end=date.fromisoformat(end),
        period_type="duration", fiscal_year=fy, fiscal_period=fp,
        filing_date=date.fromisoformat(filed), form_type="10-K" if fp == "FY" else "10-Q",
        statement_type="IncomeStatement",
    )


def test_current_quarter_survives_alongside_the_prior_year_comparative():
    # Target's 10-K (0000027419-26-000016) establishes a January year end.
    # The 10-Q (0000027419-26-000053) reports both three-month amounts
    # under Net earnings. Company Facts tags both with fy=2026, fp=Q3.
    facts = [
        _income("2025-02-02", "2026-01-31", 2025, "FY", "2026-03-11", 3705),
        _income("2025-08-03", "2025-11-01", 2026, "Q3", "2026-11-25", 689),
        _income("2026-08-02", "2026-10-31", 2026, "Q3", "2026-11-25", 1211),
    ]
    company = EntityFacts(cik=27419, name="Target", facts=facts)
    frame = company.income_statement(periods=2, period="quarterly", as_dataframe=True)
    assert frame.loc["NetIncomeLoss", "Q3 2027"] == 1_211_000_000
    assert frame.loc["NetIncomeLoss", "Q3 2026"] == 689_000_000


def test_future_schedule_is_still_excluded():
    facts = [
        _income("2025-02-02", "2026-01-31", 2025, "FY", "2026-03-11", 3705),
        _income("2026-08-02", "2026-10-31", 2026, "Q3", "2026-11-25", 1211),
        # Synthetic schedule with a period ending after the filing date.
        _income("2027-08-01", "2027-10-30", 2026, "Q3", "2026-11-25", 50),
    ]
    statement = EntityFacts(cik=27419, name="Target", facts=facts).income_statement(period="quarterly")
    assert statement.periods == ["Q3 2027"]
