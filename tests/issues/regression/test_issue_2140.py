"""
Regression test for GitHub Issue #2140: the fast table renderer joined columns
that each hold a figure.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2140

``FastTableRenderer._merge_related_columns`` decides merges pair by pair and then
applies them as a chain, so (6, 7), (7, 8), (8, 9) and (9, 10) fold columns 6 to
10 into one cell. The last rule in ``_should_merge_columns`` merges a pair when
the left column is mostly empty, and each pair passed it on its own: a "%"
spacer column sits between every two figures, so no single pair ever had a row
with content on both sides. The chained group did, and the text ran three
figures together with one space between them.

Ground truth: Freeport-McMoRan's FY2024 10-K (accession 0000831259-25-000006,
fixture tests/fixtures/html/fcx/10k/fcx-10-k-2025-02-14.html), "Estimated
Recoverable Mineral Reserves at Net Equity Basis": reserves as of December 31,
2023 are 14.1 billion lbs of Grasberg copper, 11.6 million ozs of Grasberg gold
and 0.17 billion lbs of Morenci molybdenum. Before the fix they rendered as one
cell, "14.1 11.6 0.17", and the percentage row as "(6) % (6) % (29)%".
"""
from pathlib import Path

import pytest

from edgar.documents import parse_html
from edgar.documents.renderers.fast_table import FastTableRenderer

pytestmark = pytest.mark.fast

FCX_10K = Path(__file__).resolve().parents[2] / "fixtures" / "html" / "fcx" / "10k" / "fcx-10-k-2025-02-14.html"

# The FCX net-equity table as the renderer receives it, header rows included
# (the merge rules count them). Each figure column is followed by a "%" column
# that is empty except on the percentage row.
FCX_ROWS = [
    ["", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""],
    ["", "Estimated Recoverable Mineral Reserves at Net Equity Basis", "", "", "", "", "", "", "", "", "", "", "", "", "", ""],
    ["", "Copper (billion lbs.)", "", "", "", "", "", "", "Gold (million ozs.)", "", "Molybdenum (billion lbs.)", "", "", "", "", ""],
    ["", "Morenci", "", "Cerro Verde", "", "", "Grasberg minerals district", "", "Grasberg minerals district", "", "Morenci", "", "", "Cerro Verde", "", ""],
    ["", "(72%)", "", "(55.08%)d", "", "", "(48.76%)", "", "(48.76%)", "", "(72%)", "", "", "(55.08%)d", "", ""],
    ["Mineral reserves as of December 31, 2023a", "9.1", "", "14.5", "", "", "14.1", "", "11.6", "", "0.17", "", "", "0.36", "", ""],
    ["Production", "(0.5)", "", "(0.5)", "", "", "(0.9)", "", "(0.9)", "", "—", "", "b", "(0.01)", "", ""],
    ["Adjustmentsc", "(0.6)", "", "—", "", "b,e", "(0.1)", "", "0.2", "", "(0.04)", "", "", "0.01", "", "e"],
    ["Mineral reserves as of December 31, 2024a", "8.0", "", "13.9", "", "", "13.2", "", "10.9", "", "0.12", "", "", "0.36", "", ""],
    ["Year-over-year percentage change", "(12)", "%", "(4)", "%", "", "(6)", "%", "(6)", "%", "(29)", "%", "", "—", "%", ""],
]


def test_chained_merge_keeps_each_figure_in_its_own_column():
    _, rows = FastTableRenderer()._merge_related_columns([""] * 16, [row[:] for row in FCX_ROWS])

    assert rows[5] == ["Mineral reserves as of December 31, 2023a", "9.1", "14.5", "", "14.1", "11.6", "0.17", "", "0.36", ""]
    # The "%" columns still join the figure on their left, without a space.
    assert rows[9] == ["Year-over-year percentage change", "(12)%", "(4)%", "", "(6)%", "(6)%", "(29)%", "", "—%", ""]
    # Footnote markers keep their own column rather than joining a figure.
    assert rows[6][7] == "b" and rows[7][3] == "b,e"


def test_fcx_reserves_render_as_separate_figures():
    text = parse_html(FCX_10K.read_text()).text()

    assert "14.1 11.6" not in text
    assert "(6) % (6) %" not in text
    line = next(line for line in text.splitlines()
                if line.strip().startswith("Mineral reserves as of December 31, 2023a") and " 14.1 " in line)
    assert line.split()[-6:] == ["9.1", "14.5", "14.1", "11.6", "0.17", "0.36"]


def test_empty_left_column_still_merges_when_nothing_collides():
    # The rule's own case: a left column that is empty wherever the right one has
    # content is a split cell, and it still folds into one column.
    rows = [
        ["Revenue", "", "100"],
        ["Cost", "", "60"],
        ["Margin", "", "40"],
    ]
    _, merged = FastTableRenderer()._merge_related_columns(["", "", ""], rows)

    assert merged == [["Revenue", "100"], ["Cost", "60"], ["Margin", "40"]]
