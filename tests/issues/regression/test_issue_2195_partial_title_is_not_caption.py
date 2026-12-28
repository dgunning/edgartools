"""A header over only some columns is not the table's caption.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2195

Amazon's consolidated statements of stockholders' equity print "Common Stock" over
three columns (Shares, Amount, Treasury Stock), with more columns after them. Since
#1485 a lone spanning title above the column labels becomes the table caption, so
"Common Stock" was printed above the whole statement and the three columns it
grouped lost their group name. The title is a caption only when it starts at the label
column or spans every labelled column below it. Offline.
"""
from pathlib import Path

import pytest

from edgar.documents import HTMLParser, ParserConfig

pytestmark = pytest.mark.fast

GAP = "<td colspan='3'></td>"


def _row(label, *cells):
    return f"<tr><td colspan='3'>{label}</td>" + GAP.join(f"<td colspan='3'>{c}</td>" for c in cells) + "</tr>"


# Rows as filed in 0001018724-26-000004, without the "Accumulated Other Comprehensive
# Income (Loss)" column.
HTML = (
    "<html><body><table>"
    f"<tr>{GAP}<td colspan='15'>Common Stock</td>{GAP * 6}</tr>"
    + _row("", "Shares", "Amount", "Treasury Stock", "Additional Paid-In Capital", "Retained Earnings", "Total")
    + _row("Balance as of January 1, 2023", "10,242", "108", "(7,837)", "75,066", "83,193", "146,043")
    + _row("Net income", "—", "—", "—", "—", "30,425", "30,425")
    + "</table></body></html>"
).encode()


@pytest.fixture(scope="module")
def table():
    document = HTMLParser(ParserConfig(enable_parallel=False, max_workers=1)).parse(HTML)
    return document.tables[0]


def test_partial_header_is_not_the_caption(table):
    assert table.caption is None
    assert "Common Stock" in [cell.content for row in table.headers for cell in row]


def test_partial_header_is_not_printed_as_a_table_title(table):
    text = table.text()
    assert "Table: Common Stock" not in text
    assert "Common Stock" in text
    assert text.index("Common Stock") < text.index("Shares") < text.index("Net income")



def _parse(rows_html):
    html = "<html><body><table>" + rows_html + "</table></body></html>"
    document = HTMLParser(ParserConfig(enable_parallel=False, max_workers=1)).parse(html.encode())
    return document.tables[0]


def _header_texts(table):
    return [cell.content for row in table.headers for cell in row]


LABELS = ("Shares", "Amount", "Treasury Stock", "Additional Paid-In Capital", "Retained Earnings", "Total")


def _figure_rows():
    return (
        _row("Balance as of January 1, 2023", "10,242", "108", "(7,837)", "75,066", "83,193", "146,043")
        + _row("Net income", "—", "—", "—", "—", "30,425", "30,425")
    )


def test_title_at_label_column_stays_caption():
    table = _parse("<tr><td colspan='39'>Loans</td></tr>" + _row("", *LABELS) + _figure_rows())
    assert table.caption == "Loans"


# With the 3-column cells and gaps of _row, the labels fill columns 3-6 (Shares), 9-12, 15-18,
# 21-24, 27-30 and 33-36 (Total).
@pytest.mark.parametrize("trailing", ["", GAP], ids=["to_the_edge", "before_a_spacer"])
def test_title_over_every_labelled_column_stays_caption(trailing):
    table = _parse(f"<tr>{GAP}<td colspan='33'>Equity</td>{trailing}</tr>" + _row("", *LABELS) + _figure_rows())
    assert table.caption == "Equity"
    assert "Equity" not in _header_texts(table)


def test_title_one_labelled_column_short_is_not_caption():
    table = _parse(f"<tr>{GAP}<td colspan='27'>Equity</td>{GAP * 2}</tr>" + _row("", *LABELS) + _figure_rows())
    assert table.caption is None
    assert "Equity" in _header_texts(table)


def test_a_column_labelled_only_in_a_lower_row_counts():
    # The title spans the four labels directly below it; "Total" is named one row further down.
    labels = _row("", *LABELS[:4], "", "") + _row("", "", "", "", "", "Retained Earnings", "Total")
    table = _parse(f"<tr>{GAP}<td colspan='21'>Fair Value</td>{GAP * 4}</tr>" + labels + _figure_rows())
    assert table.caption is None
    assert "Fair Value" in _header_texts(table)


