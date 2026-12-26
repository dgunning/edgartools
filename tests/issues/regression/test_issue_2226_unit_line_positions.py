"""A dollar unit line with a share unit keeps dollars in thousands, wherever it sits in the table.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2226

The line "($ in thousands, shares in millions)" must read as thousands of dollars whether it is
a table caption, a header cell, a title row, a row label, or a footer row. The share unit must not
rescale the dollars in any of those positions.
"""

from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, Scale

pytestmark = pytest.mark.fast

UNIT_LINE = "($ in thousands, shares in millions)"

ROWS = """
    <tr><td>Domestic</td><td>$</td><td>8,428,719</td><td>$</td><td>2,770,261</td></tr>
    <tr><td>International</td><td>1,140,601</td><td>563,409</td></tr>
    <tr><td>Total</td><td>$</td><td>9,569,320</td><td>$</td><td>3,333,670</td></tr>
"""

HEADER = "<tr><th></th><th>2003</th><th>2004</th></tr>"

TABLES = {
    "caption": f"<table><caption>{UNIT_LINE}</caption>{HEADER}{ROWS}</table>",
    "header": f"<table><tr><th>{UNIT_LINE}</th><th>2003</th><th>2004</th></tr>{ROWS}</table>",
    "title_row": f"<table><tr><td>{UNIT_LINE}</td><td></td><td></td></tr>{HEADER}{ROWS}</table>",
    # A header row repeated below the first data row: its first cell is read as a row label.
    "row_label": f"<table>{HEADER}<tr><td>Bookings</td><td>5</td><td>4</td></tr>"
                 f"<tr><td>{UNIT_LINE}</td><td>2003</td><td>2004</td></tr>{ROWS}</table>",
    "footer": f"<table>{HEADER}{ROWS}<tfoot><tr><td>{UNIT_LINE}</td><td></td><td></td></tr></tfoot></table>",
}


def _domestic_table(table_html):
    html = f"<html><body><div>{table_html}</div></body></html>"
    attachment = SimpleNamespace(content=html, document="x.htm", document_type="EX-99.1",
                                 description="", is_html=lambda: True)
    release = EarningsRelease(attachment)
    for table in release.tables:
        if table.dataframe is not None and "Domestic" in [str(i) for i in table.dataframe.index]:
            return table
    raise AssertionError("Domestic table not found")


@pytest.mark.parametrize("position", sorted(TABLES))
def test_share_unit_line_keeps_dollars_in_thousands(position):
    table = _domestic_table(TABLES[position])
    assert table.scale == Scale.THOUSANDS
    facts = table.to_facts_dataframe()
    assert facts.loc[facts["label"] == "Domestic", "numeric_value"].tolist() == [8_428_719_000, 2_770_261_000]
