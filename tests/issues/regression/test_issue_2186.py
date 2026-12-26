"""The second row under a rowspan="2" label was dropped from an earnings table with its numbers.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2186

_body_cells read each <tr> on its own, so the row under a label with a rowspan had figures and no
label, and a row with no label is not kept as data. The label now covers the rows its cell
spans: such a row takes it, with its cells placed after the cells that span down.

Only that is followed. A row with a label of its own is read as it stands, and a figure has to
sit in a value column of the label's own row: Coca-Cola's proxy prints a weighting ("30%") on the
second row of a spanning label, to the left of it, and that is not a value of the measure.

What real filings do: none of the 74 earnings exhibits in the test cassettes and none of the
earnings fixtures spans a label over two rows of figures. The pay tables of the committed proxy
statements do, a name over one row per year, so the same name labels each row. Amazon's 2026
proxy statement (fixture tests/fixtures/html/proxy_7bl1) is used for that shape.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, _extract_clean_dataframe, _value_columns, parse_html

pytestmark = pytest.mark.fast

PROXIES = Path(__file__).parents[2] / "fixtures" / "html" / "proxy_7bl1"
HEADER = "<tr><td>Quarters Ended December 31,</td><td>2024</td><td>2023</td></tr>"
AROUND = ("<tr><td>Revenues</td><td>6,388</td><td>6,406</td></tr>{}"
          "<tr><td>Operating income</td><td>2,843</td><td>2,896</td></tr>")


def _release(rows, header=HEADER):
    html = (f"<html><body><p>CONSOLIDATED STATEMENTS OF INCOME</p><p>(In millions)</p>"
            f"<table>{header}{AROUND.format(rows)}</table></body></html>")
    return EarningsRelease(SimpleNamespace(content=html, document="ex99.htm"), "1231")


def _rows(rows, header=HEADER):
    df = _release(rows, header).tables[0].dataframe
    return [(label, [None if v != v else v for v in values]) for label, values in zip(df.index, df.values.tolist(), strict=True)]


FIRST, LAST = ("Revenues", [6388, 6406]), ("Operating income", [2843, 2896])


@pytest.mark.parametrize("rows, expected", [
    ("""<tr><td rowspan="2">Cost of sales</td><td>3,000</td><td>2,950</td></tr>
        <tr><td>2,900</td><td>2,800</td></tr>""", [[3000, 2950], [2900, 2800]]),
    ("""<tr><td rowspan="3">Cost of sales</td><td>3,000</td><td>2,950</td></tr>
        <tr><td>2,900</td><td>2,800</td></tr><tr><td>100</td><td>150</td></tr>""",
     [[3000, 2950], [2900, 2800], [100, 150]]),
    # A blank cell before the label spans down too
    ("""<tr><td rowspan="2"></td><td rowspan="2">Cost of sales</td><td>3,000</td><td>2,950</td></tr>
        <tr><td>2,900</td><td>2,800</td></tr>""", [[3000, 2950], [2900, 2800]]),
])
def test_the_rows_a_label_spans_keep_its_label_and_their_numbers(rows, expected):
    assert _rows(rows) == [FIRST, *(("Cost of sales", values) for values in expected), LAST]


@pytest.mark.parametrize("rows, expected", [
    # A year that starts to span on the second row
    ("""<tr><td rowspan="3">Smith</td><td>2025</td><td>100</td><td>5,000</td></tr>
        <tr><td rowspan="2">2024</td><td>90</td><td>4,500</td></tr>
        <tr><td>80</td><td>4,000</td></tr>""",
     [[2025, 100, 5000], [2024, 90, 4500], [None, 80, 4000]]),
    # A year whose span ends before the label's
    ("""<tr><td rowspan="3">Smith</td><td rowspan="2">2025</td><td>100</td><td>5,000</td></tr>
        <tr><td>90</td><td>4,500</td></tr>
        <tr><td>2024</td><td>80</td><td>4,000</td></tr>""",
     [[2025, 100, 5000], [None, 90, 4500], [2024, 80, 4000]]),
])
def test_another_cell_that_spans_keeps_the_figures_in_their_columns(rows, expected):
    table = parse_html("<html><body><table><thead><tr><th>Name</th><th>Year</th><th>Shares</th><th>Value</th></tr></thead>"
                       f"{rows}</table></body></html>").tables[0]
    df = _extract_clean_dataframe(table)
    assert set(df.index) == {"Smith"}
    assert [[None if v is None or v != v else v for v in row] for row in df.values.tolist()] == expected


def test_a_sub_item_that_spans_labels_its_own_second_row():
    table = parse_html("""<html><body><table>
    <tr><td rowspan="3">Segment A</td><td>Other</td><td>10</td><td>9</td></tr>
    <tr><td rowspan="2">Revenue</td><td>5</td><td>4</td></tr>
    <tr><td>6</td><td>7</td></tr></table></body></html>""").tables[0]
    assert list(_extract_clean_dataframe(table).index) == ["Segment A", "Revenue", "Revenue"]


def test_a_footnote_row_under_a_spanning_label_is_not_a_value_row():
    # GH #2185: "(1)" reads as -1. The footnote row uses up one of the rows the label spans
    rows = """<tr><td rowspan="3">Cost of sales</td><td>3,000</td><td>2,950</td></tr>
        <tr><td>(1)</td><td>Includes restructuring charges</td></tr>
        <tr><td>2,900</td><td>2,800</td></tr>"""
    assert _rows(rows) == [FIRST, ("Cost of sales", [3000, 2950]), ("Cost of sales", [2900, 2800]), LAST]


def test_the_second_row_reaches_the_facts_with_its_period():
    facts = _release("""<tr><td rowspan="2">Cost of sales</td><td>3,000</td><td>2,950</td></tr>
                        <tr><td>2,900</td><td>2,800</td></tr>""").to_facts_dataframe()
    second = facts[facts.numeric_value.isin([2_900e6, 2_800e6])]
    assert list(second.label) == ["Cost of sales", "Cost of sales"]
    assert [(str(e), p) for e, p in zip(second.period_end, second.fiscal_period, strict=True)] == [
        ("2024-12-31", "Q4"), ("2023-12-31", "Q4")]
    assert len(facts) == 8


def test_the_values_of_a_spanned_row_count_where_they_are_placed():
    """Both header paths read positions from _body_cells (GH #2162)."""
    table = parse_html("""<html><body><table>
    <tr><td rowspan="2">Revenues</td><td colspan="2">6,388</td><td>6,406</td></tr>
    <tr><td></td><td>6,000</td><td>6,100</td></tr></table></body></html>""").tables[0]
    assert _value_columns(table.rows) == frozenset({1, 2, 3})


@pytest.mark.parametrize("rows, kept", [
    # A sub-item has a label of its own
    ("""<tr><td rowspan="2">Cost of sales</td><td>3,000</td><td>2,950</td></tr>
        <tr><td>Other</td><td>2,900</td><td>2,800</td></tr>""", ["Cost of sales", "Other"]),
    # The parser does not keep an empty <tr>, so the span reaches a row that is not under it
    ("""<tr><td rowspan="2">Cost of sales</td><td>3,000</td><td>2,950</td></tr><tr></tr>
        <tr><td>12</td><td>14</td><td>16</td></tr>""", ["Cost of sales"]),
    # The span has ended
    ("""<tr><td rowspan="2">Cost of sales</td><td>3,000</td><td>2,950</td></tr>
        <tr><td>2,900</td><td>2,800</td></tr><tr><td>7</td><td>8</td></tr>""", ["Cost of sales", "Cost of sales"]),
    # No rowspan: a row with no label is still not data
    ("<tr><td>7</td><td>8</td><td>9</td></tr>", []),
])
def test_other_rows_are_read_as_before(rows, kept):
    assert [label for label, _values in _rows(rows)] == ["Revenues", *kept, "Operating income"]


def test_a_spanning_stub_over_header_rows_is_not_a_data_row():
    header = """<tr><td rowspan="2">(In millions)</td><td colspan="2">Three Months Ended December 31,</td></tr>
                <tr><td>2024</td><td>2023</td></tr>"""
    assert _rows("", header) == [FIRST, LAST]


def _proxy_table(name, row_label):
    tables = parse_html(next(PROXIES.glob(f"{name}*.htm")).read_text(encoding="utf-8")).tables
    frames = (_extract_clean_dataframe(t) for t in tables if any((c.rowspan or 1) > 1 for r in t.rows for c in r.cells))
    return next(df for df in frames if any(" ".join(str(i).split()).startswith(row_label) for i in df.index))


def test_amazon_pay_table_keeps_every_year_under_a_name():
    df = _proxy_table("amzn", "Andrew R. Jassy President")
    jassy = df[[" ".join(str(i).split()).startswith("Andrew R. Jassy") for i in df.index]]
    # Summary Compensation Table of DEF 14A 0001104659-26-041026. Only the 2025 row was kept.
    assert jassy.iloc[:, 0].tolist() == [2025, 2024, 2023]
    assert jassy.iloc[:, -1].tolist() == [2_069_861, 1_596_889, 1_357_764]


def test_a_weighting_left_of_the_label_is_not_a_value_of_it():
    df = _proxy_table("ko", "Compound Annual Growth")
    assert df.shape == (5, 4)
    assert df.iloc[0].tolist()[:3] == [3.0, 5.0, 7.0]
