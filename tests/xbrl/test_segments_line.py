"""StatementLineItem.breakdown(): drill from a statement line to its segments.

Design: edgar/xbrl/design/segments-breakdown-design.md (section 2, step 2).

Every amount asserted here was read from the filing's own XBRL instance (verbatim, gzipped
under tests/fixtures/xbrl_gz; see its README for accession numbers):

    UNH 10-K FY2025   0000731766-26-000062   revenue 447,567M; total assets 309,581M
    JNJ 10-Q Q3 2026  0000200406-26-000197   sales 25,399M (Q3) and 74,771M (nine months)
    PGR 10-K FY2025   0000080661-26-000086   Total revenues 87,671M is not tagged by segment;
                                             net premiums earned 81,661M is
    PNC 10-K FY2025   0000713676-26-000020   segment net income sums to 10,963M; no consolidated fact
"""
import functools
import gzip
import inspect
import textwrap
from pathlib import Path

import pytest

from edgar.exceptions import SegmentDataNotFoundError, ValidationError
from edgar.xbrl import XBRL
from edgar.xbrl.segments import breakdown
from edgar.xbrl.statements import StatementLineItem

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[1] / "fixtures" / "xbrl_gz"
M = 1_000_000
JNJ_SALES = "Sales to customers (Note 9)"


def _fixture(directory):
    @pytest.fixture(scope="module")
    def load(tmp_path_factory):
        dest = tmp_path_factory.mktemp(directory.replace("/", "_"))
        for gz in (FIXTURES / directory).glob("*.gz"):
            (dest / gz.name[:-3]).write_bytes(gzip.decompress(gz.read_bytes()))
        return functools.lru_cache(maxsize=1)(lambda: XBRL.from_directory(dest))
    return load


unh = _fixture("unh/10k_2025")
jnj_q = _fixture("jnj/10q_202609")
pgr = _fixture("pgr/10k_2025")
pnc = _fixture("pnc/10k_2025")


def _amount(bd, member, period):
    rows = [r for r in bd.rows if r.member == member]
    assert len(rows) == 1, [(r.label, r.parent) for r in rows]
    return rows[0].amounts[period]


# ---------------------------------------------------------------------------
# Ground truth
# ---------------------------------------------------------------------------

def test_revenue_line_breaks_down_like_the_segment_note(unh):
    x = unh()
    bd = x.statements.income_statement()["Total revenues"].breakdown("segment")
    assert bd.concept == "us-gaap:Revenues"
    assert bd.periods == ("2025-12-31", "2024-12-31", "2023-12-31")
    assert bd.total("FY2025") == 447_567 * M
    assert bd.reconciliation["2025-12-31"].status == "tie_with_reconciling"
    same = breakdown(x, "us-gaap:Revenues")
    assert [(r.member, r.amounts) for r in bd.rows] == [(r.member, r.amounts) for r in same.rows]


def test_balance_sheet_line_uses_the_statement_columns(unh):
    """The row has values for three year-ends; the statement shows two, newest first."""
    bd = unh().statements.balance_sheet()["Total assets"].breakdown()
    assert bd.concept == "us-gaap:Assets"
    assert bd.periods == ("2025-12-31", "2024-12-31")
    assert bd.total() == 309_581 * M
    assert _amount(bd, "unh:UnitedhealthcareMember", "2025-12-31") == 124_051 * M
    assert bd.reconciliation["2025-12-31"].ok


def test_ten_q_line_shows_quarter_and_year_to_date_together(jnj_q):
    bd = jnj_q().statements.income_statement()[JNJ_SALES].breakdown()
    assert [bd.period_labels[c] for c in bd.periods] == ["Q3 FY2026", "Q3 FY2025", "YTD FY2026", "YTD FY2025"]
    # The quarter and the year to date end on the same day: the year to date is named by its key.
    assert bd.periods[0] == "2026-09-27"
    assert bd.periods[2] == "duration_2025-12-29_2026-09-27"
    assert bd.total("Q3 FY2026") == 25_399 * M
    assert bd.total("YTD FY2026") == 74_771 * M
    assert _amount(bd, "jnj:InnovativeMedicineMember", "2026-09-27") == 16_757 * M
    assert _amount(bd, "jnj:MedTechMember", "duration_2025-12-29_2026-09-27") == 26_204 * M
    assert {rec.status for rec in bd.reconciliation.values()} == {"tie"}


def test_line_period_argument_overrides_the_statement_columns(jnj_q):
    bd = jnj_q().statements.income_statement()[JNJ_SALES].breakdown(period="YTD")
    assert [bd.period_labels[c] for c in bd.periods] == ["YTD FY2026", "YTD FY2025"]
    assert bd.total() == 74_771 * M


def test_search_results_carry_the_statement_columns(unh):
    item = unh().statements.balance_sheet().search("total assets")[0]
    assert item.breakdown().periods == ("2025-12-31", "2024-12-31")


# ---------------------------------------------------------------------------
# A line whose concept is not tagged by segment
# ---------------------------------------------------------------------------

def test_related_concept_is_named_not_substituted(pgr):
    """Progressive tags earned premiums by segment, not total revenues: a different amount."""
    inc = pgr().statements.income_statement()
    with pytest.raises(SegmentDataNotFoundError) as err:
        inc["Total revenues"].breakdown()
    reason = err.value.reason
    assert reason.startswith("us-gaap:Revenues is not tagged on the segment axis")
    assert "us-gaap:PremiumsEarnedNet (81,661M; this line is 87,671M)" in reason
    assert "Financials.breakdown('us-gaap:PremiumsEarnedNet')" in reason
    # That concept's own line breaks down.
    assert inc["Net premiums earned"].breakdown().total() == 81_661 * M


