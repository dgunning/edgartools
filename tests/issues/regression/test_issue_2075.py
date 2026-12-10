"""Earnings release classified Microsoft's cash flow statement as a balance sheet.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2075

_classify_statement() scored a table's row labels against _STATEMENT_KEYWORDS and
counted a match as 2 when it was also a strong keyword. It only scanned the regular
list, so a strong keyword missing from that list never scored: none of the ten
cash-flow strong keywords ("net cash used in financing" and the rest) ever counted.
Microsoft's earnings 8-K for its fiscal fourth quarter of 2024 (0000950170-24-087835,
EX-99.1) has a cash flow table with no recognizable title. Its working-capital rows
("Other current assets", "Accounts payable", ...) scored 4 for the balance sheet
against 3 for cash flow, so the table and all 136 of its facts came back as
balance-sheet rows, and cash_flow_statement returned None. Strong keywords now count
whether or not the regular list has them: the table scores 7 for cash flow.

Across 221 tables in 18 earnings releases from different industries, this is the only
table whose classification changes.

Ground truth: Microsoft's EX-99.1, committed verbatim under tests/fixtures/html_gz/msft/
8k_2024 (SHA-256 in that README). Net cash from operations is $37,195M for the three
months ended June 30, 2024 and $118,548M for fiscal 2024; cash and cash equivalents at
June 30, 2024 is $18,315M.
"""
import gzip
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from edgar.documents import parse_html
from edgar.earnings import EarningsRelease, StatementType, _classify_statement

pytestmark = pytest.mark.fast

EXHIBIT = Path(__file__).parents[2] / "fixtures" / "html_gz" / "msft" / "8k_2024" / "msft-ex99_1.htm.gz"


@pytest.fixture(scope="module")
def release():
    html = gzip.decompress(EXHIBIT.read_bytes()).decode("utf-8")
    return EarningsRelease(SimpleNamespace(content=html, document="msft-ex99_1.htm"))


@pytest.fixture(scope="module")
def facts(release):
    return release.to_facts_dataframe()


def _value(facts, label, start, end):
    rows = facts[(facts["label"] == label) & (facts["period_start"].astype(str) == start)
                 & (facts["period_end"].astype(str) == end)]
    assert len(rows) == 1, (label, start, end)
    return rows.iloc[0]


def test_cash_flow_statement_is_found(release):
    statement = release.cash_flow_statement
    assert statement is not None
    assert statement.statement_type == StatementType.CASH_FLOW
    assert statement.dataframe.index[0] == "Net income"
    assert statement.dataframe.index[-1] == "Cash and cash equivalents, end of period"


def test_cash_flow_facts_carry_the_cash_flow_source(facts):
    quarter = _value(facts, "Net cash from operations", "2024-04-01", "2024-06-30")
    assert quarter["numeric_value"] == 37_195_000_000
    assert quarter["source_statement"] == "cash_flow"
    year = _value(facts, "Net cash from operations", "2023-07-01", "2024-06-30")
    assert year["numeric_value"] == 118_548_000_000
    assert year["source_statement"] == "cash_flow"
    cash_flow_rows = facts[facts["source_statement"] == "cash_flow"]
    assert len(cash_flow_rows) == 136


def test_balance_sheet_and_income_statement_are_unchanged(release, facts):
    assert release.balance_sheet.dataframe.index[0] == "Cash and cash equivalents"
    cash = facts[(facts["label"] == "Cash and cash equivalents") & (facts["period_end"].astype(str) == "2024-06-30")]
    assert cash["numeric_value"].tolist() == [18_315_000_000]
    assert cash["source_statement"].tolist() == ["balance_sheet"]
    revenue = _value(facts, "Total revenue", "2024-04-01", "2024-06-30")
    assert revenue["numeric_value"] == 64_727_000_000
    assert revenue["source_statement"] == "income_statement"
    assert [t.statement_type.value for t in release.tables].count("balance_sheet") == 1


# --- the scoring rule, without a title to go on --------------------------------

def _classify(rows):
    cells = "".join(f"<tr><td>{label}</td><td>1</td></tr>" for label in rows)
    node = parse_html(f"<html><body><table>{cells}</table></body></html>").tables[0]
    return _classify_statement(node, pd.DataFrame(index=rows))


def test_strong_cash_flow_keywords_outscore_working_capital_rows():
    """Microsoft's layout: working-capital rows match four balance-sheet keywords."""
    rows = ["Net income", "Accounts receivable", "Other current assets", "Accounts payable",
            "Other current liabilities", "Net cash from operations", "Net cash used in financing",
            "Net cash used in investing", "Cash and cash equivalents, end of period"]
    assert _classify(rows) == StatementType.CASH_FLOW


@pytest.mark.parametrize("label, expected", [
    ("Cash flows from financing", StatementType.CASH_FLOW),
    ("Total stockholders' equity", StatementType.BALANCE_SHEET),
    ("Provision for income taxes", StatementType.INCOME_STATEMENT),
])
def test_a_strong_keyword_alone_classifies(label, expected):
    """A strong keyword scores 2, which meets the threshold by itself.

    Each label also matches exactly one regular keyword ("cash flows", "stockholders",
    "provision for income"), worth 1, so on its own it scored below the threshold.
    """
    assert _classify([label]) == expected


def test_unrelated_rows_stay_unknown():
    assert _classify(["Headcount", "Office locations"]) == StatementType.UNKNOWN
