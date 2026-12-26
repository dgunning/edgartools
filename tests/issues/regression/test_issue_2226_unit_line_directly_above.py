"""A unit line in the paragraph directly above a table sets its dollar scale.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2226

The paragraph right before a table ("($ in thousands, shares in millions)") is read by the
same helper as the unit rows of the table, so a share unit in it does not rescale dollars.
The table has no caption and no header unit, so only this paragraph can scale it.
"""

from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, Scale

pytestmark = pytest.mark.fast

def _domestic_facts(unit_line):
    html = f"""
    <html><body><div>
      <p>{unit_line}</p>
      <table>
        <tr><th></th><th>2003</th><th>2004</th></tr>
        <tr><td>Domestic</td><td>$</td><td>8,428,719</td><td>$</td><td>2,770,261</td></tr>
        <tr><td>International</td><td>1,140,601</td><td>563,409</td></tr>
        <tr><td>Total</td><td>$</td><td>9,569,320</td><td>$</td><td>3,333,670</td></tr>
      </table>
    </div></body></html>
    """
    attachment = SimpleNamespace(content=html, document="x.htm", document_type="EX-99.1",
                                 description="", is_html=lambda: True)
    [table] = EarningsRelease(attachment).tables
    facts = table.to_facts_dataframe()
    return table.scale, facts.loc[facts["label"] == "Domestic", "numeric_value"].tolist()


@pytest.mark.parametrize("unit_line, scale, values", [
    ("Gross bookings by segment ($ in thousands, shares in millions)",
     Scale.THOUSANDS, [8_428_719_000, 2_770_261_000]),
    # Without parentheses the line is not a unit declaration, so its words are read directly.
    ("Gross bookings by segment, dollars in millions, shares in thousands",
     Scale.MILLIONS, [8_428_719_000_000, 2_770_261_000_000]),
])
def test_share_unit_in_paragraph_above_does_not_rescale_dollars(unit_line, scale, values):
    assert _domestic_facts(unit_line) == (scale, values)
