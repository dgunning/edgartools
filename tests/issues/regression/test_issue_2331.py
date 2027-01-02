"""A table that continues the one before it, after a page break, lost its column headers.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2331

Caterpillar prints its reconciliation of the effective tax rate as four tables: the fourth quarter
of 2024, of 2023, and the full years 2024 and 2023. Only the first has header rows ("Profit Before
Taxes | Provision (Benefit) for Income Taxes | Effective Tax Rate"). The other three follow it
with nothing in between but "(more)" and a page number, on the same column grid, and their
columns were read as "Col_0" to "Col_3", with the "%" after each rate in a column of its own.
Without headers nothing said which amount was the profit and which the tax.

A table with no header rows of its own now takes the header rows of the table before it when it
is the next block in the same container, only page furniture lies between them, both span the
same number of grid columns and its values line up under those headers. Across the committed
earnings fixtures only these three Caterpillar tables change.

Ground truth: Caterpillar's earnings 8-K 0000018230-25-000004 (fourth quarter of 2024), EX-99.1
committed verbatim under tests/fixtures/html_gz/cat/8k_2025 (SHA-256 in that README). On the
page, "Annual effective tax rate, excluding discrete items" reads $3,152 | $676 | 21.4% for the
fourth quarter of 2023, $13,383 | $2,968 | 22.2% for 2024 and $13,539 | $2,900 | 21.4% for 2023.
"""
import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"

HEADERS = ["Profit Before Taxes", "Provision (Benefit) for Income Taxes", "Effective Tax Rate"]
ROW = "Annual effective tax rate, excluding discrete items"


def _release(html, name="ex99.htm"):
    return EarningsRelease(SimpleNamespace(content=html, document=name), "1231")


@pytest.fixture(scope="module")
def tax_tables():
    path = next((FIXTURES / "cat" / "8k_2025").glob("*.htm.gz"))
    release = _release(gzip.decompress(path.read_bytes()).decode("utf-8"), path.name[:-3])
    return [t for t in release.tables if ROW in t.dataframe.index]


def test_tables_continued_over_a_page_break_take_the_headers(tax_tables):
    first_rows = [t.dataframe.index[0] for t in tax_tables]
    assert first_rows == ["Three Months Ended December 31, 2024 - U.S. GAAP",
                          "Three Months Ended December 31, 2023 - U.S. GAAP",
                          "Twelve Months Ended December 31, 2024 - U.S. GAAP",
                          "Twelve Months Ended December 31, 2023 - U.S. GAAP"]
    for table in tax_tables:
        assert [" ".join(str(c).split()) for c in table.dataframe.columns] == HEADERS


@pytest.mark.parametrize("position, profit, provision, rate", [
    (1, 3152.0, 676.0, 21.4),     # fourth quarter of 2023
    (2, 13383.0, 2968.0, 22.2),   # full year 2024
    (3, 13539.0, 2900.0, 21.4),   # full year 2023
])
def test_the_continued_values_sit_under_their_headers(tax_tables, position, profit, provision, rate):
    # On main these were Col_0 | Col_1 | Col_2 | Col_3 = 3152 | 676 | 21.4 | "%"
    assert list(tax_tables[position].dataframe.loc[ROW]) == [profit, provision, rate]


_TABLE = """<table>{header}
<tr><td>Profit before taxes</td><td>$</td><td>{a}</td><td></td><td>$</td><td>{b}</td></tr>
<tr><td>Provision for income taxes</td><td></td><td>{c}</td><td></td><td></td><td>{d}</td></tr>
</table>"""
_HEADER = "<thead><tr><td>(Dollars in millions)</td><td colspan=\"2\">2024</td><td></td><td colspan=\"2\">2023</td></tr></thead>"


def _columns(between):
    html = ("<html><body><p>Reconciliation</p><div>"
            + _TABLE.format(header=_HEADER, a="3,243", b="3,249", c="463", d="587")
            + between
            + _TABLE.format(header="", a="13,373", b="13,050", c="2,629", d="2,781")
            + "</div></body></html>")
    return [[str(c) for c in t.dataframe.columns] for t in _release(html).tables]


def test_only_page_furniture_may_sit_between_the_tables():
    assert _columns("<div>(more)</div><div>16</div>") == [["2024", "2023"], ["2024", "2023"]]
    # A heading between them starts another table, which keeps columns of its own
    assert _columns("<p>Segment information</p>")[1] == ["Col_0", "Col_1"]
