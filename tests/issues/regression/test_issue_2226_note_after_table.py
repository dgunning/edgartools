"""A unit line in a note just below a table sets its scale.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2226

Some releases put the unit line under the table as a footnote, "($ in thousands,
shares in millions)", with no unit line above it. No other source scales that
table, so the footnote is the last place the unit line can come from.
"""

from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, Scale

pytestmark = pytest.mark.fast

HTML = """
<html><body>
<div>
  <div>Segment Results</div>
  <table>
    <tr><th></th><th>2003</th><th>2004</th></tr>
    <tr><td>Domestic</td><td>$</td><td>8,428,719</td><td>$</td><td>2,770,261</td></tr>
    <tr><td>International</td><td>1,140,601</td><td>563,409</td></tr>
    <tr><td>Total</td><td>$</td><td>9,569,320</td><td>$</td><td>3,333,670</td></tr>
  </table>
  <div>($ in thousands, shares in millions)</div>
</div>
</body></html>
"""


def _segment_scale():
    attachment = SimpleNamespace(content=HTML, document="x.htm", document_type="EX-99.1",
                                 description="", is_html=lambda: True)
    release = EarningsRelease(attachment)
    for table in release.tables:
        if table.dataframe is not None and "Domestic" in [str(i) for i in table.dataframe.index]:
            return table.scale
    raise AssertionError("Segment table not found")


def test_unit_line_below_table_sets_table_scale():
    assert _segment_scale() == Scale.THOUSANDS
