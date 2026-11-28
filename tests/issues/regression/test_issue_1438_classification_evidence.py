"""A current/noncurrent concept needs evidence from the filing, not candidate order.

GitHub Issue: https://github.com/dgunning/edgartools/issues/1438

OtherBorrowings, AdvancesFromFederalHomeLoanBanks and RestrictedCashAndCashEquivalents
each map to one current and one noncurrent concept. With no section to go on,
get_standard_concept() took the first: BXP's "Unsecured term loans, net" (BXP FY2025
10-K, 0001037540-26-000006, $797,053,000 at 2025-12-31 and $798,813,000 at 2024-12-31)
came back ShortTermDebt, though BXP files an unclassified balance sheet. These three
now resolve only from the row's own section or a classified ancestor, and otherwise
return None, keeping the filed caption and values. lookup() still lists both candidates.

_derive_section_from_parent() handed a child its ambiguous parent's context-free first
candidate. An FHLB advance under OtherBorrowings under noncurrent liabilities became
ShortTermDebt while its parent became LongTermDebt. A parent that states no side now
passes on its own classified ancestor's, a ...CurrentAndNoncurrent parent states no
side, and a noncurrent spelling is matched before the current one it contains.

Stitching merged a restricted-cash aggregate with its current-only portion through the
name-variant path (RestrictedCashAndCashEquivalents is contained in
RestrictedCashAndCashEquivalentsAtCarryingValue). They now stay separate rows.

Design and BXP case: synfonia-llc on GH #1438.
"""
import gzip
import math
from pathlib import Path

import pytest

from edgar.xbrl import XBRL
from edgar.xbrl.standardization.core import _derive_section_from_parent, standardize_statement
from edgar.xbrl.standardization.reverse_index import get_reverse_index
from edgar.xbrl.stitching.core import StatementStitcher

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "xbrl_gz"


def _load(tmp_path_factory, directory):
    dest = tmp_path_factory.mktemp(directory.replace("/", "_"))
    for gz in (FIXTURES / directory).glob("*.gz"):
        (dest / gz.name[:-3]).write_bytes(gzip.decompress(gz.read_bytes()))
    return XBRL.from_directory(dest)


@pytest.fixture(scope="module")
def bxp(tmp_path_factory):
    return _load(tmp_path_factory, "bxp/10k_2025")


@pytest.fixture(scope="module")
def pathfinder(tmp_path_factory):
    return _load(tmp_path_factory, "pbhc/10k_2024")


# --- 1. require-evidence rule ---------------------------------------------------

def test_bxp_term_loans_keep_filed_amounts_without_a_short_term_concept(bxp):
    """BXP FY2025 10-K 0001037540-26-000006, consolidated balance sheet."""
    assert bxp.entity_name == "BXP, INC."
    statement = bxp.statements.balance_sheet()
    frame = statement.to_dataframe()
    row = frame[(frame["concept"] == "us-gaap_OtherBorrowings") & ~frame["dimension"]]
    assert len(row) == 1
    row = row.iloc[0]
    assert row["label"] == "Unsecured term loans, net"
    assert row["2025-12-31"] == 797_053_000
    assert row["2024-12-31"] == 798_813_000
    standard_concept = row["standard_concept"]
    assert standard_concept is None or (isinstance(standard_concept, float) and math.isnan(standard_concept))

    rendered = str(statement.render(standard=True))
    line = next(line for line in rendered.splitlines() if "797,053" in line)
    assert "Unsecured term loans, net" in line
    assert "short-term" not in line.lower()


