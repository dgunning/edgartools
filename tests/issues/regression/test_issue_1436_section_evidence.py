"""Securities carrying values need section evidence; cash plus short-term investments is its own concept.

GitHub Issue: https://github.com/dgunning/edgartools/issues/1436

AvailableForSaleSecurities and HeldToMaturitySecurities map to one long-term and one
short-term investment concept. With no section to go on, get_standard_concept() took
the first, LongtermInvestments. Pathfinder Bancorp's FY2024 10-K (0000950170-25-047820)
files an unclassified bank balance sheet, and its "Held-to-maturity securities, at
amortized cost" ($158,683,000 at 2024-12-31) came back long-term on candidate order
alone. The two tags now join the require-evidence rule from GH #1438: a classified
section resolves them as before, and without one get_standard_concept() returns None.

CashCashEquivalentsAndShortTermInvestments shared CashAndMarketableSecurities with the
plain cash tags. Microsoft's FY2024 10-K (0000950170-24-087843) reports "Cash and cash
equivalents" $18,315M and "Total cash, cash equivalents, and short-term investments"
$75,543M, and both standardized as the same concept. The total now has its own concept,
"Cash, Cash Equivalents and Short-Term Investments". Stitching still treats it as a cash
equivalent, so a filer that switches between the two tags for one line still gets one
row, but only when a common period agrees (GH #1685): IESC's switch is pinned in
test_issue_1685.py and test_issue_610_iesc_cash.py.
"""
import gzip
import json
import math
from pathlib import Path

import pytest

from edgar.xbrl import XBRL
from edgar.xbrl.standardization import reverse_index as reverse_index_module
from edgar.xbrl.standardization.core import standardize_statement
from edgar.xbrl.standardization.reverse_index import REQUIRE_SECTION_EVIDENCE, get_reverse_index
from edgar.xbrl.stitching.core import StatementStitcher

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures"
DISPLAY_NAMES = json.loads(
    (Path(reverse_index_module.__file__).parent / "display_names.json").read_text(encoding="utf-8")
)
COMBINED = "CashCashEquivalentsAndShortTermInvestments"
COMBINED_LABEL = "Cash, Cash Equivalents and Short-Term Investments"
SECURITIES = ["AvailableForSaleSecurities", "HeldToMaturitySecurities"]


@pytest.fixture(scope="module")
def index():
    return get_reverse_index()


def _balance_sheet(xbrl):
    frame = xbrl.statements.balance_sheet().to_dataframe()
    return frame[~frame["dimension"]]


@pytest.fixture(scope="module")
def msft():
    return _balance_sheet(XBRL.from_directory(FIXTURES / "xbrl" / "msft" / "10k_2024"))


@pytest.fixture(scope="module")
def pathfinder(tmp_path_factory):
    dest = tmp_path_factory.mktemp("pbhc_10k_2024")
    for gz in (FIXTURES / "xbrl_gz" / "pbhc" / "10k_2024").glob("*.gz"):
        (dest / gz.name[:-3]).write_bytes(gzip.decompress(gz.read_bytes()))
    return _balance_sheet(XBRL.from_directory(dest))


# --- cash plus short-term investments --------------------------------------------

def _one(frame, concept):
    rows = frame[frame["concept"] == concept]
    assert len(rows) == 1, concept
    return rows.iloc[0]


def test_microsoft_cash_and_its_total_have_different_concepts(msft):
    cash = _one(msft, "us-gaap_CashAndCashEquivalentsAtCarryingValue")
    total = _one(msft, f"us-gaap_{COMBINED}")
    assert cash["label"] == "Cash and cash equivalents"
    assert cash["2024-06-30"] == 18_315_000_000
    assert cash["standard_concept"] == "CashAndMarketableSecurities"
    assert total["label"] == "Total cash, cash equivalents, and short-term investments"
    assert total["2024-06-30"] == 75_543_000_000
    assert total["standard_concept"] == COMBINED


def test_combined_tag_has_its_own_label(index):
    result = index.lookup(f"us-gaap:{COMBINED}")
    assert result.standard_concepts == [COMBINED]
    assert result.display_names == [COMBINED_LABEL]
    assert index.get_display_name(f"us-gaap:{COMBINED}", {"statement_type": "BalanceSheet"}) == COMBINED_LABEL
    assert [c for c, label in DISPLAY_NAMES.items() if label == COMBINED_LABEL] == [COMBINED]


def test_plain_cash_tag_keeps_the_cash_concept(index):
    result = index.lookup("us-gaap:CashAndCashEquivalentsAtCarryingValue")
    assert result.standard_concepts == ["CashAndMarketableSecurities"]
    assert result.display_names == ["Cash and Cash Equivalents"]


def _stmt(date, rows):
    pid = f"instant_{date}"
    return {"statement_type": "BalanceSheet",
            "periods": {pid: {"label": date}},
            "data": [{"concept": c, "label": label, "level": 1, "is_abstract": False, "is_total": False,
                      "values": dict(values), "decimals": {p: 0 for p in values}}
                     for c, label, values in rows]}


