"""Period start was the first of the month for 52/53-week periods with no week count in the header.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2166

_parse_period_header() starts a duration column on the first day of the month that is the period
length before its end. That is right for a month-end period ("Three Months Ended June 30" starts
April 1) but not for a 52/53-week quarter or year that ends on a weekday near a month end:
"Three Months Ended December 28, 2024" (Apple) began September 29, 2024, not October 1, and the
53-week "Fiscal Year Ended February 2, 2025" (Home Depot) began January 29, 2024, not February 1.

A week count in the header already gives an exact start. Without one, the start is the day after
the prior period end, which the same release carries as a balance-sheet column. When no single
such date fits the duration, the start is None: a calendar-month guess is not reported.

Ground truth: EX-99.1 of Apple 0000320193-25-000007 and Home Depot 0000354950-25-000030, committed
verbatim under tests/fixtures/html_gz (accessions and SHA-256 in that README).
"""
import gzip
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from edgar.earnings import EarningsRelease, StatementType, _align_duration_start, _parse_period_header

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


def _facts(ticker):
    path = next((FIXTURES / ticker / "8k_2025").glob("*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    release = EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]))
    facts = release.to_facts_dataframe()
    return facts[facts["source_statement"] == "income_statement"]


def _duration_start(facts, label, value):
    rows = facts[(facts["label"] == label) & (facts["numeric_value"] == value)]
    assert len(rows) == 1, (label, value, len(rows))
    return rows.iloc[0]["period_start"]


def test_apple_thirteen_week_quarter_starts_after_the_prior_balance_sheet():
    # Apple 0000320193-25-000007: "Total net sales" for the quarter ended December 28, 2024
    facts = _facts("aapl")
    assert _duration_start(facts, "Total net sales (1)", 124_300_000_000) == date(2024, 9, 29)


def test_home_depot_fiscal_year_starts_after_the_prior_balance_sheet():
    # Home Depot 0000354950-25-000030: the 53-week fiscal 2024 began January 29, 2024
    facts = _facts("hd")
    assert _duration_start(facts, "Net sales", 159_514_000_000) == date(2024, 1, 29)


def test_home_depot_quarter_has_no_anchor_so_no_start_is_guessed():
    # The release's balance sheets are February 2, 2025 and January 28, 2024; no date falls
    # 84-100 days before the quarter end, so the start is None rather than November 1
    facts = _facts("hd")
    assert _duration_start(facts, "Net sales", 39_704_000_000) is None


def test_month_end_period_keeps_the_first_of_month_start():
    info = _parse_period_header("Three Months Ended June 30, 2024")
    aligned = _align_duration_start("Three Months Ended June 30, 2024", info,
                                    (date(2024, 3, 31),))
    assert aligned["period_start"] == date(2024, 4, 1)


def test_week_count_header_keeps_its_exact_start():
    header = "12 Weeks Ended - February 16, 2025"
    info = _parse_period_header(header)
    aligned = _align_duration_start(header, info, (date(2024, 9, 1),))
    assert aligned["period_start"] == date(2024, 11, 25)


def test_two_candidate_anchors_are_ambiguous_and_give_no_start():
    header = "Three Months Ended December 28, 2024"
    info = _parse_period_header(header)
    aligned = _align_duration_start(header, info, (date(2024, 9, 28), date(2024, 9, 27)))
    assert aligned["period_start"] is None
    assert aligned["period_end"] == date(2024, 12, 28)


def test_balance_sheet_anchor_is_used_before_the_month_end_start():
    # A 14-week quarter ending on a month end: September 24 is the prior period end, not Sept. 30
    header = "Three Months Ended December 31, 2022"
    info = _parse_period_header(header)
    aligned = _align_duration_start(header, info, (date(2022, 12, 31), date(2022, 9, 24)))
    assert aligned["period_start"] == date(2022, 9, 25)


def test_month_end_period_with_no_anchor_keeps_first_of_month_not_none():
    header = "Three Months Ended December 31, 2022"
    info = _parse_period_header(header)
    aligned = _align_duration_start(header, info, (date(2022, 1, 31),))
    assert aligned["period_start"] == date(2022, 10, 1)


def test_week_count_after_the_date_still_anchors_the_start():
    # "(53 Weeks)" follows the date, so the parser's first-of-month start is not exact;
    # the January 28, 2024 balance sheet gives January 29, not March 1
    header = "Fiscal Year Ended February 2, 2025 (53 Weeks)"
    info = _parse_period_header(header)
    aligned = _align_duration_start(header, info, (date(2024, 1, 28),))
    assert aligned["period_start"] == date(2024, 1, 29)


def test_exact_start_from_a_caption_is_kept_when_the_column_label_has_no_weeks():
    # The caption gives "12 Weeks Ended December 28, 2024"; the column is labelled "2024"
    info = _parse_period_header("12 Weeks Ended December 28, 2024")
    aligned = _align_duration_start("2024", info, (date(2024, 9, 28),))
    assert aligned["period_start"] == date(2024, 10, 6)


def test_week_count_in_the_label_gives_the_exact_start():
    # "(53 Weeks)" in the label is exact even though the period name is "Fiscal Year Ended"
    header = "Fiscal Year Ended February 2, 2025 (53 Weeks)"
    info = _parse_period_header(header)
    assert info["start_from_weeks"] is True
    assert info["period_start"] == date(2024, 1, 29)
    aligned = _align_duration_start(header, info, (date(2024, 1, 28),))
    assert aligned["period_start"] == date(2024, 1, 29)


class _StubTable:
    """A financial table that records the balance-sheet dates it is given."""

    def __init__(self, statement_type, columns):
        self.statement_type = statement_type
        self.dataframe = pd.DataFrame(columns=columns)
        self.received_instant_dates = None

    def to_facts_dataframe(self, fiscal_year_end=None, instant_dates=()):
        self.received_instant_dates = instant_dates
        return pd.DataFrame()


def test_anchor_dates_come_only_from_balance_sheet_tables(monkeypatch):
    # A share repurchase table's September 30 column is not a balance-sheet date
    balance = _StubTable(StatementType.BALANCE_SHEET, ["September 28, 2024", "September 30, 2023"])
    repurchase = _StubTable(StatementType.INCOME_STATEMENT, ["September 30, 2024"])
    tables = [balance, repurchase]
    monkeypatch.setattr(EarningsRelease, "financial_tables", property(lambda self: tables))
    release = EarningsRelease.__new__(EarningsRelease)
    release.fiscal_year_end = None
    release.to_facts_dataframe()
    assert balance.received_instant_dates == (date(2023, 9, 30), date(2024, 9, 28))
    assert repurchase.received_instant_dates == (date(2023, 9, 30), date(2024, 9, 28))
