"""Annual statements keep a year the filer names by its start.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2315
"""
from datetime import date

import pytest

from edgar.entity.entity_facts import EntityFacts
from edgar.entity.models import FinancialFact

pytestmark = pytest.mark.fast

CONCEPTS = ("Assets", "AssetsCurrent", "LiabilitiesCurrent", "StockholdersEquity", "Goodwill")

# Both balance sheets of one 10-K, in millions and in the order of CONCEPTS.
# Company Facts tags the two year ends with the same fiscal year.
FILED = {
    "TGT": (2025, "2026-03-11", "0000027419-26-000016", {
        "2025-02-01": (57769, 19454, 20799, 14666, 631),
        "2026-01-31": (59490, 20005, 21230, 16165, 631)}),
    "CRM": (2025, "2026-03-02", "0001108524-26-000060", {
        "2025-01-31": (102928, 29727, 27980, 61173, 51283),
        "2026-01-31": (112305, 28222, 37118, 59142, 57941)}),
    "CRWD": (2024, "2025-03-10", "0001535527-25-000009", {
        "2024-01-31": (6646.520, 4757.307, 2697.279, 2303.950, 638.041),
        "2025-01-31": (8701.578, 6113.345, 3461.050, 3279.494, 912.805)}),
    "ONTO": (2024, "2026-02-24", "0001193125-26-066937", {
        "2024-12-28": (2117.091, 1477.522, 170.089, 1925.882, 329.980),
        "2026-01-03": (2367.741, 1268.035, 218.946, 2100.647, 644.015)}),
}


def _balances(end, fy, filed, accession, millions):
    return [FinancialFact(
        concept=concept, taxonomy="us-gaap", label=concept,
        value=round(amount * 1_000_000), numeric_value=round(amount * 1_000_000), unit="USD",
        period_end=date.fromisoformat(end), period_type="instant",
        fiscal_year=fy, fiscal_period="FY", filing_date=date.fromisoformat(filed),
        form_type="10-K", accession=accession, statement_type="BalanceSheet",
    ) for concept, amount in zip(CONCEPTS, millions, strict=True)]


def _facts(ticker):
    fy, filed, accession, years = FILED[ticker]
    return [fact for end, millions in years.items()
            for fact in _balances(end, fy, filed, accession, millions)]


@pytest.mark.parametrize("ticker, expected", [
    ("TGT", {"FY 2026": 59_490_000_000, "FY 2025": 57_769_000_000}),
    ("CRM", {"FY 2026": 112_305_000_000, "FY 2025": 102_928_000_000}),
    ("CRWD", {"FY 2025": 8_701_578_000, "FY 2024": 6_646_520_000}),
    ("ONTO", {"FY 2025": 2_367_741_000, "FY 2024": 2_117_091_000}),
])
def test_both_filed_years_are_shown(ticker, expected):
    company = EntityFacts(cik=1, name=ticker, facts=_facts(ticker))
    frame = company.balance_sheet(periods=2, period="annual", as_dataframe=True)
    assert frame.loc["Assets"].filter(like="FY").to_dict() == expected


def test_future_schedule_is_still_dropped():
    # Synthetic schedule: one fiscal year behind its period end, like Target's
    # reported year, but the period ends after the filing date.
    fy, filed, accession, _ = FILED["TGT"]
    schedule = _balances("2026-12-31", fy, filed, accession, (1, 2, 3, 4, 5))
    company = EntityFacts(cik=1, name="Target", facts=_facts("TGT") + schedule)
    statement = company.balance_sheet(periods=3, period="annual")
    assert statement.periods == ["FY 2026", "FY 2025"]
    frame = company.balance_sheet(periods=3, period="annual", as_dataframe=True)
    assert frame.loc["Assets", "FY 2026"] == 59_490_000_000
