"""TTM labels and inputs use the fiscal year end in force for each period.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2107

`detect_fiscal_year_end` returns the most common year-end month, which is the old
month for a company that changed its year end. L3Harris ran June years until 2019
and December years since, but with more June years on file the TTM calculator
labelled its December-year quarters a fiscal year ahead (the latest TTM column
read "Q3 2027" for the quarter ended 2026-10-02), and the forward-looking-schedule
filter in front of get_ttm() dropped the new-calendar facts ending July-December
(Q3, the nine-month YTD, the fiscal year) as periods running ahead of their label.

Values are L3Harris (CIK 202058) NetIncomeLoss from SEC Company Facts, each from
its original filing: FY2021 $1,846m in 10-K 0000202058-22-000015; Q1-Q3 2021
$468m, $413m, $481m in 10-Qs 0000202058-21-000020, -000046 and -000054; the
nine months to 2021-10-01 $1,362m. The June years are FY2012-FY2016 and FY2018.
"""
from datetime import date

import pytest

from edgar.entity.enhanced_statement import detect_fiscal_year_end, detect_fiscal_year_ends
from edgar.entity.entity_facts import EntityFacts
from edgar.entity.models import FinancialFact
from edgar.ttm import TTMCalculator

pytestmark = pytest.mark.fast

NI = "NetIncomeLoss"


def fact(start, end, value_m, fy, fp, form, filed):
    return FinancialFact(
        concept=f"us-gaap:{NI}", taxonomy="us-gaap", label="Net Income", value=value_m * 1e6,
        numeric_value=value_m * 1e6, unit="USD", period_start=date.fromisoformat(start),
        period_end=date.fromisoformat(end), period_type="duration", fiscal_year=fy,
        fiscal_period=fp, filing_date=date.fromisoformat(filed), form_type=form,
        statement_type="IncomeStatement")


JUNE_YEARS = [
    fact("2011-07-02", "2012-06-29", 30.6, 2012, "FY", "10-K", "2012-08-27"),
    fact("2012-06-30", "2013-06-28", 113.0, 2013, "FY", "10-K", "2013-08-26"),
    fact("2013-06-29", "2014-06-27", 534.8, 2014, "FY", "10-K", "2014-08-25"),
    fact("2014-06-28", "2015-07-03", 334.0, 2015, "FY", "10-K", "2015-08-31"),
    fact("2015-07-04", "2016-07-01", 324.0, 2016, "FY", "10-K", "2016-08-29"),
    fact("2017-07-01", "2018-06-29", 718.0, 2018, "FY", "10-K", "2018-08-27"),
]
# June-year FY2019, from its 10-Qs and the 10-KT (0000202058-20-000011) that first
# reported the full year; with these a TTM window ends on the transition quarter
JUNE_2019 = [
    fact("2018-06-30", "2018-09-28", 213.0, 2019, "Q1", "10-Q", "2018-10-26"),
    fact("2018-09-29", "2018-12-28", 225.0, 2019, "Q2", "10-Q", "2019-01-30"),
    fact("2018-12-29", "2019-03-29", 243.0, 2019, "Q3", "10-Q", "2019-05-02"),
    fact("2018-06-30", "2019-03-29", 681.0, 2019, "Q3", "10-Q", "2019-05-02"),
    fact("2018-06-30", "2019-06-28", 949.0, 2020, "FY", "10-KT", "2020-03-03"),
]
# The first quarter of June-year FY2020, inside the 2019 transition to December
TRANSITION_QUARTER = fact("2019-06-29", "2019-09-27", 429.0, 2020, "Q1", "10-Q", "2019-10-31")
DECEMBER_2020 = [
    fact("2020-01-04", "2020-04-03", 217.0, 2020, "Q1", "10-Q", "2020-05-07"),
    fact("2020-04-04", "2020-07-03", 283.0, 2020, "Q2", "10-Q", "2020-08-04"),
    fact("2020-07-04", "2020-10-02", 426.0, 2020, "Q3", "10-Q", "2020-11-02"),
    fact("2020-01-04", "2020-10-02", 926.0, 2020, "Q3", "10-Q", "2020-11-02"),
    fact("2020-01-04", "2021-01-01", 1119.0, 2020, "FY", "10-K", "2021-03-01"),
]
DECEMBER_2021 = [
    fact("2021-01-02", "2021-04-02", 468.0, 2021, "Q1", "10-Q", "2021-05-03"),
    fact("2021-04-03", "2021-07-02", 413.0, 2021, "Q2", "10-Q", "2021-08-04"),
    fact("2021-07-03", "2021-10-01", 481.0, 2021, "Q3", "10-Q", "2021-10-29"),
    fact("2021-01-02", "2021-10-01", 1362.0, 2021, "Q3", "10-Q", "2021-10-29"),
    fact("2021-01-02", "2021-12-31", 1846.0, 2021, "FY", "10-K", "2022-02-25"),
]
L3HARRIS = JUNE_YEARS + [TRANSITION_QUARTER] + DECEMBER_2020 + DECEMBER_2021


