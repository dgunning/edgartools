"""Corpay's non-GAAP reconciliation reads dollars in thousands and shares in millions.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2226

Source: Corpay, Inc., exhibit 99.1 (third quarter 2026 earnings release), Exhibit 1,
accession 0001175454-26-000054. The unit line above the table reads "(In thousands, except
per share amounts; shares in millions)". The share unit was taken for the dollar amounts,
so net income of $378,422 thousand came out as $378 billion.
The fixture is that page of the exhibit, unchanged, from its page break to the end of the table.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, Scale

pytestmark = pytest.mark.fast

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "html" / "2226" / "corpay-ex99-1-exhibit-1.html"


@pytest.fixture(scope="module")
def table():
    attachment = SimpleNamespace(content=FIXTURE.read_text(encoding="utf-8"), document="ex991.htm",
                                 document_type="EX-99.1", description="", is_html=lambda: True)
    tables = [t for t in EarningsRelease(attachment).tables
              if t.dataframe is not None and "Diluted shares" in [str(i) for i in t.dataframe.index]]
    assert len(tables) == 1
    return tables[0]


def test_scale_is_the_dollar_unit(table):
    assert table.scale == Scale.THOUSANDS


@pytest.mark.parametrize("label, unit, values", [
    # Three months 2026 and 2025, then nine months 2026 and 2025.
    ("Net income attributable to Corpay", "USD", [378_422_000, 277_941_000, 976_795_000, 805_342_000]),
    ("Diluted shares", "shares", [66_400_000, 71_100_000, 67_000_000, 71_400_000]),
])
def test_dollars_and_shares_each_keep_their_unit(table, label, unit, values):
    facts = table.to_facts_dataframe()
    rows = facts[facts["label"] == label]
    assert rows["unit"].unique().tolist() == [unit]
    assert rows["numeric_value"].tolist() == pytest.approx(values)
