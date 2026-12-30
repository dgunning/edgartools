"""A period-end date split over two header rows is read when its month is abbreviated.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2215

Plexus prints "Three Months Ended" over "Oct 3, | Sep 27," over "2026 | 2025". The
month-and-day row was recognized only with the month written out ("October 3,"), so the
columns were named "2026" and "2025", the dates became a row of values, and no fact had
a period. Header rows and values are from Plexus's fiscal 2026 fourth-quarter release,
8-K 0000785786-26-000062, exhibit 99.1 (in thousands).
"""
import gzip
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.documents.table_nodes import Cell, Row, TableNode
from edgar.earnings import EarningsRelease, _extract_clean_dataframe, _parse_period_header

pytestmark = [pytest.mark.fast, pytest.mark.regression]


PLXS_FIXTURE = (Path(__file__).parents[2] / "fixtures" / "html_gz" / "plxs" / "8k_2025"
                / "plxsf25q1earningsrelease-e.htm.gz")


def test_plexus_release_facts_have_their_periods():
    # 8-K 0000785786-25-000006, fiscal Q1 2025: "Dec 28, | Dec 30," over "2024 | 2023"
    html = gzip.decompress(PLXS_FIXTURE.read_bytes()).decode("utf-8")
    release = EarningsRelease(SimpleNamespace(content=html, document=PLXS_FIXTURE.name[:-3]), None)

    facts = release.income_statement.to_facts_dataframe()
    net_sales = facts[facts["label"] == "Net sales"]
    assert list(net_sales["numeric_value"]) == [976_122_000.0, 982_607_000.0]
    assert list(net_sales["period_end"]) == [date(2024, 12, 28), date(2023, 12, 30)]  # were None

    balance_sheet = release.balance_sheet
    assert balance_sheet.dataframe.index[0] == "Cash and cash equivalents"  # was "Dec 28,"
    assert [_parse_period_header(p)["period_end"] for p in balance_sheet.periods] == [
        date(2024, 12, 28), date(2024, 9, 28)]


def row(*cells):
    return Row(cells=[Cell(content=text, colspan=span) for text, span in cells])


def income_statement(dates):
    first, second, third, fourth = dates
    return TableNode(rows=[
        row(("", 1), ("Three Months Ended", 2), ("Twelve Months Ended", 2)),
        row(("", 1), (first, 1), (second, 1), (third, 1), (fourth, 1)),
        row(("", 1), ("2026", 1), ("2025", 1), ("2026", 1), ("2025", 1)),
        row(("Net sales", 1), ("1,426,570", 1), ("1,058,366", 1), ("4,964,957", 1), ("4,032,966", 1)),
        row(("Cost of sales", 1), ("1,280,594", 1), ("953,583", 1), ("4,462,288", 1), ("3,626,452", 1)),
    ])


@pytest.mark.parametrize("dates", [
    ("Oct 3,", "Sep 27,", "Oct 3,", "Sep 27,"),              # as Plexus prints it
    ("Oct. 3,", "Sept. 27,", "Oct. 3,", "Sept. 27,"),
    ("October 3,", "September 27,", "October 3,", "September 27,"),
])
def test_split_dates_name_the_columns(dates):
    df = _extract_clean_dataframe(income_statement(dates))

    periods = [_parse_period_header(column) for column in df.columns]
    assert [p["period_end"] for p in periods] == [
        date(2026, 10, 3), date(2025, 9, 27), date(2026, 10, 3), date(2025, 9, 27)]
    assert [p["duration_months"] for p in periods] == [3, 3, 12, 12]
    # The header rows are not rows of values
    assert list(df.index) == ["Net sales", "Cost of sales"]
    assert list(df.loc["Net sales"]) == [1426570.0, 1058366.0, 4964957.0, 4032966.0]


@pytest.mark.parametrize("header, expected", [
    ("Oct 3, - 2026", date(2026, 10, 3)),   # Plexus's balance sheet columns
    ("Sept. 27, 2025", date(2025, 9, 27)),
    ("June 28, 2025", date(2025, 6, 28)),
])
def test_abbreviated_balance_sheet_date_is_an_instant(header, expected):
    period = _parse_period_header(header)
    assert period["period_type"] == "instant"
    assert period["period_end"] == expected


def test_a_word_that_only_starts_like_a_month_is_not_a_date():
    assert _parse_period_header("Mart 3, 2026")["period_end"] is None