def _stitched(statements):
    out = StatementStitcher().stitch_statements(statements)
    return {r["concept"]: r["values"] for r in out["statement_data"] if r["concept"]}


def test_stitched_cash_and_total_stay_separate_rows():
    """Microsoft's FY2024 amounts, in millions, across two filings that report both lines."""
    cash, total = "us-gaap_CashAndCashEquivalentsAtCarryingValue", f"us-gaap_{COMBINED}"
    rows = _stitched([
        _stmt("2024-06-30", [(cash, "Cash and cash equivalents", {"instant_2024-06-30": 18_315, "instant_2023-06-30": 34_704}),
                             (total, "Total cash, cash equivalents, and short-term investments",
                              {"instant_2024-06-30": 75_543, "instant_2023-06-30": 111_262})]),
        _stmt("2023-06-30", [(cash, "Cash and cash equivalents", {"instant_2023-06-30": 34_704}),
                             (total, "Total cash, cash equivalents, and short-term investments",
                              {"instant_2023-06-30": 111_262})]),
    ])
    assert rows[cash] == {"instant_2024-06-30": 18_315, "instant_2023-06-30": 34_704}
    assert rows[total] == {"instant_2024-06-30": 75_543, "instant_2023-06-30": 111_262}


def test_stitched_total_without_a_common_period_is_not_merged_into_cash():
    """Synthetic: no shared period is no evidence that the two lines are one measure."""
    rows = _stitched([
        _stmt("2025-12-31", [("us-gaap_CashAndCashEquivalentsAtCarryingValue", "Cash and cash equivalents",
                              {"instant_2025-12-31": 40})]),
        _stmt("2024-12-31", [(f"us-gaap_{COMBINED}", "Cash and short-term investments", {"instant_2024-12-31": 90})]),
    ])
    assert rows["us-gaap_CashAndCashEquivalentsAtCarryingValue"] == {"instant_2025-12-31": 40}
    assert rows[f"us-gaap_{COMBINED}"] == {"instant_2024-12-31": 90}


# --- securities need a section ---------------------------------------------------

def test_securities_tags_require_section_evidence():
    assert set(SECURITIES) <= REQUIRE_SECTION_EVIDENCE


def test_pathfinder_held_to_maturity_on_unclassified_balance_sheet_has_no_concept(pathfinder, index):
    row = _one(pathfinder, "us-gaap_HeldToMaturitySecurities")
    assert row["label"].startswith("Held-to-maturity securities, at amortized cost")
    assert row["2024-12-31"] == 158_683_000
    assert row["2023-12-31"] == 179_286_000
    assert row["standard_concept"] is None or math.isnan(row["standard_concept"])
    # lookup() keeps both candidates; only the context-free pick is withheld.
    assert index.lookup("us-gaap:HeldToMaturitySecurities").standard_concepts == ["LongtermInvestments", "ShortTermInvestments"]


@pytest.mark.parametrize("tag", SECURITIES)
@pytest.mark.parametrize("section", [None, "Assets", "Totals"])
def test_no_side_no_concept(index, tag, section):
    context = {"statement_type": "BalanceSheet", "section": section}
    assert index.get_standard_concept(f"us-gaap:{tag}", context) is None
    assert index.get_display_name(f"us-gaap:{tag}", context) is None
    assert index.get_standard_concept(f"us-gaap:{tag}") is None


@pytest.mark.parametrize("tag", SECURITIES)
@pytest.mark.parametrize("section, concept", [
    ("Current Assets", "ShortTermInvestments"),
    ("Non-Current Assets", "LongtermInvestments"),
])
def test_classified_section_resolves(index, tag, section, concept):
    context = {"statement_type": "BalanceSheet", "section": section}
    assert index.get_standard_concept(f"us-gaap:{tag}", context) == concept
    assert index.get_display_name(f"us-gaap:{tag}", context) == DISPLAY_NAMES[concept]


@pytest.mark.parametrize("parent, expected", [
    ("us-gaap_AssetsNoncurrent", "LongtermInvestments"),
    ("us-gaap_AssetsCurrent", "ShortTermInvestments"),
    ("us-gaap_Assets", None),
])
def test_held_to_maturity_takes_its_side_from_the_calculation_parent(parent, expected):
    item = {"concept": "us-gaap_HeldToMaturitySecurities", "label": "Held-to-maturity securities",
            "calculation_parent": parent, "values": {"instant_2025-12-31": 100},
            "statement_type": "BalanceSheet", "level": 2}
    result = standardize_statement([item], None)
    assert result[0].get("standard_concept") == expected
    assert result[0]["values"] == {"instant_2025-12-31": 100}


def test_bad_context_is_a_useful_error(index):
    from edgar.exceptions import ValidationError
    with pytest.raises(ValidationError, match="context must be a dict"):
        index.get_standard_concept("us-gaap:HeldToMaturitySecurities", "Non-Current Assets")