@pytest.mark.parametrize("tag, candidates", [
    ("us-gaap:OtherBorrowings", ["ShortTermDebt", "LongTermDebt"]),
    ("us-gaap:AdvancesFromFederalHomeLoanBanks", ["LongTermDebt", "ShortTermDebt"]),
    ("us-gaap:RestrictedCashAndCashEquivalents", ["RestrictedCashCurrent", "RestrictedCashNonCurrent"]),
])
def test_no_section_is_no_concept_and_lookup_keeps_candidates(tag, candidates):
    index = get_reverse_index()
    assert index.lookup(tag).standard_concepts == candidates
    for context in (None, {}, {"statement_type": "BalanceSheet"}, {"statement_type": "BalanceSheet", "section": None},
                    {"statement_type": "BalanceSheet", "section": "Assets"},
                    {"statement_type": "BalanceSheet", "section": "Liabilities"},
                    {"statement_type": "BalanceSheet", "is_total": True}):
        assert index.get_standard_concept(tag, context) is None, context
        assert index.get_display_name(tag, context) is None, context


@pytest.mark.parametrize("tag, section, expected", [
    ("us-gaap:OtherBorrowings", "Current Liabilities", "ShortTermDebt"),
    ("us-gaap:OtherBorrowings", "Non-Current Liabilities", "LongTermDebt"),
    ("us-gaap:OtherBorrowings", "Current Assets", None),
    ("us-gaap:AdvancesFromFederalHomeLoanBanks", "Non-Current Liabilities", "LongTermDebt"),
    ("us-gaap:AdvancesFromFederalHomeLoanBanks", "Current Liabilities", "ShortTermDebt"),
    ("us-gaap:RestrictedCashAndCashEquivalents", "Current Assets", "RestrictedCashCurrent"),
    ("us-gaap:RestrictedCashAndCashEquivalents", "Non-Current Assets", "RestrictedCashNonCurrent"),
    ("us-gaap:RestrictedCashAndCashEquivalents", "Current Liabilities", None),
])
def test_a_classified_section_still_resolves(tag, section, expected):
    index = get_reverse_index()
    context = {"statement_type": "BalanceSheet", "section": section}
    assert index.get_standard_concept(tag, context) == expected
    assert index.get_display_name(tag, context) == (index.concept_to_display_name(expected) if expected else None)


def test_bad_context_is_a_useful_error():
    from edgar.exceptions import ValidationError
    with pytest.raises(ValidationError, match="context must be a dict"):
        get_reverse_index().get_standard_concept("us-gaap:OtherBorrowings", "Current Liabilities")


def test_pathfinder_fhlb_advances_under_long_term_debt_stay_long_term(pathfinder):
    """Pathfinder Bancorp FY2024 10-K 0000950170-25-047820, long-term borrowings note:
    "Total advances with FHLB" ($27,068,000 at 2024-12-31) rolls up to
    LongTermDebtNoncurrent. The parent is a classified ancestor even outside the
    balance sheet role."""
    role = next(meta for meta in pathfinder.get_all_statements()
                if "LongTermBorrowingsDetails" in meta["role"])
    data = pathfinder.get_statement(role["role"])
    std = pathfinder.standardization.standardize_statement_data(data, role["type"], use_cache=False)
    rows = [item for item in std
            if item["concept"] == "us-gaap_AdvancesFromFederalHomeLoanBanks" and not item.get("is_dimension")]
    assert len(rows) == 1
    assert rows[0]["label"] == "Total advances with FHLB"
    assert rows[0]["calculation_parent"] == "us-gaap_LongTermDebtNoncurrent"
    assert rows[0]["values"]["instant_2024-12-31"] == 27_068_000
    assert rows[0]["standard_concept"] == "LongTermDebt"


# --- 2. section from the calculation parent -------------------------------------

def _row(concept, parent, value=100):
    return {"concept": concept, "label": concept.split("_", 1)[1], "calculation_parent": parent,
            "values": {"instant_2025-12-31": value}, "statement_type": "BalanceSheet", "level": 2}


def _concepts(rows):
    return {item["concept"]: item.get("standard_concept") for item in standardize_statement(rows, None)}


@pytest.mark.parametrize("total, expected", [
    ("us-gaap_LiabilitiesNoncurrent", "LongTermDebt"),
    ("us-gaap_LiabilitiesCurrent", "ShortTermDebt"),
])
def test_fhlb_child_takes_the_side_of_its_parents_classified_ancestor(total, expected):
    """Synthetic chain: FHLB advances under OtherBorrowings under a classified total."""
    concepts = _concepts([
        _row("us-gaap_AdvancesFromFederalHomeLoanBanks", "us-gaap_OtherBorrowings"),
        _row("us-gaap_OtherBorrowings", total),
    ])
    assert concepts["us-gaap_AdvancesFromFederalHomeLoanBanks"] == expected
    assert concepts["us-gaap_OtherBorrowings"] == expected


