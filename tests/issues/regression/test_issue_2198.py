"""A footnote mark printed with a figure changed the figure in an earnings table.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2198

_parse_numeric took every bracket out of a cell before reading it, so "1,704,861(2)" became
17,048,612, and negative because the cell ends in a bracket. A raised digit did the same:
6,388 with a superscript 1 was 63,881. With a space, "6,388 (1)" was not a number at all and
the fact was dropped. Only a single raised letter was taken off (GH #1824).

Ground truth, all in committed fixtures:
- Amazon DEF 14A 0001104659-26-041026: Jeffrey P. Bezos holds 950,434,581 shares, footnote (1),
  read as -9,504,345,811. Andrew R. Jassy's other compensation is 1,704,861, footnote (2).
- JPMorgan's comprehensive income note: a balance of $(2,342), footnote (a), was dropped.

None of the earnings exhibits in the repo prints a mark in the same cell as a figure. The
tables above are read with the same code, and the synthetic releases below cover the facts.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, _extract_clean_dataframe, _is_numeric_or_currency, _parse_numeric, parse_html

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures"


@pytest.mark.parametrize("text, value", [
    ("1,704,861(2)", 1_704_861),
    ("6,388 (1)", 6388),
    ("$6,388(1)(2)", 6388),
    ("$ 6,388 (a)", 6388),
    ("(119)(2)", -119),
    ("$(2,342)(a)", -2342),
    ("12.5% (3)", 12.5),
    ("(12.5%) (3)", -12.5),
    ("519(1)", 519),
    ("6,388(1,2)", 6388),
    ("6,388 (a, b)", 6388),
    # No mark: as before
    ("(2)", -2), ("(119)", -119), ("(1,234", -1234), ("6,388*", 6388), ("$6,388", 6388),
])
def test_a_mark_after_a_figure_is_not_part_of_it(text, value):
    assert _parse_numeric(text) == value
    assert _is_numeric_or_currency(text)


@pytest.mark.parametrize("text", ["457(c)", "31(b)", "10.72(a)", "415(a)(6)", "N/A (1)", "3-5 (1)", "1,234 (567)", "Note 1 (a)", "2025 (1)", "10.72(a, b)"])
def test_references_and_text_are_not_figures(text):
    assert _parse_numeric(text) == text


@pytest.mark.parametrize("text", ["1" + " " * 200_000 + "(1)x)", "1" * 200_000 + "(1)", "1" + " (1)" * 50_000, "1(1" + ",1" * 100_000])
def test_long_cells_are_read_in_linear_time(text):
    import time

    started = time.perf_counter()
    _parse_numeric(text)
    assert time.perf_counter() - started < 1


def _revenue(cell):
    html = f"""<html><body><p>CONSOLIDATED STATEMENTS OF INCOME</p><p>(In millions)</p><table>
    <tr><td></td><td>Three Months Ended December 31, 2024</td><td>Three Months Ended December 31, 2023</td></tr>
    <tr><td>Revenue</td><td>{cell}</td><td>6,406</td></tr>
    <tr><td>Net income</td><td>2,017</td><td>2,039</td></tr></table></body></html>"""
    facts = EarningsRelease(SimpleNamespace(content=html, document="ex99.htm"), "1231").to_facts_dataframe()
    return facts[facts.label == "Revenue"].numeric_value.tolist()


@pytest.mark.parametrize("cell", [
    "6,388<sup>1</sup>", "6,388<sup>(1)</sup>", "6,388<sup>1, 2</sup>", "6,388 <sup>(a)</sup>", "6,388<sup>a</sup>",
    "6,388<span style='vertical-align:super'>1</span>", "6,388<font style='position:relative;top:-3pt'>(1)</font>",
    "6,388(1)", "6,388 (1)",
])
def test_the_fact_of_a_footnoted_figure(cell):
    assert _revenue(cell) == [6_388e6, 6_406e6]


def test_a_raised_mark_after_a_negative():
    assert _revenue("(119)<sup>(2)</sup>") == [-119e6, 6_406e6]


def test_a_year_heading_keeps_its_marker():
    html = """<html><body><table><tr><td></td><td>2024<sup>(1)</sup></td><td>2023</td></tr>
    <tr><td>Revenue</td><td>6,388</td><td>6,406</td></tr><tr><td>Net income</td><td>10</td><td>20</td></tr></table></body></html>"""
    table = EarningsRelease(SimpleNamespace(content=html, document="x.htm"), "1231").tables[0]
    assert [str(c) for c in table.dataframe.columns] == ["2024(1)", "2023"]


TWO_ROWS = ("<tr><td>Revenue</td><td>6,388</td><td>6,406</td></tr>"
            "<tr><td>Net income</td><td>2,017</td><td>2,039</td></tr>")


def _table(header, rows):
    html = f"""<html><body><p>CONSOLIDATED STATEMENTS OF INCOME</p><p>(In millions)</p><table>{header}{rows}
    </table></body></html>"""
    return EarningsRelease(SimpleNamespace(content=html, document="x.htm"), "1231")


def test_a_raised_letter_on_a_year_heading_leaves_the_period():
    header = ("<tr><td></td><td colspan='2'>Three Months Ended December 31,</td></tr>"
              "<tr><td></td><td>2024<sup>a</sup></td><td>2023</td></tr>")
    facts = _table(header, TWO_ROWS).to_facts_dataframe()
    assert [str(d) for d in facts[facts.label == "Revenue"].period_end] == ["2024-12-31", "2023-12-31"]


def test_a_maturity_year_with_a_note_stays_a_row_label():
    rows = "".join(f"<tr><td>{year} ({i})</td><td>{i}00</td></tr>" for i, year in enumerate((2025, 2026, 2027), 1))
    df = _table("<tr><td></td><td>December 31, 2024</td></tr>", rows).tables[0].dataframe
    assert list(df.index) == ["2025 (1)", "2026 (2)", "2027 (3)"]
    assert df.iloc[:, 0].tolist() == [100, 200, 300]


def test_a_raised_ordinal_is_not_a_mark():
    header = "<tr><td></td><td>31<sup>st</sup></td><td>2023</td></tr>"
    df = _table(header, TWO_ROWS).tables[0].dataframe
    assert [str(c) for c in df.columns] == ["31st", "2023"]


def test_amazon_and_jpmorgan_figures():
    html = next((FIXTURES / "html" / "proxy_7bl1").glob("amzn*.htm")).read_text(encoding="utf-8")
    # A list, not a dict by label: Jassy's name labels one row per year (GH #2186)
    rows = [row for t in parse_html(html).tables for df in [_extract_clean_dataframe(t)]
            for label, row in zip(df.index, df.values.tolist(), strict=True)
            if "Bezos" in str(label) or "Jassy" in str(label)]
    figures = {v for row in rows for v in row if isinstance(v, float)}
    assert 950_434_581 in figures
    assert 1_704_861 in figures
    path = next(FIXTURES.rglob("jpm-ComprehensiveIncomeNoteTextBlock.html"))
    figures = [v for t in parse_html(path.read_text(encoding="utf-8")).tables for row in _extract_clean_dataframe(t).values.tolist() for v in row]
    assert -2342 in figures