def test_line_not_tagged_by_segment_raises(unh):
    with pytest.raises(SegmentDataNotFoundError, match="PolicyholderBenefitsAndClaimsIncurredNet is not tagged"):
        unh().statements.income_statement()["Medical costs"].breakdown()


def test_heading_raises(unh):
    with pytest.raises(ValidationError, match="'Revenues:' is a heading with no values"):
        unh().statements.income_statement()["Revenues:"].breakdown()


def test_member_row_raises_as_a_cross_cut(unh):
    with pytest.raises(ValidationError, match=r"one member of an axis \(srt:ProductOrServiceAxis = Products\)"):
        unh().statements.income_statement()["Products"].breakdown()


def test_line_without_xbrl_raises():
    row = type("Row", (), {"label": "Revenue", "metadata": {"concept": "us-gaap_Revenues"},
                           "is_abstract": False, "is_dimension": False})()
    with pytest.raises(SegmentDataNotFoundError, match="has no XBRL"):
        StatementLineItem(row, None).breakdown()


# ---------------------------------------------------------------------------
# The engine's list of periods
# ---------------------------------------------------------------------------

def test_listed_periods_keep_their_order(unh):
    bd = breakdown(unh(), "us-gaap:Revenues", period=["FY2023", "FY2025"])
    assert bd.periods == ("2023-12-31", "2025-12-31")


def test_listed_period_without_segment_facts_is_skipped_with_a_warning(unh):
    bd = breakdown(unh(), "us-gaap:Revenues", period=["FY2025", "FY1999"])
    assert bd.periods == ("2025-12-31",)
    assert any("No segment facts for FY1999; not shown" in w for w in bd.warnings)


def test_listed_periods_none_usable_raises(unh):
    with pytest.raises(SegmentDataNotFoundError, match="none of the periods FY1999 carries segment facts"):
        breakdown(unh(), "us-gaap:Revenues", period=["FY1999"])
    with pytest.raises(ValidationError, match="period list is empty"):
        breakdown(unh(), "us-gaap:Revenues", period=[])


def test_listed_columns_do_not_depend_on_order(jnj_q):
    """The quarter keeps the end date as its column whichever way round the list is."""
    q = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
    for periods in (["Q3 FY2026", "YTD FY2026"], ["YTD FY2026", "Q3 FY2026"]):
        bd = breakdown(jnj_q(), q, period=periods)
        assert bd.total("2026-09-27") == 25_399 * M
        assert bd.total("duration_2025-12-29_2026-09-27") == 74_771 * M


def test_ytd_inside_a_list_means_the_year_to_date_periods(jnj_q):
    q = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
    bd = breakdown(jnj_q(), q, period=["YTD"])
    assert [bd.period_labels[c] for c in bd.periods] == ["YTD FY2026", "YTD FY2025"]


# ---------------------------------------------------------------------------
# Reconciling to the statement line when the filing has no consolidated fact
# ---------------------------------------------------------------------------

def test_target_is_used_only_without_a_consolidated_fact(pnc, unh):
    key = "duration_2025-01-01_2025-12-31"
    plain = breakdown(pnc(), "us-gaap:NetIncomeLoss", period=[key])
    assert plain.reconciliation["2025-12-31"].status == "not_checkable"
    assert plain.total() == 10_963 * M                        # the sum of rows
    # A statement line showing 11,000M: the rows are checked against it and the gap shown.
    bd = breakdown(pnc(), "us-gaap:NetIncomeLoss", period=[key], targets={key: 11_000 * M})
    rec = bd.reconciliation["2025-12-31"]
    assert rec.status == "unexplained" and rec.consolidated == 11_000 * M
    assert rec.residual == 37 * M
    assert bd.total() == 11_000 * M
    assert any("reconciled to the statement line's value" in w for w in bd.warnings)
    tied = breakdown(pnc(), "us-gaap:NetIncomeLoss", period=[key], targets={key: 10_963 * M})
    assert tied.reconciliation["2025-12-31"].status == "tie"
    # A filed consolidated fact always wins over a target.
    unh_key = "duration_2025-01-01_2025-12-31"
    rev = breakdown(unh(), "us-gaap:Revenues", period=[unh_key], targets={unh_key: 1.0})
    assert rev.total() == 447_567 * M


def test_ifrs_mapping_keys_reduce_to_local_names():
    from edgar.xbrl.segments.line import _local
    assert [_local(k) for k in ("Revenues", "ifrs-full_Revenue", "ifrs:Assets")] == ["Revenues", "Revenue", "Assets"]


# ---------------------------------------------------------------------------
# The documented example
# ---------------------------------------------------------------------------

def test_documented_example_runs(unh):
    doc = inspect.getdoc(StatementLineItem.breakdown)
    block = doc.split("Example (UnitedHealth FY2025 10-K, 0000731766-26-000062):", 1)[1]
    code = textwrap.dedent("\n".join(line for line in block.splitlines() if line.strip()))
    namespace = {"income_statement": unh().statements.income_statement()}
    exec(compile(code, "<StatementLineItem.breakdown docstring>", "exec"), namespace)  # noqa: S102
    assert namespace["total"] == 447_567_000_000
    assert namespace["status"] == "tie_with_reconciling"
