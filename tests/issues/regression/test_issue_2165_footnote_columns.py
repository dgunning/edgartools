"""A trailing cell of footnote markers was read as one more value column in earnings release facts.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2165

Caterpillar's statements put footnote markers ("1", "1,5") in a cell of their own after the last
segment column. EarningsRelease.to_facts_dataframe() read that cell as a fifth value column and
scaled each marker like the amounts beside it, so "Revenues of Financial Products" carried a fact
of 1,000,000 and "Profit of consolidated and affiliated companies" one of 15,000,000 from "1,5":
88 facts across Caterpillar's statement tables.

Deere's supplemental statements have the same kind of column. There the marker cell, which sits
under no header, also kept the values from lining up with their headers by position, so they were
read left to right: "Impairments and other adjustments", (32) under Financial Services 2025 and
Consolidated 2025, came back as Equipment Operations 2025 and 2024, and footnote 17 became a 2025
value of "Capital returned to Equipment Operations".

A trailing column counts as footnote markers when it is the right-most value column, no header
cell is over it, every cell holds only markers, and fewer than half of the rows have one. A
number in parentheses is not a marker, since "(2)" in a value column is a negative amount.

The same marker cell, under no header, is why Caterpillar's segment header row went unused: the
values could not line up with it by position, so the columns came back as Col_0 to Col_4. With the
marker column skipped they take the segment names (Consolidated, Machinery, Energy &
Transportation, Financial Products, Consolidating Adjustments). Labels keep the line breaks of
their header cells ("Financial\\n\\n\\nProducts"), as every column label does.

Ground truth: Caterpillar's earnings 8-K 0000018230-25-000004 (fourth quarter of 2024) and Deere's
0001558370-25-000892 (quarter ended January 26, 2025), EX-99.1 committed verbatim under
tests/fixtures/html_gz/cat and de. Across the other earnings fixtures no fact changes.
"""
import gzip
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from edgar.documents import parse_html
from edgar.earnings import EarningsRelease, _extract_clean_dataframe

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


def _release(ticker, fiscal_year_end):
    path = next((FIXTURES / ticker / "8k_2025").glob("*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    return EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]), fiscal_year_end)


@pytest.fixture(scope="module")
def caterpillar_facts():
    return _release("cat", "1231").to_facts_dataframe()


@pytest.fixture(scope="module")
def deere_facts():
    return _release("de", "1102").to_facts_dataframe()


def test_caterpillar_footnote_markers_are_not_facts(caterpillar_facts):
    revenues = caterpillar_facts[caterpillar_facts.label == "Revenues of Financial Products"]
    # 883 is the fourth-quarter 2024 consolidated figure; the "1" after the last column was 1,000,000
    assert 883_000_000 in set(revenues.numeric_value)
    assert 1_000_000 not in set(revenues.numeric_value)

    profit = caterpillar_facts[caterpillar_facts.label == "Profit of consolidated and affiliated companies"]
    assert 10_788_000_000 in set(profit.numeric_value)
    assert 15_000_000 not in set(profit.numeric_value)


def test_caterpillar_statement_tables_have_four_value_columns(caterpillar_facts):
    # Consolidated, Machinery Energy & Transportation, Financial Products, Consolidating Adjustments
    revenues = caterpillar_facts[(caterpillar_facts.label == "Revenues of Financial Products")
                                 & caterpillar_facts.period_type.isna()]
    # The whole row in each of the four tables; Machinery, Energy & Transportation is a dash. The
    # marker was a fifth value of 1,000,000 at the end of each
    values = [None if pd.isna(v) else v for v in revenues.numeric_value]
    assert values == [
        883_000_000, None, 1_062_000_000, -179_000_000,    # fourth quarter 2024
        833_000_000, None, 1_020_000_000, -187_000_000,    # fourth quarter 2023
        3_446_000_000, None, 4_212_000_000, -766_000_000,  # full year 2024
        3_191_000_000, None, 3_927_000_000, -736_000_000,  # full year 2023
    ]


@pytest.fixture(scope="module")
def deere_supplemental_cash_flow():
    release = _release("de", "1102")
    return next(t.dataframe for t in release.tables
                if "Capital returned to Equipment Operations" in t.dataframe.index)


def test_deere_supplemental_values_line_up_with_their_headers(deere_supplemental_cash_flow):
    # Columns: Equipment Operations, Financial Services, Eliminations, Consolidated; 2025 and 2024
    # under each. The supplemental statements take no period from the caption (GH #2082), so the
    # values are checked by column position. The marker column pushed them to the left.
    table = deere_supplemental_cash_flow
    assert list(table.columns) == ["2025", "2024"] * 4

    def row(label):
        return [None if pd.isna(v) else float(v) for v in table.loc[label]]

    # (32) under Financial Services 2025 and Consolidated 2025
    assert row("Impairments and other adjustments") == [None, None, -32.0, None, None, None, -32.0, None]
    # (10) under Financial Services 2024, 10 under Eliminations 2024
    assert row("Capital returned to Equipment Operations") == [None, None, None, -10.0, None, 10.0, None, None]


def test_deere_footnote_17_is_not_a_value(deere_facts):
    rows = deere_facts[deere_facts.label == "Capital returned to Equipment Operations"]
    assert 17_000_000 not in set(rows.numeric_value)


def test_a_negative_amount_in_parentheses_is_not_a_marker():
    from edgar.earnings import _MARKER_CELL
    assert _MARKER_CELL.match("1")
    assert _MARKER_CELL.match("1,5")
    assert _MARKER_CELL.match("2, 3, 4")
    assert not _MARKER_CELL.match("(2)")
    assert not _MARKER_CELL.match("2024")
    assert not _MARKER_CELL.match("1.5")


def test_caterpillar_columns_take_the_segment_names():
    path = next((FIXTURES / "cat" / "8k_2025").glob("*.htm.gz"))
    document = parse_html(gzip.decompress(path.read_bytes()).decode("utf-8"))
    # "Supplemental Data for Results of Operations, For the Three Months Ended December 31, 2024"
    # the first table with a segment header row; the earlier ones have period columns
    table = next(t for t in document.tables
                 if any("Consolidating" in c.content for h in t.headers or [] for c in h)
                 and any("Revenues of Financial Products" in c.content for r in t.rows for c in r.cells))
    df = _extract_clean_dataframe(table)
    df.columns = [" ".join(c.split()) for c in df.columns]
    assert list(df.columns) == ["Consolidated", "Machinery, Energy & Transportation",
                                "Financial Products", "Consolidating Adjustments"]
    revenues = df.loc["Revenues of Financial Products"]
    assert revenues["Consolidated"] == 883.0
    assert revenues["Financial Products"] == 1062.0
    assert revenues["Consolidating Adjustments"] == -179.0
