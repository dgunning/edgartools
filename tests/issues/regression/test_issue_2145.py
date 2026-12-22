"""Earnings release facts tagged cash-flow rows with balance-sheet elements.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2145

A cash flow statement repeats balance-sheet captions ("Accounts receivable", "Accounts
payable") for the change in that balance over the period. _label_to_concept() maps by label
alone, so these rows got the balance-sheet element, which the us-gaap taxonomy declares an
instant, while the fact itself covers a quarter or a year. Microsoft's earnings 8-K
0000950170-24-087835 had 16 such facts and Apple's 0000320193-25-000007 had four.

A row among the working-capital changes whose concept is an instant is now named after the
change, "ChangeInAccountsPayable", in a column that covers a period. The plain PascalCase name
would not do: a bare name is read as us-gaap, where AccountsPayable, AccruedLiabilities and
AccountsReceivableNet (Apple's "Accounts receivable, net") are instants too. The duration
elements (IncreaseDecreaseInAccountsReceivable) are not used, because their sign follows the
balance, the opposite of the cash-flow figure for an asset line.

The block runs from its heading to the first cash total, so a closing cash balance after "Net
cash from operations" keeps its element although its column is a duration. Rows with no such
heading over them, and financing rows such as short-term debt, are not covered here.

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

from edgar.earnings import (
    _CHANGES_HEADING,
    _LABEL_CONCEPTS,
    EarningsRelease,
    FinancialTable,
    StatementType,
    _change_concept,
    _label_to_concept,
)
from edgar.xbrl.parsers.concepts import get_standard_declaration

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
    ("Accounts receivable", "ChangeInAccountsReceivable", [-13_246, -11_244, -7_191, -4_087]),
    ("Other current assets", "ChangeInOtherCurrentAssets", [-2_528, -2_419, -1_648, -1_991]),
    ("Accounts payable", "ChangeInAccountsPayable", [4_204, 1_311, 3_545, -2_721]),
    ("Other current liabilities", "ChangeInOtherCurrentLiabilities", [4_652, 2_762, 4_867, 2_272]),
])
def test_msft_cash_flow_changes_are_not_tagged_as_balances(msft, label, concept, values):
    rows = msft[(msft["source_statement"] == "cash_flow") & (msft["label"] == label)]
    assert sorted(rows["numeric_value"]) == sorted(v * 1_000_000 for v in values)
    assert set(rows["concept"]) == {concept}  # was a us-gaap instant element


def test_only_the_working_capital_changes_change_across_the_committed_releases():
    """Every other fact keeps the concept its label maps to, every statement included."""
    changed = Counter()
    for ticker in FISCAL_YEAR_ENDS:
        path = next((FIXTURES / ticker).glob("8k_20*/*.htm.gz"))
        facts = _facts(path)
        for statement, label, concept in zip(facts["source_statement"], facts["label"], facts["concept"], strict=True):
            if concept != _label_to_concept(label):
                changed[(path.parts[-3], statement, label, concept)] += 1
    assert changed == Counter({
        ("msft", "cash_flow", "Accounts receivable", "ChangeInAccountsReceivable"): 4,
        ("msft", "cash_flow", "Other current assets", "ChangeInOtherCurrentAssets"): 4,
        ("msft", "cash_flow", "Accounts payable", "ChangeInAccountsPayable"): 4,
        ("msft", "cash_flow", "Other current liabilities", "ChangeInOtherCurrentLiabilities"): 4,
        # Apple, quarters ended 2024-12-28 and 2023-12-30: payables of $(6,671)M and $(4,542)M.
        # "Accounts receivable, net" had the bare name AccountsReceivableNet, a us-gaap instant
        ("aapl", "cash_flow", "Accounts receivable, net", "ChangeInAccountsReceivableNet"): 2,
        ("aapl", "cash_flow", "Accounts payable", "ChangeInAccountsPayable"): 2,
    })


def _instant(concept):
    declaration = get_standard_declaration(concept)  # reads a bare name as us-gaap
    return declaration is not None and declaration["period_type"] == "instant"


def test_no_change_name_is_an_instant_element():
    labels = [*_LABEL_CONCEPTS, "Accounts receivable, net", "Deferred revenue", "Inventories", "Accrued liabilities"]
    assert _instant("AccountsPayable")  # why the plain name is not enough
    assert [label for label in labels if _instant(_change_concept(label))] == []


def test_no_working_capital_change_in_the_committed_releases_is_an_instant():
    for ticker in ("aapl", "msft"):
        facts = _facts(next((FIXTURES / ticker).glob("8k_20*/*.htm.gz")))
        changes = facts[(facts["source_statement"] == "cash_flow") & facts["concept"].str.startswith("ChangeIn")]
        assert len(changes) == {"aapl": 4, "msft": 16}[ticker]
        assert set(changes["period_type"]) == {"duration"}
        assert not any(_instant(concept) for concept in changes["concept"])


CHANGES = "Changes in operating assets and liabilities:"
QUARTER = "Three Months Ended June 30, 2024"


def _table_concepts(column, labels, heading):
    """Concepts of a one-column table classified as a cash flow statement, every row under `heading`."""
    df = pd.DataFrame({column: [100.0] * len(labels)}, index=labels)
    df.attrs["_row_parent_contexts"] = [heading] * len(labels)
    table = FinancialTable(dataframe=df, statement_type=StatementType.CASH_FLOW)
    facts = table.to_facts_dataframe()
    return dict(zip(facts["label"], facts["concept"], strict=True))


@pytest.mark.parametrize("heading", [CHANGES, "(Increase) decrease in:", "Changes in working capital items"])
def test_a_change_under_a_changes_heading_is_named_after_the_change(heading):
    assert _table_concepts(QUARTER, ["Accounts receivable", "Accounts payable"], heading) == {
        "Accounts receivable": "ChangeInAccountsReceivable", "Accounts payable": "ChangeInAccountsPayable"}


@pytest.mark.parametrize("subtotal", ["Net cash from operations", "Cash generated by operating activities",
                                      "Net increase (decrease) in cash"])
def test_a_balance_after_the_cash_total_keeps_its_element(subtotal):
    # The closing row inherits the changes heading, and its column is a duration like the rest
    concepts = _table_concepts(QUARTER, ["Accounts payable", subtotal, "Cash and cash equivalents", "Total assets"],
                               CHANGES)
    assert concepts["Accounts payable"] == "ChangeInAccountsPayable"
    for label in ("Cash and cash equivalents", "Total assets"):
        assert concepts[label] == _label_to_concept(label)


def test_restricted_cash_among_the_changes_is_a_change():
    # No exemption by name: a cash caption inside the block is a change like the others
    concepts = _table_concepts(QUARTER, ["Restricted cash", "Accounts payable"], CHANGES)
    assert concepts["Restricted cash"] == "ChangeInRestrictedCash"


@pytest.mark.parametrize("column, labels, heading", [
    # The reconciliation closes on the cash balance
    (QUARTER, ["Cash and cash equivalents"], "Financing activities"),
    # A balance at a date, even under the changes heading
    ("June 30, 2024", ["Total assets", "Accounts payable"], CHANGES),
    # A column with no period
    ("Col_0", ["Accounts payable"], CHANGES),
    # A highlights table classified as a cash flow statement, with a quarter-end balance
    ("Q4 - 2024", ["Total assets"], ""),
])
def test_balances_keep_their_element(column, labels, heading):
    assert _table_concepts(column, labels, heading) == {label: _label_to_concept(label) for label in labels}


@pytest.mark.parametrize("heading, is_changes", [
    (CHANGES, True),
    ("Changes in assets and liabilities, net of acquisitions and divestitures:", True),  # Caterpillar
    ("Decrease (increase) in operating assets:", True),
    ("Changes in:", True),
    ("Changes in operating accounts:", True),
    ("Non-cash investing and financing changes:", False),
    ("Effect of exchange rate changes on cash", False),
    ("Net increase (decrease) in cash", False),
    ("Financing activities", False),
])
def test_only_working_capital_headings_count(heading, is_changes):
    assert bool(_CHANGES_HEADING.search(heading)) is is_changes
