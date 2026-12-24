"""Issue #2225: a share count takes its unit from the table it sits in.

Gaiam's 2012 release (0001193125-12-451905) states "shares in millions" above a
reconciliation table. The pro forma statement below it declares "(In thousands, except
per share data)", and its 22,704 weighted-average shares are thousands. The unit search
reached the reconciliation's text and read 22,704 thousand shares as 22.7 billion.
"""
from types import SimpleNamespace

from edgar.earnings import EarningsRelease

STATEMENT = """<html><body>
<p>A reconciliation of GAAP net loss per share is set forth below (unaudited, shares in millions):</p>
<table><tr><td>Per share</td><td>2012</td></tr><tr><td>Net loss per share</td><td>(0.49)</td></tr></table>
<p>Consolidated Statements of Operations (In thousands, except per share data)</p>
<table>
<tr><td>Net loss</td><td>(11,157)</td></tr>
<tr><td>Weighted-average shares outstanding:</td><td></td></tr>
<tr><td>Basic</td><td>22,704</td></tr>
<tr><td>Diluted</td><td>22,704</td></tr>
</table></body></html>"""


def _basic_shares():
    release = EarningsRelease(SimpleNamespace(content=STATEMENT, document="s.htm"))
    values = []
    for table in release._extract_tables():
        facts = table.to_facts_dataframe()
        values.extend(facts[facts.label.astype(str).str.fullmatch("Basic")].numeric_value.tolist())
    return values


def test_share_count_keeps_the_unit_of_its_own_table():
    """22,704 is in thousands, not millions: 22,704,000 shares, not 22.7 billion."""
    assert _basic_shares() == [22704.0]
