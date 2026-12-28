"""A unit line separated from its table by empty paragraphs was not read.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2250

Source: IAC/InterActiveCorp, exhibit 99.1, accession 0001104659-05-032034 (8-K filed 2005-07-12).
Expedia's gross bookings table is headed "($ in thousands, shares in millions, rounding
differences may exist)", then a blank paragraph, "Gross Bookings" and another blank paragraph.
Only the three blocks above a table are read for its unit, and the blanks used two of them, so
2003 bookings of $9,569,320 thousand came out as $9.6 million. The capitalization table two
pages earlier, "($ in billions; ...)", failed the same way.

La Quinta Holdings, exhibit 99.1, accession 0001564590-16-022077 (8-K filed 2016-08-02) is the
guard: its operating statistics state no unit, and an average daily rate of $84.34 must stay so.

Each fixture is an unchanged part of the exhibit, from a page break to the end of the table.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, Scale

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "html" / "2250"


def _tables(html):
    attachment = SimpleNamespace(content=html, document="ex991.htm", document_type="EX-99.1",
                                 description="", is_html=lambda: True)
    return EarningsRelease(attachment).tables


def _table_with_row(fixture, label):
    tables = [t for t in _tables((FIXTURES / fixture).read_text(encoding="utf-8"))
              if label in [str(i) for i in t.dataframe.index]]
    assert len(tables) == 1
    return tables[0]


def test_expedia_gross_bookings_are_in_thousands():
    table = _table_with_row("expedia-gross-bookings.html", "Domestic")
    assert table.scale == Scale.THOUSANDS
    facts = table.to_facts_dataframe()
    # Total for 2003, then the first quarter of 2004.
    assert facts[facts["label"] == "Total"]["numeric_value"].tolist()[:2] == [9_569_320_000, 3_333_670_000]


def test_iac_capitalization_is_in_billions():
    table = _table_with_row("iac-capitalization.html", "Euvia sale")
    assert table.scale == Scale.BILLIONS
    # Cash and marketable securities, debt and preferred, net cash.
    assert list(table.dataframe.loc["As reported as of 3/31/05"]) == [4.2, 2.2, 2.0]


def test_hotel_daily_rate_is_not_scaled():
    table = _table_with_row("laquinta-operating-statistics.html", "RevPAR")
    assert table.scale == Scale.UNITS
    assert table.dataframe.loc["ADR"].iloc[0, 0] == 84.34


_ROWS = ("<tr><td></td><td>2025</td><td>2024</td></tr><tr><td>Revenue</td><td>$ 10,500</td><td>$ 9,400</td></tr>"
         "<tr><td>Net income</td><td>1,200</td><td>1,100</td></tr>")


_BLANK = '<p style="margin:0in"><font size="2">&nbsp;</font></p>'


def test_unit_line_of_the_previous_table_is_not_taken():
    html = (f"<html><body><div><p>Consolidated results</p><p>($ in thousands)</p><table>{_ROWS}</table>"
            f"{_BLANK}{_BLANK}<p>Store data</p>{_BLANK}<table>{_ROWS}</table></div></body></html>")
    assert [t.scale for t in _tables(html)] == [Scale.THOUSANDS, Scale.UNITS]