def test_generic_total_is_not_a_side():
    concepts = _concepts([
        _row("us-gaap_AdvancesFromFederalHomeLoanBanks", "us-gaap_OtherBorrowings"),
        _row("us-gaap_OtherBorrowings", "us-gaap_Liabilities"),
    ])
    assert concepts == {"us-gaap_AdvancesFromFederalHomeLoanBanks": None, "us-gaap_OtherBorrowings": None}


def test_conflicting_ancestors_give_no_side():
    concepts = _concepts([
        _row("us-gaap_AdvancesFromFederalHomeLoanBanks", "us-gaap_OtherBorrowings"),
        _row("us-gaap_OtherBorrowings", "us-gaap_LiabilitiesCurrent"),
        _row("us-gaap_OtherBorrowings", "us-gaap_LiabilitiesNoncurrent"),
    ])
    assert concepts["us-gaap_AdvancesFromFederalHomeLoanBanks"] is None


def test_a_calculation_cycle_gives_no_side_and_terminates():
    concepts = _concepts([
        _row("us-gaap_AdvancesFromFederalHomeLoanBanks", "us-gaap_OtherBorrowings"),
        _row("us-gaap_OtherBorrowings", "us-gaap_AdvancesFromFederalHomeLoanBanks"),
    ])
    assert concepts == {"us-gaap_AdvancesFromFederalHomeLoanBanks": None, "us-gaap_OtherBorrowings": None}


@pytest.mark.parametrize("parent, expected", [
    ("us-gaap_LiabilitiesCurrent", "Current Liabilities"),
    ("us-gaap_OtherAssetsNoncurrent", "Non-Current Assets"),
    # 'othernoncurrentassets' contains 'currentassets'
    ("ifrs-full_OtherNoncurrentAssets", "Non-Current Assets"),
    # 'Current' inside ...CurrentAndNoncurrent is not a side
    ("us-gaap_OtherLiabilitiesCurrentAndNoncurrent", "Liabilities"),
    # ambiguous parent with no ancestor: its first candidate is not evidence
    ("us-gaap_OtherBorrowings", None),
    ("us-gaap_Assets", "Assets"),
])
def test_derive_section_from_parent(parent, expected):
    assert _derive_section_from_parent(parent, "BalanceSheet") == expected


def test_xom_deferred_tax_components_follow_their_noncurrent_total():
    """ExxonMobil FY2022 10-K 0000034088-23-000020, deferred income taxes note. The
    components sat under DeferredIncomeTaxLiabilities, which maps to both sides; its
    first candidate made PP&E current while the total itself resolved noncurrent."""
    xbrl = XBRL.from_directory(Path(__file__).parents[2] / "fixtures" / "xbrl" / "xom" / "10k_2023")
    role = "http://www.exxonmobil.com/role/IncomeAndOtherTaxesDeferredIncomeTaxesAssetsAndLiabilitiesDetails"
    std = xbrl.standardization.standardize_statement_data(xbrl.get_statement(role), "Disclosures", use_cache=False)
    rows = {item["concept"]: item for item in std if not item.get("is_dimension")}
    ppe = rows["us-gaap_DeferredTaxLiabilitiesPropertyPlantAndEquipment"]
    assert ppe["values"]["instant_2022-12-31"] == 25_607_000_000
    assert ppe["standard_concept"] == "DeferredTaxNonCurrentLiabilities"
    assert rows["us-gaap_DeferredIncomeTaxLiabilities"]["standard_concept"] == "DeferredTaxNonCurrentLiabilities"
    assert rows["us-gaap_DeferredTaxAssetsOther"]["standard_concept"] == "DeferredTaxNoncurrentAssets"


# --- 3. stitching: restricted-cash aggregate vs current portion ------------------

