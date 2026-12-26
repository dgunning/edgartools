"""A share unit printed inside the statement's own rows still scales its shares.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2225
Review: dgunning on PR #2233 (share units dropped on 12 filings; Array among the wrong ones).

Ground truth: Array Digital Infrastructure EX-99.1, accession 0000821130-26-000051, filed
2026-11-06. The statement's own caption row reads "(Dollars and shares in thousands, except
per share amounts)", and its "Basic weighted average shares outstanding" row prints 86,489
in the three months ended September 30, 2026. The shares are 86,489,000, not 86,489.

This guards a value that was already right before the fix for #2225. The unit is read from the
text around the table, so a fix that reads less of that text loses it.
"""

from pathlib import Path
from types import SimpleNamespace

from edgar.earnings import EarningsRelease

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html" / "issue2225"
ARRAY = FIXTURES / "array_ex991_0000821130-26-000051.htm"


def _basic_shares():
    release = EarningsRelease(SimpleNamespace(content=ARRAY.read_text(encoding="utf-8", errors="ignore"),
                                              document="array_ex991.htm"))
    return [float(v) for table in release._extract_tables()
            for v in table.to_facts_dataframe().query("label == 'Basic weighted average shares outstanding'")['numeric_value']]


def test_array_basic_shares_are_scaled_to_units():
    """Basic weighted-average shares for the quarter read 86,489 thousand, i.e. 86,489,000."""
    values = _basic_shares()

    assert 86489000.0 in values
    assert 86489.0 not in values
