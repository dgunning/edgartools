"""Ignoring a share unit must not narrow which unit wordings are read.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2226

Releases word the amount unit in many ways, and not all of them contain "in millions" or
"in thousands". The wordings below are header lines from real exhibits 99.1:

- Sealed Air, accession 0001012100-25-000090: "(In USD millions, except per share data)"
- Rayonier, accession 0000052827-25-000179: "(millions of dollars, except earnings per share (EPS))"
- Western Midstream, accession 0001423902-25-000105: "thousands except per-unit amounts"

The table around each wording is made up.
"""

from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease

pytestmark = pytest.mark.fast


@pytest.mark.parametrize("unit_line, net_sales", [
    ("(In USD millions, except per share data)", 1_234_000_000),
    ("(millions of dollars, except earnings per share (EPS))", 1_234_000_000),
    ("thousands except per-unit amounts", 1_234_000),
])
def test_header_wording_sets_the_dollar_scale(unit_line, net_sales):
    html = f"""<html><body><div><table>
        <tr><th>{unit_line}</th><th>2025</th><th>2024</th></tr>
        <tr><td>Net sales</td><td>$</td><td>1,234</td><td>$</td><td>1,100</td></tr>
        <tr><td>Net income</td><td>567</td><td>500</td></tr>
    </table></div></body></html>"""
    attachment = SimpleNamespace(content=html, document="x.htm", document_type="EX-99.1",
                                 description="", is_html=lambda: True)
    [table] = EarningsRelease(attachment).tables
    facts = table.to_facts_dataframe()
    assert facts.loc[facts["label"] == "Net sales", "numeric_value"].iloc[0] == net_sales
