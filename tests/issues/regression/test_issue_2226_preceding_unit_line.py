"""A page-header unit line far above a table sets its scale.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2226

In Expedia's 8-K exhibit 99.1 the supplemental table "Gross Bookings" is read as
units, because its unit line "($ in thousands, shares in millions, ...)" sits in a
page header several containers above the table, outside the three-sibling window
the scale detection reads. The nearest unit declaration before the table is used.
"""

from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, Scale

pytestmark = pytest.mark.fast

_FILLER = "".join(f"<p>Supplemental note {i} on reporting and definitions.</p>" for i in range(6))

HTML = f"""
<html><body>
<div>
  <div>Expedia, Inc. Supplemental Information ($ in thousands, shares in millions, rounding differences may exist)</div>
  {_FILLER}
</div>
<div>
  <div>Gross Bookings</div>
  <table>
    <tr><th></th><th>2003</th><th>2004</th></tr>
    <tr><th></th><th>FYE 12/31</th><th>Q1</th></tr>
    <tr><td>Domestic</td><td>$</td><td>8,428,719</td><td>$</td><td>2,770,261</td></tr>
    <tr><td>International</td><td>1,140,601</td><td>563,409</td></tr>
    <tr><td>Total</td><td>$</td><td>9,569,320</td><td>$</td><td>3,333,670</td></tr>
  </table>
</div>
</body></html>
"""


def _gross_bookings_scale():
    attachment = SimpleNamespace(content=HTML, document="x.htm", document_type="EX-99.1",
                                 description="", is_html=lambda: True)
    release = EarningsRelease(attachment)
    for table in release.tables:
        if table.dataframe is not None and "Domestic" in [str(i) for i in table.dataframe.index]:
            return table.scale
    raise AssertionError("Gross Bookings table not found")


def test_unit_line_above_distant_sibling_sets_table_scale():
    assert _gross_bookings_scale() == Scale.THOUSANDS
