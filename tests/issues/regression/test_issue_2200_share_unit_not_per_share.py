"""Share counts and income rows under an EPS heading are not per-share figures.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2200

"Shares used to compute basic net income per share" contains "per share", so it was
typed per-share and got the unit USD/shares (Adobe: 459 USD/shares). "Net income
attributable to ..." under "CALCULATION OF EARNINGS PER SHARE:" took the heading's
type (Accenture). Offline.
"""
import pytest

from edgar.earnings import RowType, _classify_row_type

pytestmark = pytest.mark.fast


@pytest.mark.parametrize("label, parent, expected", [
    ("Shares used to compute basic net income per share", "", RowType.SHARES),
    ("Shares used to compute diluted net income per share", "", RowType.SHARES),
    ("Diluted", "Shares used in computing earnings per share:", RowType.SHARES),
    ("Weighted average shares outstanding", "", RowType.SHARES),
    ("Net income attributable to Accenture plc", "CALCULATION OF EARNINGS PER SHARE:", RowType.AMOUNT),
    ("Net income per share based on weighted average shares outstanding", "", RowType.PER_SHARE),
    ("Basic", "Earnings per share:", RowType.PER_SHARE),
])
def test_row_type(label, parent, expected):
    assert _classify_row_type(label, parent) == expected
