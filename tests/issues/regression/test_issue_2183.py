"""Stacked quarter and full-year blocks shared "2024 | 2023" columns with no period (GH #2183).

GitHub Issue: https://github.com/dgunning/edgartools/issues/2183

J&J's sales tables print a fourth-quarter block over a full-year block. "Q4" and "Full Year" are in
the label column, so the columns were just "2024" and "2023", and to_facts_dataframe() gave
Worldwide sales of $22,520M and $88,821M with nothing to tell the quarter from the year. "% Change"
is centred over the middle two of the four percent columns, so "Reported" and "Adjusted
Operational" were read as amounts: 5.3% became $5,300,000.

Ground truth: J&J's earnings 8-K 0000200406-25-000007 (fourth quarter of 2024), EX-99.1 committed
verbatim under tests/fixtures/html_gz/jnj.
"""
import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


@pytest.fixture(scope="module")
def jnj():
    path = next((FIXTURES / "jnj").glob("8k_*/*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    return EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]), "1231")


def _sales(facts, label):
    rows = facts[(facts.label == label) & (facts.source_statement == "unknown")]
    return {(r.fiscal_year, r.fiscal_period, r.numeric_value) for r in rows.itertuples()}


@pytest.mark.parametrize("label, q4_2024, q4_2023, fy_2024, fy_2023", [
    ("Worldwide", 22_520, 21_395, 88_821, 85_159),
    ("U.S.", 13_204, 12_009, 50_302, 46_444),
    ("International", 9_316, 9_386, 38_519, 38_715),
    ("Innovative Medicine", 14_332, 13_722, 56_964, 54_759),
    ("MedTech", 8_188, 7_673, 31_857, 30_400),
])
def test_each_block_has_its_own_period_and_no_percentages(jnj, label, q4_2024, q4_2023, fy_2024, fy_2023):
    """The exact set, so a percent change read as an amount fails too."""
    assert _sales(jnj.to_facts_dataframe(), label) == {
        (2024, "Q4", q4_2024 * 1_000_000), (2023, "Q4", q4_2023 * 1_000_000),
        (2024, "FY", fy_2024 * 1_000_000), (2023, "FY", fy_2023 * 1_000_000)}


def test_the_percent_columns_keep_their_values_in_the_table(jnj):
    table = next(t for t in jnj.financial_tables if "U.S." in t.dataframe.index)
    assert list(table.dataframe.columns[:3]) == ["2024", "2023", "% Change - Reported"]
    assert list(table.dataframe.loc["Worldwide", "% Change - Reported"]) == [5.3, 4.3]


# Synthetic tables from here on: layouts close to J&J's that must not be read the same way.

def _facts(rows):
    """Rows of (text, colspan) cells or plain text."""
    def td(cell):
        text, span = cell if isinstance(cell, tuple) else (cell, 1)
        return f'<td colspan="{span}">{text}</td>'
    html = "".join("<tr>" + "".join(td(c) for c in row) + "</tr>" for row in rows)
    return EarningsRelease(
        SimpleNamespace(content=f"<html><body><table>{html}</table></body></html>", document="ex99.htm"), "1231"
    ).to_facts_dataframe()


@pytest.mark.parametrize("heading", ["Nine Months", "Nine Months Ended September 30,"])
def test_a_heading_that_is_not_read_ends_the_block_above(heading):
    """The rows under it get no period, rather than the full year's from the block above."""
    years = ["($ in Millions)", "2024", "2023", "% Change"]
    facts = _facts([
        ["Q4", "", "", "% Change"], years,
        ["Product sales", "$1,100", "$1,000", "10.0%"], ["Service sales", "1,300", "1,200", "8.3"],
        ["Full Year", "", "", "% Change"], years,
        ["Product sales", "$4,400", "$4,000", "10.0%"], ["Service sales", "5,200", "4,800", "8.3"],
        [heading, "", "", "% Change"], years,
        ["Product sales", "$3,300", "$3,000", "10.0%"], ["Service sales", "3,900", "3,600", "8.3"],
    ])
    sales = facts[facts.label == "Product sales"]
    periods = dict(zip(sales.numeric_value / 1e6, sales.fiscal_period.fillna("none"), strict=True))
    assert periods == {1100: "Q4", 1000: "Q4", 4400: "FY", 4000: "FY", 3300: "none", 3000: "none"}


def _with_change_heading(heading_row, outer_values):
    return _facts([
        heading_row,
        ["($ in Millions)", "2024", "2023", "Reported", "Operational", "Currency", "Adjusted"],
        ["Product sales", "$1,100", "$1,000", outer_values[0], "9.0", "1.0", outer_values[1]],
        ["Service sales", "1,300", "1,200", outer_values[0], "7.0", "1.3", outer_values[1]],
        ["Total sales", "2,400", "2,200", outer_values[0], "8.0", "1.1", outer_values[1]],
    ])


CENTRED = ["Q4", "", "", "", ("% Change", 2), ""]


@pytest.mark.parametrize("heading_row, outer_values, expected", [
    (CENTRED, ("10.0%", "9.5"), {1100e6, 1000e6}),
    # Not centred on the columns after the years: "Reported" and "Adjusted" may be amounts
    (["Q4", "", "", "", "", ("% Change", 2)], ("10.0%", "9.5"), {1100e6, 1000e6, 10e6, 9e6}),
    # Centred, but the outer columns hold dollars, or show no "%"
    (CENTRED, ("10.0%", "$9.5"), {1100e6, 1000e6, 10e6, 9.5e6}),
    (CENTRED, ("10.0", "9.5"), {1100e6, 1000e6, 10e6, 9.5e6}),
])
def test_a_change_heading_is_stretched_only_over_percent_columns(heading_row, outer_values, expected):
    facts = _with_change_heading(heading_row, outer_values)
    assert set(facts[facts.label == "Product sales"].numeric_value) == expected
