"""A table's share unit comes from its own statement, not from an earlier table.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2225

Ground truth: Gaiam EX-99.1 (2012 results with Real Goods Solar deconsolidated),
accession 0001193125-12-451905, filed 2012-11-07. The tables are captioned
"(In thousands, except per share data)" and report weighted-average basic shares of
22,704 for the three months ended September 30, 2012. The "shares in millions" line
belongs to the non-GAAP reconciliation above an earlier table, and must not scale the
statement tables below it. The statement states no share unit, so the shares stay as
printed (22,704), as the issue 2179 ruling requires for an unstated share unit.
"""

from pathlib import Path
from types import SimpleNamespace

from edgar.earnings import EarningsRelease

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html" / "issue2225"
GAIAM = FIXTURES / "gaiam_ex991_0001193125-12-451905.htm"


def _basic_shares():
    release = EarningsRelease(SimpleNamespace(content=GAIAM.read_text(encoding="utf-8", errors="ignore"),
                                              document="gaiam_ex991.htm"))
    return [float(v) for table in release._extract_tables()
            for v in table.to_facts_dataframe().query("label == 'Basic'")['numeric_value']]


def test_statement_shares_are_not_scaled_to_billions():
    """No 'Basic' share count reads as billions: the 'shares in millions' line above an earlier table is not theirs."""
    values = _basic_shares()

    assert 22704.0 in values
    assert max(values) < 1e8
