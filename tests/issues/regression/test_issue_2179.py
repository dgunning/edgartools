"""Share counts scale only when the filing states a share unit.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2179

Ground truth: Hasbro EX-99.4 (unaudited pro forma condensed combined statements),
accession 0001193125-19-283325, filed 2019-11-04. The page header reads
"(dollars and shares in thousands, except per share amounts)" and the pro forma
table reports "Weighted-average shares outstanding" of 126,356 (thousands) for the
nine months ended September 29, 2019 and 126,132 for the year ended December 30, 2018.

The unit cases follow the maintainer's ruling on the issue: share rows take the unit
the filing states ("shares in thousands", "shares in millions"); with none stated, or
only "in millions, except per share data", they stay as printed.
"""

from pathlib import Path
from types import SimpleNamespace

from edgar.earnings import EarningsRelease, RowType, _classify_row_type

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html" / "issue2179"
HASBRO = FIXTURES / "hasbro_ex994_0001193125-19-283325.htm"

STATEMENT = """<html><body><p>Consolidated Statements of Operations</p>
<table>
<tr><td>{unit}</td><td>2013</td><td>2012</td></tr>
<tr><td>Revenue</td><td>8,843</td><td>8,365</td></tr>
<tr><td>Weighted average shares outstanding</td><td>52,492</td><td>53,001</td></tr>
<tr><td>Diluted EPS</td><td>$ 0.67</td><td>$ 0.60</td></tr>
</table></body></html>"""


def _facts(content):
    release = EarningsRelease(SimpleNamespace(content=content, document="statement.htm"))
    return [table.to_facts_dataframe() for table in release._extract_tables()]


def _values(frames, label):
    return [float(v) for frame in frames for v in frame.loc[frame['label'] == label, 'numeric_value']]


def test_stated_share_unit_matching_table_scale_scales_shares():
    """Hasbro's pro forma table states shares in thousands, the same as its dollar amounts."""
    frames = _facts(HASBRO.read_text(encoding="utf-8", errors="ignore"))

    # 126,356 thousand shares -> 126,356,000 shares; prior year 126,132 thousand.
    assert _values(frames, 'Weighted-average shares outstanding') == [126356000.0, 126132000.0]
    assert _values(frames, 'Pro forma diluted weighted average shares outstanding') == [134677000.0, 134611000.0]


def test_stated_share_unit_differing_from_table_scale_uses_share_unit():
    """'$ in thousands, shares in millions': the stated share unit (millions) scales the share rows."""
    frames = _facts(STATEMENT.format(unit="($ in thousands, shares in millions)"))

    assert _values(frames, 'Weighted average shares outstanding') == [52492 * 1_000_000.0, 53001 * 1_000_000.0]


def test_dollar_amounts_ignore_the_share_unit_clause():
    """'$ in thousands, shares in millions': revenue is thousands (#2226), not the share unit's millions."""
    frames = _facts(STATEMENT.format(unit="($ in thousands, shares in millions)"))

    assert _values(frames, 'Revenue') == [8843 * 1_000.0, 8365 * 1_000.0]


def test_no_share_unit_leaves_share_counts_unscaled():
    """'in millions, except per share data' states no share unit: shares stay as printed."""
    frames = _facts(STATEMENT.format(unit="(in millions, except per share data)"))

    assert _values(frames, 'Weighted average shares outstanding') == [52492.0, 53001.0]
    assert _values(frames, 'Revenue') == [8843 * 1_000_000.0, 8365 * 1_000_000.0]


def test_an_average_price_or_rate_does_not_take_the_share_unit():
    """Diamondback 8-K 0001539838-26-000180 states "in millions, except per share amounts, shares in
    thousands" and an average repurchase price of $185.94, which came out as 185,940. DaVita 8-K
    0000927066-26-000105 lists a 5.43% rate under "Weighted average effective interest rate:"."""
    content = """<html><body><p>Capital Return</p><table>
    <tr><td>(in millions, except per share amounts, shares in thousands)</td><td>Q3 2026</td><td>Cumulative</td></tr>
    <tr><td>Shares repurchased</td><td>1,348</td><td>44,183</td></tr>
    <tr><td>Number of shares repurchased</td><td>1,348</td><td>44,183</td></tr>
    <tr><td>Weighted average repurchase price</td><td>$ 185.94</td><td>$ 143.66</td></tr>
    <tr><td>Total repurchase cost</td><td>$ 251</td><td>$ 6,348</td></tr></table></body></html>"""
    frames = _facts(content)
    assert _values(frames, 'Weighted average repurchase price') == [185.94, 143.66]
    assert _values(frames, 'Number of shares repurchased') == [1_348_000.0, 44_183_000.0]

    rate = "Weighted average effective interest rate:"
    assert _classify_row_type("At end of the quarter", rate) == RowType.PERCENTAGE
    assert _classify_row_type("Basic", "Weighted average shares outstanding:") == RowType.SHARES
