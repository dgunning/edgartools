"""A column whose header names a unit decides the unit of that column (GH #2178).

Caterpillar's tax tables print "Profit Before Taxes | Provision (Benefit) for Income Taxes |
Effective Tax Rate". Row labels such as "Annual effective tax rate, excluding discrete items" made
the dollar cells of that row a percentage, and "Three Months Ended ..." rows made the rate cell
read as millions of dollars. When a header names a unit, the columns decide for that table.
Tables whose headers name no unit keep reading the row labels.

Ground truth: EX-99.1 of Caterpillar's 2024 Q4 earnings release, committed verbatim under
tests/fixtures/html_gz/cat (accession and SHA-256 in that README).
"""
import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, RowType, _column_types

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


@pytest.fixture(scope="module")
def cat_facts():
    path = next((FIXTURES / "cat" / "8k_2025").glob("*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    return EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3])).to_facts_dataframe()


def test_header_units_set_column_types():
    cols = ["Profit Before Taxes", "Provision (Benefit) for Income Taxes", "Effective Tax Rate"]
    assert _column_types(cols) == [RowType.AMOUNT, RowType.AMOUNT, RowType.PERCENTAGE]
    assert _column_types(["Three Months Ended", "Twelve Months Ended"]) == []


def test_percentage_row_label_does_not_turn_amount_column_into_percentage(cat_facts):
    rows = cat_facts[cat_facts["label"].str.startswith("Annual effective tax rate, excl")]
    assert (rows["unit"] == "USD").sum() >= 1
    amounts = rows[rows["numeric_value"].isin([3089e6, 685e6])]
    assert len(amounts) == 2 and set(amounts["unit"]) == {"USD"}


def test_rate_column_is_pure_not_millions(cat_facts):
    rows = cat_facts[cat_facts["label"].str.startswith("Three Months Ended December 31, 2024 - U")]
    rate = rows[rows["numeric_value"] == 14.3]
    assert len(rate) == 1 and rate.iloc[0]["unit"] == "pure"
