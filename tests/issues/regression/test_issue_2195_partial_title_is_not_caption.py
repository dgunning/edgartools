"""A header over only some columns is not the table's caption.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2195

Amazon's consolidated statements of stockholders' equity print "Common Stock" over
three columns (Shares, Amount, Treasury Stock), with more columns after them. Since
#1485 a lone spanning title above the column labels becomes the table caption, so
"Common Stock" was printed above the whole statement and the three columns it
grouped lost their group name. The title becomes a caption only when it reaches the
table's last column. Offline.
"""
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


def test_partial_header_is_not_printed_as_a_table_title(table):
    text = table.text()
    assert "Table: Common Stock" not in text
    assert "Common Stock" in text
    assert text.index("Common Stock") < text.index("Shares") < text.index("Net income")
