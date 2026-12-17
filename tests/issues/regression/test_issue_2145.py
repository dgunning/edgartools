"""Earnings release facts tagged cash-flow rows with balance-sheet elements.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2145

A cash flow statement repeats balance-sheet captions ("Accounts receivable", "Accounts
payable") for the change in that balance over the period. _label_to_concept() maps by label
alone, so these rows got the balance-sheet element, which the us-gaap taxonomy declares an
instant, while the fact itself covers a quarter or a year. Microsoft's earnings 8-K
0000950170-24-087835 had 16 such facts and Apple's 0000320193-25-000007 had two.

A cash-flow row under a "Changes in operating assets and liabilities" heading, whose caption
maps to an instant element, now keeps its PascalCase name with no prefix. Rows under other
headings keep their element: the closing cash, and the balances of a supplemental table. The duration
elements for the changes (IncreaseDecreaseInAccountsReceivable) are not put in place, because
their sign follows the change in the balance, the opposite of the cash-flow figure for an
asset line. Across the eight committed earnings fixtures (2,604 facts) these 18 are the only
concepts that change.

Ground truth: the EX-99.1 of each 8-K, committed verbatim under tests/fixtures/html_gz/<ticker>
(SHA-256 in that README). Microsoft's cash flow statement shows accounts receivable of
$(13,246) million for the three months ended June 30, 2024. Element period types come from the
bundled FASB table edgar/xbrl/data/taxonomy_elements.parquet.
"""
import gzip
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from edgar.earnings import EarningsRelease, FinancialTable, StatementType, _label_to_concept

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"
FISCAL_YEAR_ENDS = {"aapl": "0927", "cost": "0831", "hd": "0202", "jnj": "1229", "mcd": "1231",
                    "msft": "0630", "nke": "0531", "orcl": "0531"}


def _facts(path):
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    release = EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]),
                              FISCAL_YEAR_ENDS.get(path.parts[-3]))
    return release.to_facts_dataframe()


@pytest.fixture(scope="module")
def msft():
    return _facts(next((FIXTURES / "msft" / "8k_2024").glob("*.htm.gz")))


@pytest.mark.parametrize("label, concept, values", [
    # $ millions: three months ended June 30, 2024 and 2023, years ended June 30, 2024 and 2023
    ("Accounts receivable", "AccountsReceivable", [-13_246, -11_244, -7_191, -4_087]),
    ("Other current assets", "OtherCurrentAssets", [-2_528, -2_419, -1_648, -1_991]),
    ("Accounts payable", "AccountsPayable", [4_204, 1_311, 3_545, -2_721]),
    ("Other current liabilities", "OtherCurrentLiabilities", [4_652, 2_762, 4_867, 2_272]),
])
def test_msft_cash_flow_changes_are_not_tagged_as_balances(msft, label, concept, values):
    rows = msft[(msft["source_statement"] == "cash_flow") & (msft["label"] == label)]
    assert sorted(rows["numeric_value"]) == sorted(v * 1_000_000 for v in values)
    assert set(rows["concept"]) == {concept}  # was a us-gaap instant element


def test_only_the_working_capital_changes_change_across_the_committed_releases():
    """Every other fact keeps the concept its label maps to, every statement included."""
    changed = Counter()
    for path in sorted(FIXTURES.glob("*/8k_20*/*.htm.gz")):
        facts = _facts(path)
        for statement, label, concept in zip(facts["source_statement"], facts["label"], facts["concept"], strict=True):
            if concept != _label_to_concept(label):
                changed[(path.parts[-3], statement, label, concept)] += 1
    assert changed == Counter({
        ("msft", "cash_flow", "Accounts receivable", "AccountsReceivable"): 4,
        ("msft", "cash_flow", "Other current assets", "OtherCurrentAssets"): 4,
        ("msft", "cash_flow", "Accounts payable", "AccountsPayable"): 4,
        ("msft", "cash_flow", "Other current liabilities", "OtherCurrentLiabilities"): 4,
        # Apple, quarters ended 2024-12-28 and 2023-12-30: $(6,671)M and $(4,542)M
        ("aapl", "cash_flow", "Accounts payable", "AccountsPayable"): 2,
    })


def _table_concepts(column, labels, heading):
    """Concepts of a one-column table classified as a cash flow statement, every row under `heading`."""
    df = pd.DataFrame({column: [100.0] * len(labels)}, index=labels)
    df.attrs["_row_parent_contexts"] = [heading] * len(labels)
    table = FinancialTable(dataframe=df, statement_type=StatementType.CASH_FLOW)
    facts = table.to_facts_dataframe()
    return dict(zip(facts["label"], facts["concept"], strict=True))


@pytest.mark.parametrize("heading", ["Changes in operating assets and liabilities:", "(Increase) decrease in:"])
def test_a_change_under_a_changes_heading_loses_the_balance_element(heading):
    concepts = _table_concepts("Three Months Ended June 30, 2024", ["Accounts receivable", "Accounts payable"], heading)
    assert concepts == {"Accounts receivable": "AccountsReceivable", "Accounts payable": "AccountsPayable"}


@pytest.mark.parametrize("column, labels, heading", [
    # The reconciliation closes on the cash balance
    ("Three Months Ended June 30, 2024", ["Cash and cash equivalents"], "Financing activities"),
    # ... also when the closing row inherits the changes heading, with no heading of its own after the subtotals
    ("Three Months Ended June 30, 2024", ["Cash and cash equivalents"], "Changes in operating assets and liabilities:"),
    # A supplemental table reporting balances at a date
    ("June 30, 2024", ["Total assets", "Accounts payable"], "Supplemental cash flow information"),
    # A highlights table classified as a cash flow statement, with a quarter-end balance
    ("Q4 - 2024", ["Total assets"], ""),
])
def test_balances_outside_a_changes_heading_keep_their_element(column, labels, heading):
    assert _table_concepts(column, labels, heading) == {label: _label_to_concept(label) for label in labels}
