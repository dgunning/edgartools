"""Dollars and shares in millions" keeps its scale in every unit-line position.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2226

A unit line that names dollars and shares together must still read dollars as millions,
whether it is a table caption, a header cell, a title row, a footer row, or a paragraph
directly above the table. Dropping the share clause must not drop the scale. The McDonald's
filing 0000063908-25-000006 uses this wording, which is why this case is pinned here.
"""

from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, Scale

pytestmark = pytest.mark.fast

UNIT_LINE = "(Dollars and shares in millions)"

ROWS = """
    <tr><td>Revenue</td><td>$</td><td>1,234</td><td>$</td><td>1,100</td></tr>
    <tr><td>Net income</td><td>567</td><td>500</td></tr>
"""

HEADER = "<tr><th></th><th>2025</th><th>2024</th></tr>"

TABLES = {
    "caption": f"<table><caption>{UNIT_LINE}</caption>{HEADER}{ROWS}</table>",
    "header": f"<table><tr><th>{UNIT_LINE}</th><th>2025</th><th>2024</th></tr>{ROWS}</table>",
    "title_row": f"<table><tr><td>{UNIT_LINE}</td><td></td><td></td></tr>{HEADER}{ROWS}</table>",
    "footer": f"<table>{HEADER}{ROWS}<tfoot><tr><td>{UNIT_LINE}</td><td></td><td></td></tr></tfoot></table>",
    "above": f"<p>{UNIT_LINE}</p><table>{HEADER}{ROWS}</table>",
}


def _revenue_table(table_html):
    html = f"<html><body><div>{table_html}</div></body></html>"
    attachment = SimpleNamespace(content=html, document="x.htm", document_type="EX-99.1",
                                 description="", is_html=lambda: True)
    release = EarningsRelease(attachment)
    for table in release.tables:
        if table.dataframe is not None and "Revenue" in [str(i) for i in table.dataframe.index]:
            return table
    raise AssertionError("Revenue table not found")


@pytest.mark.parametrize("position", sorted(TABLES))
def test_dollars_and_shares_in_millions_keeps_millions(position):
    assert _revenue_table(TABLES[position]).scale == Scale.MILLIONS, position


@pytest.mark.parametrize("position", sorted(TABLES))
def test_dollars_and_shares_in_millions_scales_the_dollar_value(position):
    facts = _revenue_table(TABLES[position]).to_facts_dataframe()
    assert facts.loc[facts["label"] == "Revenue", "numeric_value"].tolist() == [1_234_000_000, 1_100_000_000]