def _stmt(date, rows):
    pid = f"instant_{date}"
    return {"statement_type": "BalanceSheet",
            "periods": {pid: {"label": date}},
            "data": [{"concept": c, "label": label, "level": 1, "is_abstract": False, "is_total": False,
                      "calculation_parent": "us-gaap_AssetsCurrent",
                      "values": {pid: v}, "decimals": {pid: 0}}
                     for c, label, v in rows]}


def _stitched(statements):
    out = StatementStitcher().stitch_statements(statements)
    return {r["concept"]: r["values"] for r in out["statement_data"] if r["concept"]}


def test_restricted_cash_aggregate_and_current_portion_stay_separate():
    """Synthetic amounts: 120 aggregate at 2025-12-31, 80 current-only at 2024-12-31,
    no common period. Both resolve RestrictedCashCurrent under current assets."""
    rows = _stitched([
        _stmt("2025-12-31", [("us-gaap_RestrictedCashAndCashEquivalents", "Restricted cash and cash equivalents", 120)]),
        _stmt("2024-12-31", [("us-gaap_RestrictedCashAndCashEquivalentsAtCarryingValue", "Restricted cash, current", 80)]),
    ])
    assert rows["us-gaap_RestrictedCashAndCashEquivalents"] == {"instant_2025-12-31": 120}
    assert rows["us-gaap_RestrictedCashAndCashEquivalentsAtCarryingValue"] == {"instant_2024-12-31": 80}


def test_restricted_cash_scopes_stay_separate_even_when_a_common_period_agrees():
    """Name containment is not identity. (An identical caption with an agreeing
    nonzero amount is a retag and merges by label, GH #1802; that is not this path.)"""
    later = _stmt("2025-12-31", [("us-gaap_RestrictedCashAndCashEquivalents", "Restricted cash and cash equivalents", 120)])
    later["data"][0]["values"]["instant_2024-12-31"] = 80
    rows = _stitched([
        later,
        _stmt("2024-12-31", [("us-gaap_RestrictedCashAndCashEquivalentsAtCarryingValue", "Restricted cash, current", 80)]),
    ])
    assert rows["us-gaap_RestrictedCashAndCashEquivalents"] == {"instant_2025-12-31": 120}
    assert rows["us-gaap_RestrictedCashAndCashEquivalentsAtCarryingValue"] == {"instant_2024-12-31": 80}


def test_restricted_cash_scope():
    scope = StatementStitcher._restricted_cash_scope
    assert scope("RestrictedCashAndCashEquivalents") == "aggregate"
    assert scope("RestrictedCash") == "aggregate"
    assert scope("RestrictedCashAndCashEquivalentsAtCarryingValue") == "current"
    assert scope("RestrictedCashCurrent") == "current"
    assert scope("RestrictedCashAndCashEquivalentsNoncurrent") == "noncurrent"
    assert scope("CashAndCashEquivalentsAtCarryingValue") is None


def test_ordinary_cash_without_common_period_stays_separate_control():
    """GH #1685's guard, unchanged."""
    rows = _stitched([
        _stmt("2023-12-31", [("us-gaap_CashAndCashEquivalentsAtCarryingValue", "Cash and cash equivalents", 120)]),
        _stmt("2022-12-31", [("us-gaap_CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
                              "Cash, cash equivalents and restricted cash", 130)]),
    ])
    assert rows["us-gaap_CashAndCashEquivalentsAtCarryingValue"] == {"instant_2023-12-31": 120}
    assert rows["us-gaap_CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"] == {"instant_2022-12-31": 130}


def test_same_definition_name_variants_still_merge_control():
    rows = _stitched([
        _stmt("2025-12-31", [("us-gaap_LongTermDebtNoncurrent", "Long-term debt, net of current portion", 500)]),
        _stmt("2024-12-31", [("us-gaap_LongTermDebt", "Long-term debt", 450)]),
    ])
    assert len(rows) == 1
    assert next(iter(rows.values())) == {"instant_2025-12-31": 500, "instant_2024-12-31": 450}
