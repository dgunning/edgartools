"""
Regression test for Issue #2121: Statement["label"] returned a heading when a row with
values has the same label.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2121

Bug: `Statement.__getitem__` (and `RenderedStatement.__getitem__` under it) compared labels
case-insensitively and returned the first match. Progressive's income statement has a
"Net Income" heading above the "Net income" row, so `income["Net income"]` returned the
heading, with no values, and `.note`, `.notes` and `.breakdown()` acted on it.

Fix: among the case-insensitive matches, the row with values wins over a heading, then the
exact-case match, then the first. `search()` ranks its ties the same way.

Offline: PGR's FY2025 10-K is committed verbatim, gzipped, under
tests/fixtures/xbrl_gz/pgr/10k_2025 (accession 0000080661-26-000086).

Ground truth, read from the instance pgr-20251231_htm.xml (context without dimensions,
2025-01-01 to 2025-12-31):
- us-gaap:NetIncomeLoss                          11,308,000,000
- us-gaap:OtherComprehensiveIncomeLossNetOfTax    1,526,000,000
"""
import dataclasses
import gzip
from pathlib import Path

import pytest

from edgar.xbrl import XBRL

pytestmark = pytest.mark.fast

FIXTURE = Path(__file__).parents[2] / "fixtures" / "xbrl_gz" / "pgr" / "10k_2025"


@pytest.fixture(scope="module")
def income(tmp_path_factory):
    dest = tmp_path_factory.mktemp("pgr_10k_2025")
    for gz in FIXTURE.glob("*.gz"):
        (dest / gz.name[:-3]).write_bytes(gzip.decompress(gz.read_bytes()))
    return XBRL.from_directory(dest).statements.income_statement()


@pytest.mark.parametrize("asked", ["Net income", "Net Income", "NET INCOME"])
def test_lookup_returns_the_row_with_values_not_the_heading(income, asked):
    item = income[asked]
    assert item.label == "Net income"
    assert item.values[0] == 11_308_000_000


@pytest.mark.parametrize("asked", ["Other Comprehensive Income (Loss)",
                                   "other comprehensive income (loss)"])
def test_heading_and_row_differing_in_case(income, asked):
    item = income[asked]
    assert item.label == "Other comprehensive income (loss)"
    assert item.values[0] == 1_526_000_000


def test_rendered_statement_lookup_agrees(income):
    row = income.render()["Net Income"]
    assert row.label == "Net income" and not row.is_abstract


def test_heading_alone_is_still_returned(income):
    item = income["Expenses"]
    assert item.label == "Expenses"
    assert all(v in (None, "") for v in item.values)


def test_unknown_label_returns_none(income):
    assert income["No such line"] is None


def test_search_ranks_ties_like_lookup(income, monkeypatch):
    """search() skips abstract rows, but a heading row not tagged abstract still matches;
    the row with values must come first, as it does for []."""
    rendered = income.render()
    valued = next(r for r in rendered.rows if r.label == "Net income")
    heading = dataclasses.replace(
        valued, is_abstract=False,
        cells=[dataclasses.replace(c, value="") for c in valued.cells])
    with_heading = dataclasses.replace(rendered, rows=[heading, *rendered.rows])
    monkeypatch.setattr(income, "render", lambda *a, **k: with_heading)

    found = income.search("Net income")
    assert found[0].values[0] == 11_308_000_000
    assert income["Net income"].values[0] == found[0].values[0]
