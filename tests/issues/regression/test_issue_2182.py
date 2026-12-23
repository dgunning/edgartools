"""A column-group row in the table body names the unit of its columns (GH #2182).

McDonald's "Net Income and Earnings per Share-Diluted Reconciliation" tables put "Net Income" in
the label cell and "Earnings per share - diluted" in a value cell of one body row, over two groups
of four columns. The per-share columns were scaled as millions (2.80 became 2,800,000 USD) and the
"Inc/ (Dec)" columns, which are percentage changes, became amounts.

Ground truth: EX-99.1 of McDonald's 0000063908-25-000006, committed verbatim under
tests/fixtures/html_gz/mcd (accession and SHA-256 in that README).
"""
import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


@pytest.fixture(scope="module")
def facts():
    path = next((FIXTURES / "mcd" / "8k_2025").glob("*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    return EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3])).to_facts_dataframe()


def _value(facts, label, value):
    rows = facts[(facts["label"] == label) & ((facts["numeric_value"] - value).abs() < 1e-6)]
    assert len(rows) >= 1, (label, value)
    return rows.iloc[0]


def test_diluted_eps_is_per_share_not_millions(facts):
    for label, value in [("GAAP", 2.80), ("Non-GAAP", 2.83), ("GAAP", 11.39)]:
        assert _value(facts, label, value)["unit"] == "USD/shares"
    assert not ((facts["numeric_value"] == 2_800_000) & (facts["unit"] == "USD")).any()


def test_net_income_stays_in_millions(facts):
    row = _value(facts, "GAAP", 2017e6)
    assert row["unit"] == "USD"


def test_change_columns_are_percentages(facts):
    assert _value(facts, "Non-GAAP", -5.0)["unit"] == "pure"
