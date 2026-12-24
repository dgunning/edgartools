"""Earnings release facts tagged "Cash and cash equivalents" as us-gaap:CashEquivalentsAtCarryingValue.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2073

_label_to_concept() matched a row label against the display labels in
concept_mappings.json and took the first tag listed under it. That file is a list of
candidate tags, not a preferred tag, so the first one was often a component
(CashEquivalentsAtCarryingValue, used by 182 companies against 6,688 for
CashAndCashEquivalentsAtCarryingValue), an abstract (EarningsPerShareAbstract), or a
name that is not a us-gaap element at all (us-gaap:NetIncome, us-gaap:LiabilitiesTotal).

_label_to_concept() now reads its own caption-to-element table in edgar/earnings.py.
Every element in it is a non-abstract element of the current us-gaap taxonomy, chosen as
the one most filers use for the caption. A caption naming one component maps to that
component's element rather than to a total containing it. Captions with no sound single
element are left out and get the PascalCase fallback with no prefix, "Deferred revenue"
among them: releases show it under both current and non current liabilities, and one
element for both would give the two rows the same concept and date.

Ground truth: Microsoft's earnings 8-K 0000950170-24-087835 (quarter ended June 30, 2024),
EX-99.1 committed verbatim under tests/fixtures/html_gz/msft/8k_2024 (SHA-256 in that
README). Its balance sheet shows cash and cash equivalents of $18,315M at June 30, 2024
and $34,704M at June 30, 2023; Microsoft tags that line
us-gaap:CashAndCashEquivalentsAtCarryingValue in its FY2024 10-K (0000950170-24-087843).
Element declarations come from the bundled FASB table edgar/xbrl/data/taxonomy_elements.parquet.
"""
import gzip
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import edgar.xbrl
from edgar.earnings import _LABEL_CONCEPTS, EarningsRelease, _label_to_concept

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"
TAXONOMY_ELEMENTS = Path(edgar.xbrl.__file__).parent / "data" / "taxonomy_elements.parquet"


@pytest.fixture(scope="module")
def microsoft_facts():
    path = next((FIXTURES / "msft" / "8k_2024").glob("*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    release = EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]), "0630")
    return release.to_facts_dataframe()


@pytest.mark.parametrize("value, period_end", [
    (18_315_000_000, date(2024, 6, 30)),
    (34_704_000_000, date(2023, 6, 30)),
])
def test_microsoft_cash_row_is_the_cash_and_cash_equivalents_element(microsoft_facts, value, period_end):
    rows = microsoft_facts[(microsoft_facts["label"] == "Cash and cash equivalents")
                           & (microsoft_facts["numeric_value"] == value)
                           & (microsoft_facts["period_end"] == period_end)]
    assert len(rows) == 1
    assert rows.iloc[0]["concept"] == "us-gaap:CashAndCashEquivalentsAtCarryingValue"  # was ...CashEquivalentsAtCarryingValue


@pytest.mark.parametrize("label, concept", [
    # The captions listed in the issue, with what they returned before this fix.
    ("Cash and cash equivalents", "us-gaap:CashAndCashEquivalentsAtCarryingValue"),  # CashEquivalentsAtCarryingValue
    ("Net income", "us-gaap:NetIncomeLoss"),                                # us-gaap:NetIncome, not an element
    ("Total liabilities", "us-gaap:Liabilities"),                           # us-gaap:LiabilitiesTotal, not an element
    ("Cost of revenue", "us-gaap:CostOfRevenue"),                           # CostOfRevenueAbstract
    ("Depreciation and amortization", "us-gaap:DepreciationDepletionAndAmortization"),  # AmortizationOfIntangibleAssets
    ("Inventory", "us-gaap:InventoryNet"),                                  # InventoryGross
    ("Property, plant and equipment", "us-gaap:PropertyPlantAndEquipmentNet"),  # PropertyPlantAndEquipmentGross
    # No sound single element: no us-gaap prefix.
    ("Earnings per share", "EarningsPerShare"),                             # EarningsPerShareAbstract
    ("Shares outstanding", "SharesOutstanding"),                            # ...SharesOutstandingAbstract
    ("Operating expenses", "OperatingExpenses"),                            # NoninterestExpense, banks only
    ("Deferred revenue", "DeferredRevenue"),                                # current and non current rows
    # From review: the usual element is absent from gaap_mappings.json, so it had no count.
    ("Common stock", "us-gaap:CommonStockValue"),                           # CommonStocksIncludingAdditionalPaidInCapital
    ("Proceeds from sale of debt securities", "us-gaap:ProceedsFromSaleOfAvailableForSaleSecuritiesDebt"),
    # From the second review: the element most filers use (company_count) ...
    ("Current marketable securities", "us-gaap:MarketableSecuritiesCurrent"),   # not AvailableForSale... (364 vs 559)
    ("Short term debt", "us-gaap:ShortTermBorrowings"),                          # not DebtCurrent (353 vs 901)
    ("Notes payable, non current", "us-gaap:LongTermNotesPayable"),              # not LongTermNotesAndLoans (37 vs 588)
    # not IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest (671 vs 768)
    ("Net income from continuing operations", "us-gaap:IncomeLossFromContinuingOperations"),
    # ... a caption naming one component maps to that component, not to a total holding it ...
    ("Selling expense", "us-gaap:SellingExpense"),                               # not SellingAndMarketingExpense
    ("Prepaid expenses", "us-gaap:PrepaidExpenseCurrent"),                       # not PrepaidExpenseAndOtherAssetsCurrent
])
def test_issue_captions(label, concept):
    assert _label_to_concept(label) == concept


def test_no_label_in_the_table_maps_to_an_abstract():
    assert [label for label, element in _LABEL_CONCEPTS.items() if element.endswith("Abstract")] == []


def test_every_element_in_the_table_is_a_current_non_abstract_us_gaap_element():
    elements = pd.read_parquet(TAXONOMY_ELEMENTS)
    elements = elements[elements["prefix"] == "us-gaap"].set_index("name")
    newest_year = int(elements["last_year"].max())
    missing = sorted({e for e in _LABEL_CONCEPTS.values() if e not in elements.index})
    assert missing == []
    abstract = sorted({e for e in _LABEL_CONCEPTS.values() if elements.loc[e, "abstract"]})
    assert abstract == []
    withdrawn = sorted({e for e in _LABEL_CONCEPTS.values() if elements.loc[e, "last_year"] < newest_year})
    assert withdrawn == []


def test_table_keys_are_normalized_like_the_lookup():
    """The lookup strips and lowercases the label, so a key in any other form never matches.
    A key ending in punctuation copied from a display label would not match a real caption."""
    assert [key for key in _LABEL_CONCEPTS if key != key.strip().lower()] == []
    assert [key for key in _LABEL_CONCEPTS if key[-1] in ",;:."] == []
