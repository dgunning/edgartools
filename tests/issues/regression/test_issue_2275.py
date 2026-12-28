"""
Regression test for GitHub Issue #2275.

Tractor Supply's FY2025 10-K (``0000916365-26-000014``, filed 2026-02-19)
tags the full-year ``NetIncomeLoss`` (1,096,087,000) twice in company facts:
once for the fiscal year (2024-12-29..2025-12-27) and once for Q4 alone
(2025-09-28..2025-12-27). Keeping the reported Q4 double-counted the first
nine months (868,680,000), inflating FY2025 TTM net income to 1,964,767,000.

When a reported Q4 repeats the full-year total for an additive concept and
non-zero nine-month (or Q1-Q3) data exists, ``TTMCalculator`` drops the
duplicate so Q4 is derived from ``FY - YTD_9M`` (or ``FY - (Q1+Q2+Q3)``).

GitHub Issue: https://github.com/dgunning/edgartools/issues/2275
"""

from datetime import date

import pytest

from edgar.entity.models import DataQuality, FinancialFact
from edgar.ttm.calculator import TTMCalculator

pytestmark = [pytest.mark.fast, pytest.mark.regression]

CONCEPT = "us-gaap:NetIncomeLoss"


def _fact(
    start: date,
    end: date,
    value: float,
    fp: str,
    fy: int,
    filing_date: date,
    form_type: str = "10-Q",
    concept: str = CONCEPT,
    unit: str = "USD",
) -> FinancialFact:
    return FinancialFact(
        concept=concept,
        taxonomy="us-gaap",
        label="Net Income (Loss)",
        value=value,
        numeric_value=value,
        unit=unit,
        scale=1,
        period_start=start,
        period_end=end,
        period_type="duration",
        fiscal_year=fy,
        fiscal_period=fp,
        filing_date=filing_date,
        accession=f"0000916365-{fy % 100:02d}-000014",
        form_type=form_type,
        data_quality=DataQuality.HIGH,
    )


def _tractor_supply_fy2025_facts(include_ytd9: bool = True) -> list[FinancialFact]:
    """Exact NetIncomeLoss facts from Tractor Supply FY2025 filings."""
    facts = [
        _fact(date(2024, 12, 29), date(2025, 3, 29), 179_369_000.0, "Q1", 2025, date(2025, 5, 8)),
        _fact(date(2025, 3, 30), date(2025, 6, 28), 430_043_000.0, "Q2", 2025, date(2025, 8, 7)),
        _fact(date(2025, 6, 29), date(2025, 9, 27), 259_268_000.0, "Q3", 2025, date(2025, 11, 6)),
        # FY2025 10-K tags the full year twice: full year and Q4 alone.
        _fact(date(2024, 12, 29), date(2025, 12, 27), 1_096_087_000.0, "FY", 2025, date(2026, 2, 19), "10-K"),
        _fact(date(2025, 9, 28), date(2025, 12, 27), 1_096_087_000.0, "FY", 2025, date(2026, 2, 19), "10-K"),
    ]
    if include_ytd9:
        facts.append(
            _fact(date(2024, 12, 29), date(2025, 9, 27), 868_680_000.0, "Q3", 2025, date(2025, 11, 6))
        )
    return facts


@pytest.mark.parametrize("order", ["as_filed", "reversed"])
def test_q4_equal_to_fy_is_derived_from_ytd9(order):
    facts = _tractor_supply_fy2025_facts(include_ytd9=True)
    if order == "reversed":
        facts = list(reversed(facts))

    calc = TTMCalculator(facts)
    ttm = calc.calculate_ttm(as_of=date(2025, 12, 31))

    assert ttm.value == 1_096_087_000.0
    assert ttm.has_calculated_q4 is True
    q4 = next(q for q in ttm.period_facts if q.period_end == date(2025, 12, 27))
    assert q4.numeric_value == 227_407_000.0
    assert q4.calculation_context == "derived_q4_fy_minus_ytd9"


