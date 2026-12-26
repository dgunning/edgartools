"""A date line under "(Unaudited)" keeps its dates and the title stays a column label.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2195

General Dynamics' earnings release (0000040533-26-000036, Exhibit 99.1) prints
"(Unaudited)" over the second of two balance-sheet date columns, with the dates in
the row below it. The title spans one date column only, so it is not the table's
caption, and both dates stay in the header rows. The HTML here is a synthetic
reduction of that table's layout (colspan cells, first three line items only),
not the filed markup. Offline.
"""
import pytest

from edgar.documents import HTMLParser, ParserConfig

pytestmark = pytest.mark.fast


def _cell(text, span=3):
    return f"<td colspan='{span}'>{text}</td>"


def _row(*cells):
    return "<tr>" + "".join(_cell(text, span) for text, span in cells) + "</tr>"


HTML = (
    "<html><body><table>"
    + _row(("", 3), ("(Unaudited)", 3), ("", 3), ("", 3))
    + _row(("", 3), ("October 4, 2026", 3), ("", 3), ("December 31, 2025", 3))
    + _row(("Cash and equivalents", 3), ("$", 3), ("4,388", 3), ("", 3), ("$", 3), ("2,333", 3))
    + _row(("Accounts receivable", 3), ("2,529", 6), ("2,406", 6))
    + _row(("Unbilled receivables", 3), ("8,906", 6), ("8,380", 6))
    + "</table></body></html>"
).encode()


@pytest.fixture(scope="module")
def table():
    document = HTMLParser(ParserConfig(enable_parallel=False, max_workers=1)).parse(HTML)
    return document.tables[0]


def test_unaudited_title_over_one_date_column_is_not_the_caption(table):
    assert table.caption is None


def test_both_balance_sheet_dates_stay_in_the_header_rows(table):
    header_text = [cell.content for row in table.headers for cell in row]
    assert "October 4, 2026" in header_text
    assert "December 31, 2025" in header_text


def test_cash_value_stays_on_its_row_with_its_dates(table):
    text = table.text()
    assert text.index("October 4, 2026") < text.index("December 31, 2025")
    line = next(line for line in text.splitlines() if "Cash and equivalents" in line)
    assert line.index("4,388") < line.index("2,333")


@pytest.mark.parametrize("header", [
    "(Unaudited) - October 4, 2026",
    "As of - October 4, 2026",
])
def test_a_banner_joined_over_a_date_keeps_the_period(header):
    """The banner rows over a date are joined into the column label; the period is the date.

    General Dynamics' balance sheet lost 27 facts' periods and ARCC's 8 until the banner
    was read off the label."""
    from edgar.earnings import _parse_period_header
    assert str(_parse_period_header(header)["period_end"]) == "2026-10-04"
