"""Shares and income that go into a per-share figure were typed as per-share figures.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2200

The row type comes from the label, and "Shares used to compute basic net income per share" holds
"per share", so Adobe's 459 million shares came out as 459 USD/shares. Rows with no such words
take the type of the heading over them, so Accenture's net income under "CALCULATION OF EARNINGS
PER SHARE:" was 2,211,561 USD/shares, unscaled, instead of $2,211,561 thousand.

Ground truth, from the exhibits in the test cassettes:
- Adobe 8-K 0000796343-23-000044 (quarter ended March 3, 2023): 459 (million) shares used to
  compute basic net income per share.
- Accenture 8-K 0001467373-25-000221 (quarter ended November 30, 2025): net income attributable
  to Accenture plc of $2,211,561 thousand.
The Accenture release itself is checked in test_issue_1776.py, which owns its cassette.
Across the 44 earnings exhibits in the cassettes and fixtures (16,981 facts) 16 facts change, ten
at Adobe and six at Accenture.
"""
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, RowType, _classify_row_type

pytestmark = pytest.mark.fast


@pytest.mark.parametrize("label, row_type", [
    ("Shares used to compute basic net income per share", RowType.SHARES),  # Adobe
    ("Shares used in computing diluted earnings per share", RowType.SHARES),
    ("Weighted average shares used in per share calculation - diluted", RowType.SHARES),
    ("Weighted-average number of common shares used in computing net loss per share", RowType.SHARES),
    ("Denominator for diluted earnings per share", RowType.SHARES),
    ("Net income for diluted earnings per share calculation", RowType.AMOUNT),  # Accenture
    ("Net income used in computing earnings per share", RowType.AMOUNT),
    ("Numerator for diluted earnings per share", RowType.AMOUNT),
    ("Net income available for basic earnings per share", RowType.AMOUNT),
    ("Net (loss) income attributable to common stockholders for diluted EPS", RowType.AMOUNT),
    ("Weighted average shares for diluted EPS", RowType.SHARES),
    ("Weighted average number of ADSs used in computing basic earnings per ADS", RowType.SHARES),
    ("ADSs used to compute earnings per American Depositary Share", RowType.SHARES),
    ("Effect of dilutive securities used in computing earnings per share", RowType.SHARES),
    # Per-share figures, and other uses of the same words
    ("Net cash provided by (used in) operating activities per share", RowType.PER_SHARE),
    ("Net cash used in operating activities per share", RowType.PER_SHARE),
    ("Net income per share for diluted EPS", RowType.PER_SHARE),
    ("Diluted earnings per share", RowType.PER_SHARE),
    ("Net income per share based on weighted average shares outstanding", RowType.PER_SHARE),
    ("Net income per share used in calculation", RowType.PER_SHARE),
    ("Earnings per share for the year", RowType.PER_SHARE),
    ("Cash provided by operations per share", RowType.PER_SHARE),
    ("Cash used in investing activities", RowType.AMOUNT),
    # The denominator of a loss ratio: $286,951 thousand in Palomar's 8-K 0001193125-26-332846
    ("Denominator: Net earned premiums", RowType.AMOUNT),
])
def test_an_input_of_a_per_share_figure_is_not_one(label, row_type):
    assert _classify_row_type(label) == row_type


@pytest.mark.parametrize("label, heading, row_type", [
    ("Net income attributable to Accenture plc", "CALCULATION OF EARNINGS PER SHARE:", RowType.AMOUNT),
    ("Net (loss) income", "CALCULATION OF EARNINGS PER SHARE:", RowType.AMOUNT),
    ("Net income", "Earnings per share calculation:", RowType.AMOUNT),
    ("Basic", "CALCULATION OF EARNINGS PER SHARE:", RowType.PER_SHARE),
    ("Diluted", "Earnings per share calculation:", RowType.PER_SHARE),
    ("Net income", "Earnings per share:", RowType.PER_SHARE),  # a per-share figure by its heading
    ("Basic", "Shares used in computing earnings per share:", RowType.SHARES),
    ("Denominator", "Diluted earnings per share:", RowType.SHARES),
])
def test_income_under_the_working_of_a_per_share_figure(label, heading, row_type):
    assert _classify_row_type(label, heading) == row_type


def test_long_labels_are_classified_quickly():
    import time

    started = time.perf_counter()
    _classify_row_type("used in " * 20_000, "calculation " * 20_000)
    for phrase in ("used in per ", "for basic per ", "calculation per share "):  # at the length cap
        _classify_row_type((phrase * 20)[:200], (phrase * 20)[:200])
    assert time.perf_counter() - started < 1


def test_units_and_scale_of_the_facts():
    html = """<html><body><p>CONSOLIDATED STATEMENTS OF INCOME</p><p>(In thousands, except per share amounts)</p><table>
    <tr><td></td><td>Three Months Ended November 30, 2025</td><td>Three Months Ended November 30, 2024</td></tr>
    <tr><td>Net income</td><td>2,241,896</td><td>2,316,173</td></tr>
    <tr><td>CALCULATION OF EARNINGS PER SHARE:</td><td></td><td></td></tr>
    <tr><td>Net income attributable to Accenture plc</td><td>2,211,561</td><td>2,278,894</td></tr>
    <tr><td>Diluted earnings per share</td><td>3.54</td><td>3.59</td></tr>
    <tr><td>Shares used to compute diluted earnings per share</td><td>626,043</td><td>635,942</td></tr></table></body></html>"""
    facts = EarningsRelease(SimpleNamespace(content=html, document="ex99.htm"), "0831").to_facts_dataframe()
    first = facts[facts.fiscal_year == 2026].set_index("label")[["numeric_value", "unit"]]
    assert first.loc["Net income attributable to Accenture plc"].tolist() == [2_211_561_000, "USD"]
    assert first.loc["Diluted earnings per share"].tolist() == [3.54, "USD/shares"]
    assert first.loc["Shares used to compute diluted earnings per share", "unit"] == "shares"