def test_q4_equal_to_fy_is_derived_from_discrete_q1_q3_when_ytd9_absent():
    facts = _tractor_supply_fy2025_facts(include_ytd9=False)
    calc = TTMCalculator(facts)
    ttm = calc.calculate_ttm(as_of=date(2025, 12, 31))

    assert ttm.value == 1_096_087_000.0
    assert ttm.has_calculated_q4 is True
    q4 = next(q for q in ttm.period_facts if q.period_end == date(2025, 12, 27))
    assert q4.numeric_value == 227_407_000.0
    assert q4.calculation_context == "derived_q4_fy_minus_q1q2q3"


def test_q4_equal_to_fy_propagates_fix_to_subsequent_ttm_windows():
    facts = _tractor_supply_fy2025_facts(include_ytd9=True) + [
        _fact(date(2025, 12, 28), date(2026, 3, 28), 164_524_000.0, "Q1", 2026, date(2026, 5, 7)),
        _fact(date(2026, 3, 29), date(2026, 6, 27), 360_715_000.0, "Q2", 2026, date(2026, 8, 6)),
        _fact(date(2026, 6, 28), date(2026, 9, 26), 224_671_000.0, "Q3", 2026, date(2026, 11, 5)),
    ]
    calc = TTMCalculator(facts)

    assert calc.calculate_ttm(as_of=date(2026, 3, 31)).value == 1_081_242_000.0
    assert calc.calculate_ttm(as_of=date(2026, 6, 30)).value == 1_011_914_000.0
    assert calc.calculate_ttm(as_of=date(2026, 9, 30)).value == 977_317_000.0


def test_q4_equal_to_fy_is_kept_when_nine_months_is_zero():
    facts = [
        _fact(date(2024, 12, 29), date(2025, 3, 29), 5_000_000.0, "Q1", 2025, date(2025, 5, 8)),
        _fact(date(2025, 3, 30), date(2025, 6, 28), -5_000_000.0, "Q2", 2025, date(2025, 8, 7)),
        _fact(date(2025, 6, 29), date(2025, 9, 27), 0.0, "Q3", 2025, date(2025, 11, 6)),
        _fact(date(2024, 12, 29), date(2025, 9, 27), 0.0, "Q3", 2025, date(2025, 11, 6)),
        _fact(date(2024, 12, 29), date(2025, 12, 27), 10_000_000.0, "FY", 2025, date(2026, 2, 19), "10-K"),
        _fact(date(2025, 9, 28), date(2025, 12, 27), 10_000_000.0, "FY", 2025, date(2026, 2, 19), "10-K"),
    ]
    ttm = TTMCalculator(facts).calculate_ttm(as_of=date(2025, 12, 31))

    assert ttm.value == 10_000_000.0
    assert ttm.has_calculated_q4 is False


def test_q4_equal_to_fy_is_kept_for_non_additive_concepts():
    concept = "us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding"
    facts = [
        _fact(date(2024, 12, 29), date(2025, 3, 29), 100.0, "Q1", 2025, date(2025, 5, 8), concept=concept, unit="shares"),
        _fact(date(2025, 3, 30), date(2025, 6, 28), 100.0, "Q2", 2025, date(2025, 8, 7), concept=concept, unit="shares"),
        _fact(date(2025, 6, 29), date(2025, 9, 27), 100.0, "Q3", 2025, date(2025, 11, 6), concept=concept, unit="shares"),
        _fact(date(2024, 12, 29), date(2025, 9, 27), 100.0, "Q3", 2025, date(2025, 11, 6), concept=concept, unit="shares"),
        _fact(date(2024, 12, 29), date(2025, 12, 27), 100.0, "FY", 2025, date(2026, 2, 19), "10-K", concept=concept, unit="shares"),
        _fact(date(2025, 9, 28), date(2025, 12, 27), 100.0, "FY", 2025, date(2026, 2, 19), "10-K", concept=concept, unit="shares"),
    ]
    quarters = TTMCalculator(facts).quarterize()
    q4 = next(q for q in quarters if q.period_end == date(2025, 12, 27))

    assert q4.numeric_value == 100.0
    assert q4.calculation_context is None


