"""Earnings release facts typed a row's unit from its label alone.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2079

_classify_row_type() reads only the label, and 'margin' is a percentage pattern, so Apple's and
Microsoft's "Gross margin" dollar lines were left unscaled with unit 'pure' (45,043 for $45,043
million). The other way round, Nike's "% of revenues" matched no pattern and was scaled as
dollars: 32.4% became 32,400,000 USD.

The row's own cells now correct the label. Every period value printed with a "%" and none with
a currency symbol makes the row a percentage; no "%" or "$" anywhere and a thousands separator
("45,043") makes a percentage-labelled row an amount. Change columns ("% Change") are left out,
since they carry a "%" on every row. Anything else keeps the label's type: NVIDIA's bare "73.5"
gross margin stays a percentage, and FedEx's "$26.44" package yield stays unscaled.

Ground truth: each release's EX-99.1, committed verbatim under tests/fixtures/html_gz (accessions
and SHA-256 in that README): Microsoft 0000950170-24-087835, Apple 0000320193-25-000007, Nike
0000320187-24-000069, Costco 0000909832-25-000012. Across 19 releases (12,554 facts), 129 values
change and nothing else does: the four gross-margin facts are scaled and 125 percentages are no
longer scaled as amounts.
"""
import gzip
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, RowType, _row_marks, _row_type_from_cells

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


def _facts(ticker, year):
    path = next((FIXTURES / ticker / year).glob("*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    return EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3])).to_facts_dataframe()


@pytest.fixture(scope="module")
def facts():
    return {"msft": _facts("msft", "8k_2024"), "aapl": _facts("aapl", "8k_2025"),
            "nke": _facts("nke", "8k_2025"), "cost": _facts("cost", "8k_2025")}


def _rows(facts, label, period_end=None):
    rows = facts[facts["label"] == label]
    if period_end is not None:
        rows = rows[rows["period_end"] == period_end]
    return rows


@pytest.mark.parametrize("ticker, period_end, values", [
    # Microsoft: three months and fiscal year ended June 30, 2024, $ in millions
    ("msft", date(2024, 6, 30), [45_043_000_000, 171_008_000_000]),
    # Apple: three months ended December 28, 2024, $ in millions
    ("aapl", date(2024, 12, 28), [58_275_000_000]),
])
def test_gross_margin_dollar_line_is_scaled(facts, ticker, period_end, values):
    rows = _rows(facts[ticker], "Gross margin", period_end)
    assert sorted(rows["numeric_value"]) == values
    assert set(rows["unit"]) == {"USD"}


def test_percent_of_revenues_is_not_scaled(facts):
    # Nike: selling and administrative expense, 32.4% of revenues for the quarter ended 11/30/2024
    rows = _rows(facts["nke"], "% of revenues", date(2024, 11, 30))
    assert sorted(rows["numeric_value"]) == [32.4, 33.6]       # three and six months
    assert set(rows["unit"]) == {"pure"}


def test_comparable_sales_percentages_are_not_scaled(facts):
    # Costco: total company comparable sales, 6.8% for the 12 weeks
    rows = _rows(facts["cost"], "Total Company")
    assert rows["numeric_value"].iloc[0] == 6.8
    assert set(rows["unit"]) == {"pure"}


def test_amount_rows_with_a_percent_change_column_stay_amounts(facts):
    # Nike's revenues sit beside a "% Change" column; that "%" does not make the row a percentage
    rows = _rows(facts["nke"], "Revenues", date(2024, 11, 30))
    assert sorted(rows["numeric_value"]) == [12_354_000_000, 23_943_000_000]
    assert set(rows["unit"]) == {"USD"}


@pytest.mark.parametrize("cells, marks", [
    (["32.4%", "31.0%"], "percent"),
    (["(1.4)%", "4.3%"], "percent"),
    (["45,043", "39,394"], "amount"),
    (["$3,152", "$676", "21.4"], None),     # Caterpillar: amounts and a rate in one row
    (["$26.44", "$25.20"], None),           # FedEx: a dollar yield per package
    (["73.5", "75.0"], None),               # NVIDIA: a bare percentage
    (["12,354", "8%"], None),
    (["n/m", "—"], None),
    ([], None),
])
def test_row_marks(cells, marks):
    assert _row_marks(cells) == marks


@pytest.mark.parametrize("row_type, marks, expected", [
    (RowType.AMOUNT, "percent", RowType.PERCENTAGE),
    (RowType.PER_SHARE, "percent", RowType.PERCENTAGE),   # "Percentage change ... Core EPS" 17%
    (RowType.PERCENTAGE, "amount", RowType.AMOUNT),
    (RowType.SHARES, "amount", RowType.SHARES),           # share counts print separators too
    (RowType.PERCENTAGE, None, RowType.PERCENTAGE),
])
def test_row_type_from_cells(row_type, marks, expected):
    assert _row_type_from_cells(row_type, marks) is expected