def test_year_end_change_is_detected_from_the_first_new_year():
    assert detect_fiscal_year_end(L3HARRIS) == 6  # six June years outnumber two December ones
    ends = detect_fiscal_year_ends(L3HARRIS)
    assert ends.changes == ((date.min, 6), (date(2020, 1, 4), 12))
    assert ends.current == 12
    assert ends.label_year(date(2021, 10, 1)) == 2021
    # The transition quarter keeps the June calendar its 10-Q reported it on
    assert ends.label_year(date(2019, 9, 27)) == 2020


def test_ttm_trend_labels_new_calendar_quarters_with_their_own_fiscal_year():
    trend = TTMCalculator(L3HARRIS).calculate_ttm_trend(periods=5)

    latest = trend.iloc[0]
    # Q4 2021 is derived: $1,846m for the year less $1,362m for nine months
    assert latest["as_of_quarter"] == "Q4 2021"  # was "Q4 2022"
    assert latest["ttm_value"] == (468 + 413 + 481 + 484) * 1e6
    assert latest["periods_included"] == [(2021, "Q1"), (2021, "Q2"), (2021, "Q3"), (2021, "Q4")]
    assert list(trend["as_of_quarter"]) == ["Q4 2021", "Q3 2021", "Q2 2021", "Q1 2021", "Q4 2020"]


def test_transition_quarter_gives_its_label_to_the_newer_quarter():
    # Jul-Sep 2019 (Q1 of the June FY2020) and Jan-Mar 2020 (Q1 of the December
    # 2020 year) are both "Q1 2020"; the trend keeps one row per label
    trend = TTMCalculator(L3HARRIS + JUNE_2019).calculate_ttm_trend(periods=20)
    assert trend["as_of_quarter"].is_unique
    q1_2020 = trend[trend["as_of_quarter"] == "Q1 2020"]
    assert list(q1_2020["as_of_date"]) == [date(2020, 4, 3)]
    # The June-calendar windows before the transition keep their labels
    q4_2019 = trend[trend["as_of_quarter"] == "Q4 2019"].iloc[0]
    assert q4_2019["as_of_date"] == date(2019, 6, 28)
    assert q4_2019["ttm_value"] == 949e6


def test_get_ttm_keeps_new_calendar_quarters():
    facts = EntityFacts(cik=202058, name="L3HARRIS TECHNOLOGIES, INC. /DE/", facts=L3HARRIS)
    ttm = facts.get_ttm(NI, as_of=date(2022, 1, 31))
    assert ttm.value == 1846e6
    assert ttm.as_of_date == date(2021, 12, 31)
    assert ttm.periods == [(2021, "Q1"), (2021, "Q2"), (2021, "Q3"), (2021, "Q4")]


def test_forward_looking_filter_keeps_new_calendar_facts():
    facts = EntityFacts(cik=202058, name="L3HARRIS TECHNOLOGIES, INC. /DE/", facts=L3HARRIS)
    prepared = facts._prepare_quarterly_facts(L3HARRIS)
    kept = {(f.period_start, f.period_end) for f in prepared}
    # Checked against the June year end these ran a year ahead of their label
    assert (date(2021, 7, 3), date(2021, 10, 1)) in kept      # Q3 2021, $481m
    assert (date(2021, 1, 2), date(2021, 10, 1)) in kept      # nine months, $1,362m
    assert (date(2021, 1, 2), date(2021, 12, 31)) in kept     # FY2021, $1,846m
    assert (date(2020, 7, 4), date(2020, 10, 2)) in kept      # Q3 2020, $426m


def test_52_53_week_drift_is_not_a_year_end_change():
    # Marvell's January years close on the Saturday nearest January 31, so some
    # end on February 1-3; those count as January (GH #1802)
    marvell = [
        fact("2022-01-30", "2023-01-28", 1.0, 2023, "FY", "10-K", "2023-03-09"),
        fact("2023-01-29", "2024-02-03", 1.0, 2024, "FY", "10-K", "2024-03-13"),
        fact("2024-02-04", "2025-02-01", 1.0, 2025, "FY", "10-K", "2025-03-12"),
    ]
    assert detect_fiscal_year_ends(marvell).changes == ((date.min, 1),)


def test_a_calendar_that_switches_back_keeps_the_single_most_common_month():
    flip = JUNE_YEARS[:3] + [
        fact("2014-06-28", "2014-12-26", 1.0, 2014, "FY", "10-K", "2015-02-20"),  # not a full year
        fact("2014-12-27", "2015-12-25", 1.0, 2015, "FY", "10-K", "2016-02-19"),
        fact("2015-12-26", "2016-06-24", 1.0, 2016, "FY", "10-K", "2016-08-19"),  # not a full year
        fact("2016-06-25", "2017-06-30", 1.0, 2017, "FY", "10-K", "2017-08-25"),
    ]
    ends = detect_fiscal_year_ends(flip)
    assert ends.changes == ((date.min, detect_fiscal_year_end(flip)),)


def test_no_annual_facts_keeps_the_december_default():
    assert detect_fiscal_year_ends(DECEMBER_2021[:3]).changes == ((date.min, 12),)
