"""TTM quarters are labelled from the date they end, not from the last filing to report them.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2268

SEC company facts tag a quarter with the fiscal period of the filing it appears in.
e.l.f. Beauty (CIK 1600033, March year end) tags the quarter ended 2026-03-31 on its
own in its FY2026 10-K (0001600033-26-000020), so that quarter read "FY 2026" where
the statement's column is "Q4 2026". The same 10-K repeats Q3 as "FY", and the next
10-Q (0001600033-26-000050) repeats Q1 as "Q2". Most TTM net income and revenue cells
were therefore empty, and quarters that shared a wrong label were dropped.

Every value below is e.l.f.'s NetIncomeLoss as filed in the accession named beside it.
"""
from datetime import date
from itertools import permutations

import pytest

from edgar.entity.models import FinancialFact
from edgar.ttm import TTMCalculator

pytestmark = [pytest.mark.fast, pytest.mark.regression]


def fact(start, end, value, fy, fp, form, filed, accession):
    return FinancialFact(
        concept="us-gaap:NetIncomeLoss", taxonomy="us-gaap", label="Net Income", value=value,
        numeric_value=value, unit="USD", period_start=date.fromisoformat(start),
        period_end=date.fromisoformat(end), period_type="duration", fiscal_year=fy,
        fiscal_period=fp, filing_date=date.fromisoformat(filed), form_type=form,
        accession=accession, statement_type="IncomeStatement")


K26 = ("10-K", "2026-05-21", "0001600033-26-000020")
Q1_27 = ("10-Q", "2026-08-06", "0001600033-26-000040")
Q2_27 = ("10-Q", "2026-11-05", "0001600033-26-000050")

ELF = [
    fact("2025-04-01", "2025-06-30", 33_311_000, 2026, "FY", *K26),
    fact("2025-07-01", "2025-09-30", 2_996_000, 2026, "FY", *K26),
    fact("2025-10-01", "2025-12-31", 39_376_000, 2026, "FY", *K26),
    fact("2026-01-01", "2026-03-31", -49_365_000, 2026, "FY", *K26),
    fact("2025-04-01", "2026-03-31", 26_318_000, 2026, "FY", *K26),
    # The quarter ended 2026-06-30, then the same quarter repeated a quarter later
    fact("2026-04-01", "2026-06-30", 66_599_000, 2027, "Q1", *Q1_27),
    fact("2026-04-01", "2026-06-30", 66_599_000, 2027, "Q2", *Q2_27),
    fact("2026-07-01", "2026-09-30", 30_030_000, 2027, "Q2", *Q2_27),
]


def test_trend_labels_each_window_with_the_quarter_it_ends_on():
    trend = TTMCalculator(ELF).calculate_ttm_trend(periods=8)

    # Was ["Q2 2027", "FY 2026"]: the Q1 2027 window was labelled "Q2 2027" and dropped
    assert list(trend["as_of_quarter"]) == ["Q2 2027", "Q1 2027", "Q4 2026"]
    assert list(trend["fiscal_period"]) == ["Q2", "Q1", "Q4"]
    assert list(trend["ttm_value"]) == [86_640_000, 59_606_000, 26_318_000]
    assert trend.iloc[-1]["periods_included"] == [
        (2026, "Q1"), (2026, "Q2"), (2026, "Q3"), (2026, "Q4")]


def test_ttm_metric_periods_name_the_quarters():
    ttm = TTMCalculator(ELF).calculate_ttm(as_of=date(2026, 9, 30))

    assert ttm.value == 86_640_000
    assert ttm.periods == [(2026, "Q3"), (2026, "Q4"), (2027, "Q1"), (2027, "Q2")]


def test_quarters_keep_their_reported_label_when_the_year_end_is_unknown():
    # Without an annual fact December is only a default, so it must not relabel quarters
    quarters = [f for f in ELF if f.fiscal_period != "FY"]
    quarters += [fact("2025-10-01", "2025-12-31", 39_376_000, 2026, "Q3", "10-Q", "2026-02-05",
                      "0001600033-26-000007"),
                 fact("2025-07-01", "2025-09-30", 2_996_000, 2026, "Q2", "10-Q", "2025-11-10",
                      "0001600033-25-000058")]
    trend = TTMCalculator(quarters).calculate_ttm_trend(periods=1)
    assert [fp for _, fp in trend.iloc[0]["periods_included"]] == ["Q2", "Q3", "Q2", "Q2"]


def test_fy_tagged_quarters_alone_do_not_set_the_year_end():
    from edgar.ttm.calculator import _period_labeller

    # Without the annual fact, ELF[4], the four quarters the 10-K tags "FY" end in four
    # different months. The label must not depend on which of them comes first.
    labels = {_period_labeller([*order, *ELF[5:]])(ELF[-1]) for order in permutations(ELF[:4])}
    assert labels == {(2027, "Q2")}


def test_sixteen_week_quarter_keeps_its_reported_label():
    from edgar.ttm.calculator import _period_labeller

    # Kroger's first quarter ends in May, four months after its January year end
    label = _period_labeller([
        fact("2024-02-04", "2025-02-01", 2_665_000_000, 2025, "FY", "10-K", "2025-04-01",
             "0001558370-25-004267")])
    quarter = fact("2025-02-02", "2025-05-24", 866_000_000, 2025, "Q1", "10-Q", "2025-06-27",
                   "0001558370-25-008960")
    assert label(quarter)[1] == "Q1"