def test_wider_figure_rows_do_not_stop_a_title_being_the_caption():
    # A closing ")" or "%" often sits in its own cell, right of the last label.
    figures = _row("Net income", "1", "2", "3", "4", "5", "6").replace("</tr>", "<td>%</td></tr>")
    table = _parse(f"<tr>{GAP}<td colspan='33'>Equity</td></tr>" + _row("", *LABELS) + figures * 2)
    assert table.caption == "Equity"


def test_title_over_some_columns_heads_them_and_is_not_caption():
    table = _parse(f"<tr>{GAP}<td colspan='12'>Common Stock</td>{GAP * 8}</tr>" + _row("", *LABELS) + _figure_rows())
    assert table.caption is None
    assert "Common Stock" in _header_texts(table)


def test_group_header_over_right_hand_columns_heads_them():
    table = _parse(f"<tr>{GAP * 7}<td colspan='15'>Retained</td></tr>" + _row("", *LABELS) + _figure_rows())
    assert table.caption is None
    assert "Retained" in _header_texts(table)


def test_unaudited_title_keeps_the_date_row_in_the_headers():
    # Earnings releases put "(Unaudited)" above the period-end dates (General Dynamics,
    # 0000040533-26-000036). The dates are the column periods and must stay in headers.
    dates = ("October 4, 2026", "December 31, 2025")
    table = _parse(
        f"<tr>{GAP}<td colspan='9'>(Unaudited)</td></tr>"
        + _row("", *dates)
        + _row("Revenue", "14,566", "12,907")
    )
    headers = _header_texts(table)
    assert all(date in headers for date in dates)


FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "html"
AMAZON_10K = FIXTURES / "amzn" / "10k" / "amzn-10-k-2025-02-07.html"
META_10K = FIXTURES / "meta" / "10k" / "meta-10-k-2025-01-30.html"
KO_10Q = FIXTURES / "ko" / "10q" / "ko-10-q-2025-07-24.html"
IBM_10Q = FIXTURES / "ibm" / "10q" / "ibm-10-q-2025-07-24.html"


def _filed_tables(path):
    return HTMLParser(ParserConfig(enable_parallel=False, max_workers=1)).parse(path.read_bytes()).tables


def test_amazon_stockholders_equity_keeps_its_header_rows():
    # The filed statement of stockholders' equity in the committed Amazon 10-K: "Common Stock"
    # heads Shares, Amount and Treasury Stock. It must be a header, not the table caption,
    # and the labels must stay in the header rows, not become body rows.
    document = HTMLParser(ParserConfig(enable_parallel=False, max_workers=1)).parse(AMAZON_10K.read_bytes())
    # The filing breaks labels over lines ("Treasury\n\n\nStock"), so compare with whitespace collapsed.
    def words(table):
        return [" ".join(text.split()) for text in _header_texts(table)]

    table = next(t for t in document.tables if "Treasury Stock" in words(t))
    assert table.caption is None
    headers = words(table)
    for label in ("Common Stock", "Shares", "Amount", "Treasury Stock"):
        assert label in headers


def test_meta_fair_value_group_header_is_not_the_caption():
    # "Fair Value Measurement at Reporting Date Using" heads the three level columns on the right.
    # The date column before them holds the total, so the title is not over the whole table.
    title = "Fair Value Measurement at Reporting Date Using"
    tables = [t for t in _filed_tables(META_10K)
              if t.caption == title or title in [" ".join(x.split()) for x in _header_texts(t)]]
    assert len(tables) == 2
    assert [t.caption for t in tables] == [None, None]


def test_ibm_group_header_short_of_a_lower_label_row_is_not_the_caption():
    # "Client Financing Receivables" spans both labels directly below it, but the columns to the
    # right ("Sale", "Total") are labelled only in lower rows.
    title = "Client Financing Receivables"
    tables = [t for t in _filed_tables(IBM_10Q) if t.caption == title or title in _header_texts(t)]
    assert len(tables) == 2
    assert [t.caption for t in tables] == [None, None]


def test_coca_cola_title_over_every_labelled_column_is_the_caption():
    # "Gains (Losses)" spans both period groups and all four dates; only the figures reach wider.
    [table] = [t for t in _filed_tables(KO_10Q) if t.caption == "Gains (Losses)"]
    assert "Gains (Losses)" not in _header_texts(table)