def test_q4_equal_to_fy_is_kept_when_prior_quarters_are_missing():
    facts = [
        _fact(date(2024, 12, 29), date(2025, 12, 27), 1_096_087_000.0, "FY", 2025, date(2026, 2, 19), "10-K"),
        _fact(date(2025, 9, 28), date(2025, 12, 27), 1_096_087_000.0, "FY", 2025, date(2026, 2, 19), "10-K"),
    ]
    quarters = TTMCalculator(facts).quarterize()

    assert len(quarters) == 1
    assert quarters[0].numeric_value == 1_096_087_000.0
    assert quarters[0].calculation_context is None


def test_later_amended_q4_is_kept_over_earlier_fy_duplicate():
    facts = _tractor_supply_fy2025_facts(include_ytd9=True) + [
        _fact(date(2025, 9, 28), date(2025, 12, 27), 227_407_000.0, "FY", 2025, date(2026, 3, 10), "10-K/A"),
    ]
    ttm = TTMCalculator(facts).calculate_ttm(as_of=date(2025, 12, 31))

    assert ttm.value == 1_096_087_000.0
    q4 = next(q for q in ttm.period_facts if q.period_end == date(2025, 12, 27))
    assert q4.numeric_value == 227_407_000.0
    assert q4.form_type == "10-K/A"
    assert q4.calculation_context is None


def test_positive_concept_skips_dropping_q4_when_derivation_would_be_negative():
    concept = "us-gaap:Revenues"
    facts = [
        _fact(date(2024, 12, 29), date(2025, 9, 27), 120.0, "Q3", 2025, date(2025, 11, 6), concept=concept),
        _fact(date(2024, 12, 29), date(2025, 12, 27), 100.0, "FY", 2025, date(2026, 2, 19), "10-K", concept=concept),
        _fact(date(2025, 9, 28), date(2025, 12, 27), 100.0, "FY", 2025, date(2026, 2, 19), "10-K", concept=concept),
    ]
    quarters = TTMCalculator(facts).quarterize()

    assert len(quarters) == 1
    assert quarters[0].numeric_value == 100.0
    assert quarters[0].calculation_context is None


def test_q4_only_charge_is_kept_when_only_another_year_has_nine_months():
    """KBR's 2014 goodwill impairment was all in Q4, with no 2014 nine-month fact."""
    concept = "us-gaap:GoodwillImpairmentLoss"
    facts = [
        _fact(date(2012, 1, 1), date(2012, 9, 30), 178_000_000.0, "Q3", 2012, date(2012, 10, 24), concept=concept),
        _fact(date(2012, 7, 1), date(2012, 9, 30), 178_000_000.0, "Q3", 2012, date(2012, 10, 24), concept=concept),
        _fact(date(2012, 1, 1), date(2012, 12, 31), 178_000_000.0, "FY", 2012, date(2013, 2, 20), "10-K", concept=concept),
        # KBR FY2015 10-K, 0001357615-16-000245
        _fact(date(2014, 1, 1), date(2014, 12, 31), 446_000_000.0, "FY", 2015, date(2016, 2, 26), "10-K", concept=concept),
        _fact(date(2014, 10, 1), date(2014, 12, 31), 446_000_000.0, "FY", 2015, date(2016, 2, 26), "10-K", concept=concept),
    ]
    quarters = {q.period_end: q for q in TTMCalculator(facts).quarterize()}

    assert quarters[date(2014, 12, 31)].numeric_value == 446_000_000.0
    assert quarters[date(2014, 12, 31)].calculation_context is None


def test_segment_count_is_not_derived():
    """CRH's FY2024 10-K (0001628280-25-008179) reports 3 segments for the year and for Q4."""
    concept = "us-gaap:NumberOfReportableSegments"
    facts = [
        _fact(date(2024, 1, 1), date(2024, 9, 30), 4.0, "Q3", 2024, date(2024, 11, 7), concept=concept, unit="segment"),
        _fact(date(2024, 1, 1), date(2024, 12, 31), 3.0, "FY", 2024, date(2025, 2, 26), "10-K", concept=concept, unit="segment"),
        _fact(date(2024, 10, 1), date(2024, 12, 31), 3.0, "FY", 2024, date(2025, 2, 26), "10-K", concept=concept, unit="segment"),
    ]
    q4 = {q.period_end: q for q in TTMCalculator(facts).quarterize()}[date(2024, 12, 31)]

    assert q4.numeric_value == 3.0
    assert q4.calculation_context is None
