"""Segment breakdown engine: values, hierarchy and reconciliation on real 10-K XBRL.

Design: edgar/xbrl/design/segments-breakdown-design.md (sections 2, 5, 6, 8, 9, 10).

Every amount asserted here was read from the filing's own XBRL instance (verbatim, gzipped
under tests/fixtures/xbrl_gz; see its README for accession numbers):

    MSFT 10-K FY2026  0001193125-26-323660   flat tie; overlapping product axis
    JNJ  10-K FY2025  0000200406-26-000016   subsegment axis; stale member
    UNH  10-K FY2025  0000731766-26-000062   presentation tree; reconciling rows
    CAT  10-K FY2025  0000018230-26-000008   one basis per period; aggregation member
    XOM  10-K FY2025  0000034088-26-000045   split summing over geography
    PGR  10-K FY2025  0000080661-26-000086   qualifier axis
    WFC  10-K FY2025  0000072971-26-000133   false-tie guard
    SO   10-K FY2025  0000092122-26-000006   alias dedupe; eliminations inside a group
"""
import gzip
import inspect
import textwrap
from pathlib import Path

import pandas as pd
import pytest

from edgar.exceptions import NotFoundError, SegmentDataNotFoundError, ValidationError
from edgar.financials import Financials
from edgar.xbrl import XBRL
from edgar.xbrl.segments.axes import CONSOLIDATION_AXIS, OPERATING_SEGMENTS, SEGMENT_AXIS, STANDARD_RECONCILING_MEMBERS, dim_column
from edgar.xbrl.segments.hierarchy import classify_tops
from edgar.xbrl.segments.models import Breakdown
from edgar.xbrl.segments.periods import DocumentContext, reporting_periods
from edgar.xbrl.segments.reconcile import Tolerance
from edgar.xbrl.segments.values import MemberValues, PeriodFacts, _is_split

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[1] / "fixtures" / "xbrl_gz"
M = 1_000_000


def _load(tmp_path_factory, directory):
    dest = tmp_path_factory.mktemp(directory.replace("/", "_"))
    for gz in (FIXTURES / directory).glob("*.gz"):
        (dest / gz.name[:-3]).write_bytes(gzip.decompress(gz.read_bytes()))
    return XBRL.from_directory(dest)


def _fixture(directory):
    @pytest.fixture(scope="module")
    def load(tmp_path_factory):
        return _load(tmp_path_factory, directory)
    return load


msft = _fixture("msft/10k_2026")
jnj = _fixture("jnj/10k_2025")
unh = _fixture("unh/10k_2025")
cat = _fixture("cat/10k_2025")
xom = _fixture("xom/10k_2025")
pgr = _fixture("pgr/10k_2025")
wfc = _fixture("wfc/10k_2025")
so = _fixture("so/10k_2025")
pbhc = _fixture("pbhc/10k_2024")
csx = _fixture("csx/10k_2025")
hlt = _fixture("hlt/10k_2025")


def _row(bd, member, parent="any"):
    rows = [r for r in bd.rows if r.member == member and (parent == "any" or r.parent == parent)]
    assert len(rows) == 1, f"{member}: {[(r.label, r.parent) for r in rows]}"
    return rows[0]


def _level0(bd, period):
    return sum(r.amounts[period] or 0 for r in bd.rows if r.level == 0)


# ---------------------------------------------------------------------------
# Ground truth per filer (design §10)
# ---------------------------------------------------------------------------

def test_msft_flat_tie(msft):
    bd = Financials(msft).breakdown("Revenue", by="segment")
    assert bd.concept == "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
    assert bd.periods == ("2026-06-30", "2025-06-30", "2024-06-30")
    assert [bd.period_labels[p] for p in bd.periods] == ["FY2026", "FY2025", "FY2024"]
    assert _row(bd, "msft:IntelligentCloudMember").amounts["2026-06-30"] == 137_791 * M
    assert _row(bd, "msft:ProductivityAndBusinessProcessesMember").amounts["2025-06-30"] == 120_810 * M
    assert bd.total("FY2026") == 331_839 * M
    for p in bd.periods:
        assert bd.reconciliation[p].status == "tie"
        assert bd.reconciliation[p].rows_used == ()


def test_jnj_subsegments_sum_to_innovative_medicine(jnj):
    bd = Financials(jnj).breakdown("Revenue")
    im = _row(bd, "jnj:InnovativeMedicineMember")
    assert im.role == "subtotal" and im.level == 0
    assert im.amounts["2025-12-28"] == 60_401 * M
    parts = [r for r in bd.rows if r.parent == "jnj:InnovativeMedicineMember"]
    assert [r.label for r in parts] == ["Oncology", "Immunology", "Neuroscience",
                                        "Pulmonary Hypertension", "Infectious Diseases",
                                        "Cardiovascular/Metabolism/Other"]
    assert all(r.level == 1 and r.role == "segment" and r.method == "subsegment axis" for r in parts)
    assert sum(r.amounts["2025-12-28"] for r in parts) == 60_401 * M
    assert _row(bd, "jnj:OncologyMember").amounts["2025-12-28"] == 25_380 * M
    assert bd.total("FY2025") == 94_193 * M
    assert bd.reconciliation["2025-12-28"].status == "tie"
    # The stale Pharmaceutical member carries only product x subsegment facts: no row, a note.
    assert not [r for r in bd.rows if r.member == "jnj:PharmaceuticalMember"]
    assert any("Pharmaceutical" in w for w in bd.warnings)


def test_unh_presentation_tree_and_reconciling_rows(unh):
    bd = Financials(unh).breakdown("Revenue")
    fy = "2025-12-31"
    optum = _row(bd, "unh:TotalOptumMember")
    assert (optum.role, optum.level, optum.amounts[fy]) == ("subtotal", 0, 270_620 * M)
    kids = [r for r in bd.rows if r.parent == "unh:TotalOptumMember"]
    assert {r.member: r.amounts[fy] for r in kids if r.role == "segment"} == {
        "unh:OptumhealthMember": 101_957 * M,
        "unh:OptuminsightMember": 19_417 * M,
        "unh:OptumrxMember": 154_726 * M,
    }
    # Optum's own intersegment elimination closes the gap between its parts and its total.
    elim = [r for r in kids if r.role == "reconciling"]
    assert [(r.member, r.amounts[fy]) for r in elim] == [("us-gaap:IntersegmentEliminationMember", -5_480 * M)]

    rec = bd.reconciliation[fy]
    assert rec.status == "tie_with_reconciling"
    assert rec.rows_used == ("us-gaap:CorporateNonSegmentMember",)
    assert _row(bd, "us-gaap:CorporateNonSegmentMember").amounts[fy] == -167_956 * M

    # The design's sum table (§2): only level 0 is safe to sum.
    df = bd.to_dataframe()
    assert df[fy].sum() == 718_187 * M
    assert df[df.role == "segment"][fy].sum() == 621_003 * M
    assert df[df.level == 0][fy].sum() == 447_567 * M
    assert bd.total() == 447_567 * M
    assert bd.total("FY2024") == 400_278 * M


def test_cat_one_basis_per_period(cat):
    """Invariant 2: Power & Energy has a plain external-revenue fact ($27,143M) beside the
    including-intersegment basis every other segment uses; the basis value is taken."""
    bd = Financials(cat).breakdown("us-gaap:Revenues")
    fy = "2025-12-31"
    pe = _row(bd, "cat:PowerEnergyMember")
    assert pe.amounts[fy] == 32_201 * M
    assert pe.amounts[fy] != 27_143 * M
    assert {r.method for r in bd.rows if r.role in ("segment", "subtotal")} == {
        "ConsolidationItems=OperatingSegments"}
    agg = _row(bd, "us-gaap:ReportableSegmentAggregationBeforeOtherOperatingSegmentMember")
    assert (agg.role, agg.amounts[fy]) == ("subtotal", 73_955 * M)
    rec = bd.reconciliation[fy]
    assert rec.status == "tie_with_reconciling"
    assert set(rec.rows_used) == {"us-gaap:AllOtherSegmentsMember",
                                  "cat:EliminationsAndReconcilingItemsMember"}
    assert _level0(bd, fy) == 67_589 * M == bd.total("FY2025")


def test_xom_split_summing_over_geography(xom):
    bd = Financials(xom).breakdown("Revenue")
    fy = "2025-12-31"
    upstream = _row(bd, "xom:UpstreamMember")
    assert upstream.amounts[fy] == (51_489 + 55_662) * M
    assert upstream.method.startswith("sum over StatementGeographicalAxis (2 parts")
    rec = bd.reconciliation[fy]
    assert rec.status == "tie_with_reconciling"
    assert set(rec.rows_used) == {"us-gaap:CorporateNonSegmentMember",
                                  "us-gaap:IntersegmentEliminationMember"}
    assert bd.total("FY2025") == 332_238 * M
    assert _level0(bd, fy) == 332_238 * M


def test_pgr_qualifier_axis(pgr):
    bd = Financials(pgr).breakdown("Revenue")
    fy = "2025-12-31"
    assert bd.concept == "us-gaap:PremiumsEarnedNet"
    assert bd.basis[fy] == "ConsolidationItems=OperatingSegments, ProductOrService=UnderwritingOperations"
    segs = {r.member: r.amounts[fy] for r in bd.rows if r.role == "segment"}
    assert segs == {"pgr:PersonalLinesSegmentMember": 70_778 * M,
                    "pgr:CommercialLinesSegmentMember": 10_881 * M,
                    "pgr:OtherIndemnityMember": 2 * M}
    assert bd.reconciliation[fy].status == "tie"
    assert bd.total("FY2025") == 81_661 * M


def test_wfc_corporate_and_investment_banking_is_a_segment(wfc):
    """Invariant 1: a name containing 'Corporate' says nothing about a member's role.

    A name pattern once classed WFC's Corporate & Investment Banking segment as a
    reconciling item and the remaining numbers happened to add up: a false tie.
    """
    bd = Financials(wfc).breakdown("Revenue")
    fy = "2025-12-31"
    assert bd.concept == "us-gaap:RevenuesNetOfInterestExpense"
    segs = {r.member: r.amounts[fy] for r in bd.rows if r.role == "segment"}
    assert segs == {"wfc:ConsumerBankingAndLendingMember": 37_362 * M,
                    "wfc:CommercialBankingMember": 11_978 * M,
                    "wfc:CorporateAndInvestmentBankingMember": 19_232 * M,
                    "wfc:WealthAndInvestmentManagementMember": 16_328 * M}
    rec = bd.reconciliation[fy]
    assert rec.status == "tie_with_reconciling"
    assert rec.rows_used == ("us-gaap:CorporateNonSegmentMember", "us-gaap:IntersegmentEliminationMember")
    for r in bd.rows:
        if r.role == "reconciling":
            assert r.member in STANDARD_RECONCILING_MEMBERS or r.method == "consolidation item"
    assert bd.total("FY2025") == 83_699 * M


def test_so_alias_dropped_and_group_eliminations(so):
    bd = Financials(so).breakdown("Revenue")
    fy = "2025-12-31"
    # so:ElectricUtilitiesMember repeats the Electric Utilities group's amount; it is left out.
    assert not [r for r in bd.rows if r.member == "so:ElectricUtilitiesMember"]
    assert any("so:ElectricUtilitiesMember" in w and "left out" in w for w in bd.warnings)
    group = "so:TraditionalElectricOperatingCompaniesAndSouthernPowerMember"
    assert _row(bd, group).amounts[fy] == 23_777 * M
    inside = {r.member: (r.role, r.amounts[fy]) for r in bd.rows if r.parent == group}
    assert inside == {"so:TraditionalElectricOperatingCompaniesMember": ("segment", 22_056 * M),
                      "so:SouthernPowerMember": ("segment", 2_198 * M),
                      "us-gaap:IntersegmentEliminationMember": ("reconciling", -477 * M)}
    assert bd.reconciliation[fy].status == "tie_with_reconciling"
    assert _level0(bd, fy) == 29_553 * M == bd.total()


# ---------------------------------------------------------------------------
# Invariants (design §5) not covered above
# ---------------------------------------------------------------------------

def _period_facts(xbrl, concept, start, end):
    frame = xbrl.facts.query().with_dimensions().to_dataframe()
    dims = [c for c in frame.columns if c.startswith("dim_")]
    rows = frame[(frame.concept == concept) & frame.numeric_value.notna()
                 & (frame.period_start == start) & (frame.period_end == end)]
    return PeriodFacts(rows, dims)


def test_msft_product_axis_is_not_a_split(msft):
    """Invariant 3: MSFT's ProductOrServiceAxis holds two overlapping classifications
    (product/service, and the product lines), each adding to the $331,839M total."""
    pf = _period_facts(msft, "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
                       "2025-07-01", "2026-06-30")
    total = pf.consolidated().value
    assert total == 331_839 * M
    tol = Tolerance(pf.decimals())
    mv = MemberValues()
    assert _is_split(pf, "srt:ProductOrServiceAxis", mv, total, tol) is False
    assert _is_split(pf, "srt:StatementGeographicalAxis", mv, total, tol) is True


def test_nesting_is_never_inferred_from_values():
    """Invariant 4: a top-level member equal to the sum of others is a subtotal and is left
    out; the others stay at the top level rather than being nested under it."""
    mv = MemberValues(amounts={"x:A": 60.0, "x:B": 40.0, "x:AandB": 100.0, "x:C": 5.0},
                      methods={m: "basis" for m in ("x:A", "x:B", "x:AandB", "x:C")})
    tops = classify_tops({}, mv, ["x:A", "x:B", "x:AandB", "x:C"], Tolerance([0]))
    assert tops.segments == ["x:A", "x:B", "x:C"]
    assert tops.subtotals == {"x:AandB": ["x:A", "x:B"]}
    assert tops.children == {}


def test_msft_segments_have_no_invented_parents(msft):
    bd = Financials(msft).breakdown("Revenue")
    assert {(r.level, r.parent, r.role) for r in bd.rows} == {(0, None, "segment")}


def _synthetic(values, decimals="-6"):
    """A one-period facts frame: consolidated amount first, then segment amounts."""
    seg_col, ci_col = dim_column(SEGMENT_AXIS), dim_column(CONSOLIDATION_AXIS)
    records = []
    for member, value in values.items():
        rec = {"numeric_value": value, "decimals": decimals, seg_col: None, ci_col: None}
        if member.startswith("CI:"):
            rec[ci_col] = member[3:]
        elif member != "total":
            rec[seg_col] = member
            rec[ci_col] = OPERATING_SEGMENTS
        records.append(rec)
    return PeriodFacts(pd.DataFrame(records), [seg_col, ci_col])


def _reconcile(pf):
    from edgar.xbrl.segments import _Labels, _period_rows_and_reconciliation, _Run
    from edgar.xbrl.segments.periods import ReportingPeriod
    from edgar.xbrl.segments.values import value_members

    class _NoCatalog:
        element_catalog = {}

    order = [f.segment for f in pf.segment_facts()]
    tol = Tolerance(pf.decimals())
    total = pf.consolidated().value
    mv = value_members(pf, order, total, tol)
    period = ReportingPeriod("duration_2025-01-01_2025-12-31", "2025-12-31", "FY2025",
                             "2025-01-01", "2025-12-31", "annual")
    labels = _Labels(_NoCatalog(), pd.DataFrame())
    return _period_rows_and_reconciliation(pf, mv, {}, order, total, tol, period, labels, _Run(None))


def test_unexplained_gap_is_an_explicit_row():
    """Invariant 5: a residual nothing closes becomes an 'unexplained' row, and the
    level-0 rows still add up to the consolidated amount."""
    pf = _synthetic({"total": 1_000 * M, "x:A": 600 * M, "x:B": 300 * M})
    rows, rec = _reconcile(pf)
    assert rec.status == "unexplained"
    assert rec.rows_used == ()
    assert rec.residual == 100 * M          # consolidated less segments: the row's sign
    unexplained = [r for r in rows if r["role"] == "unexplained"]
    assert [r["value"] for r in unexplained] == [rec.residual]
    assert rec.describe() == "+100,000,000 unexplained (shown as a row)"
    assert sum(r["value"] for r in rows if r["level"] == 0) == 1_000 * M


def test_rows_used_names_the_closing_rows():
    pf = _synthetic({"total": 1_000 * M, "x:A": 600 * M, "x:B": 450 * M,
                     "CI:us-gaap:IntersegmentEliminationMember": -50 * M})
    rows, rec = _reconcile(pf)
    assert rec.status == "tie_with_reconciling"
    assert rec.rows_used == ("us-gaap:IntersegmentEliminationMember",)
    assert [r["member"] for r in rows if r["role"] == "reconciling"] == [
        "us-gaap:IntersegmentEliminationMember"]


def test_tolerance_comes_from_decimals_not_a_percentage():
    """Invariant 6: a $17M gap on $1T of revenue is 0.0017%, inside any percentage
    tolerance, but far outside half a rounding unit of $1M facts."""
    tol = Tolerance([-6])
    assert tol.unit == 1 * M
    assert tol(1_000_000 * M, 1_000_001 * M, 2)          # rounding: two $0.5M halves
    assert not tol(1_000_000 * M, 1_000_017 * M, 4)
    gap = _synthetic({"total": 1_000_017 * M, "x:A": 600_000 * M, "x:B": 400_000 * M})
    _, rec = _reconcile(gap)
    assert rec.status == "unexplained"
    assert rec.residual == 17 * M
    rounding = _synthetic({"total": 1_000_001 * M, "x:A": 600_000 * M, "x:B": 400_000 * M})
    assert _reconcile(rounding)[1].status == "tie"
    exact = Tolerance([])  # INF decimals: exact amounts
    assert exact.unit == 0 and not exact(100.0, 101.0, 2)


# ---------------------------------------------------------------------------
# Periods (design §8)
# ---------------------------------------------------------------------------

def _period_frame(periods):
    return pd.DataFrame([{"period_type": "duration", "period_start": s, "period_end": e,
                          "period_instant": None, "_segment_member": m}
                         for s, e, m in periods])


def test_ten_q_periods_grouped_by_rank_not_fixed_windows():
    """A 52/53-week 10-Q (COST-like): 83-day quarters, 251-day year-to-date. A future-dated
    fact and a period with no consolidated fact are not reporting periods."""
    doc = DocumentContext(end=pd.Timestamp("2026-05-10").date(), fiscal_year=2026,
                          fiscal_period="Q3", document_type="10-Q", entity_name="X")
    consolidated = _period_frame([("2026-02-17", "2026-05-10", None), ("2025-02-17", "2025-05-11", None),
                                  ("2025-09-01", "2026-05-10", None), ("2024-09-02", "2025-05-11", None),
                                  ("2026-05-11", "2026-08-30", None)])
    segments = _period_frame([("2026-02-17", "2026-05-10", "x:A"), ("2025-02-17", "2025-05-11", "x:A"),
                              ("2025-09-01", "2026-05-10", "x:A"), ("2024-09-02", "2025-05-11", "x:A"),
                              ("2026-05-11", "2026-08-30", "x:A"), ("2026-03-01", "2026-03-30", "x:A")])
    groups = reporting_periods(segments, consolidated, segments, doc)
    assert [(p.column, p.label) for p in groups["default"]] == [("2026-05-10", "Q3 FY2026"),
                                                                ("2025-05-11", "Q3 FY2025")]
    assert [(p.column, p.label) for p in groups["ytd"]] == [("2026-05-10", "YTD FY2026"),
                                                            ("2025-05-11", "YTD FY2025")]
    assert all(p.end <= "2026-05-10" for p in groups["all"])


def test_period_argument_selects_one_period(unh):
    bd = Financials(unh).breakdown("Revenue", period="FY2024")
    assert bd.periods == ("2024-12-31",)
    assert bd.total() == 400_278 * M
    with pytest.raises(ValidationError, match="FY2019"):
        Financials(unh).breakdown("Revenue", period="FY2019")


# ---------------------------------------------------------------------------
# DataFrame contract, display, validate (design §2, §6)
# ---------------------------------------------------------------------------

def test_dataframe_column_contract(unh):
    bd = Financials(unh).breakdown("Revenue")
    df = bd.to_dataframe()
    assert list(df.columns) == ["label", "member", "parent", "level", "role", "method", "concept",
                                *bd.periods]
    assert len(df) == len(bd.rows) == 7
    assert set(df.role) == {"segment", "subtotal", "reconciling"}
    segs = bd.to_dataframe(roles="segment")
    assert list(segs.member) == ["unh:UnitedhealthcareMember", "unh:OptumhealthMember",
                                 "unh:OptuminsightMember", "unh:OptumrxMember"]
    assert len(bd.to_dataframe(roles=("segment", "reconciling"))) == 6
    with pytest.raises(ValidationError):
        bd.to_dataframe(roles="segments")


def test_tree_rich_display_and_validate(unh):
    bd = Financials(unh).breakdown("Revenue")
    tree = bd.tree
    assert [n.row.label for n in tree] == ["UnitedHealthcare", "Optum", "Corporate and Eliminations"]
    assert [n.row.label for n in tree[1].children] == ["Optum Health", "Optum Insight", "Optum Rx",
                                                       "Optum Eliminations"]
    text = repr(bd)
    assert "Corporate and Eliminations  (reconciling)" in text
    assert "(167,956)" in text and "447,567" in text
    report = bd.validate()
    assert report.ok
    assert "intersegment" in str(report)  # leaf segments sum to more than consolidated


# ---------------------------------------------------------------------------
# Silence checks (design §9)
# ---------------------------------------------------------------------------

def test_unknown_axis_alias_raises_validation_error(unh):
    with pytest.raises(ValidationError) as err:
        Financials(unh).breakdown("Revenue", by="segmnt")
    assert "segment" in err.value.suggestions


@pytest.mark.parametrize("alias, reason", [
    ("customer", "tagged almost only as a percentage of revenue"),
    ("subsegment", "shown under their reportable segment by by='segment'"),
])
def test_unsupported_aliases_say_why(unh, alias, reason):
    with pytest.raises(ValidationError, match="is not supported") as err:
        Financials(unh).breakdown("Revenue", by=alias)
    assert reason in str(err.value)
    assert err.value.suggestions == ["segment", "geography", "product", "industry"]


def test_cross_cut_is_not_supported_yet(unh):
    with pytest.raises(ValidationError, match="cross-cuts"):
        Financials(unh).breakdown("Revenue", by=["segment", "geography"])


def test_raw_segment_axis_qname_is_accepted(unh):
    bd = Financials(unh).breakdown("Revenue", by="us-gaap:StatementBusinessSegmentsAxis")
    assert bd.by == "segment" and bd.total() == 447_567 * M


def test_filing_without_segment_facts_raises(pbhc):
    with pytest.raises(SegmentDataNotFoundError) as err:
        Financials(pbhc).breakdown("Revenue")
    assert isinstance(err.value, NotFoundError)
    assert "segment axis" in str(err.value)
    assert "PATHFINDER BANCORP" in str(err.value)
    assert "srt:ProductOrServiceAxis" in err.value.views


def test_concept_without_facts_raises(unh):
    with pytest.raises(SegmentDataNotFoundError, match="us-gaap:NoSuchConcept"):
        Financials(unh).breakdown("us-gaap:NoSuchConcept")


# ---------------------------------------------------------------------------
# The documented example (Financials.breakdown docstring) runs as written
# ---------------------------------------------------------------------------

def test_documented_example_runs(unh):
    doc = inspect.getdoc(Financials.breakdown)
    block = doc.split("Example (UnitedHealth FY2025 10-K, 0000731766-26-000062):", 1)[1]
    block = block.split("Example (Accenture", 1)[0]
    code = textwrap.dedent("\n".join(line for line in block.splitlines() if line.strip()))
    namespace = {"fin": Financials(unh)}
    exec(compile(code, "<Financials.breakdown docstring>", "exec"), namespace)  # noqa: S102
    assert isinstance(namespace["bd"], Breakdown)
    assert namespace["consolidated"] == 447_567_000_000
    assert len(namespace["rows"]) == 7
    assert len(namespace["segments"]) == 4
    assert namespace["status"] == "tie_with_reconciling"


# ---------------------------------------------------------------------------
# Review fixes: precision, sign, needless rows, coincidences, periods
# ---------------------------------------------------------------------------

def test_duplicate_facts_keep_the_precise_one_and_tolerance_ignores_unsummed(csx):
    """CSX FY2025 (0000277948-26-000006) tags consolidated revenue twice for one context:
    14,092M at decimals -6 and 14.1B at -8. The precise one is the total, and the rounded
    duplicate does not widen the tolerance 100x."""
    bd = Financials(csx).breakdown("Revenue")
    rec = bd.reconciliation["2025-12-31"]
    assert bd.total("FY2025") == 14_092 * M
    assert rec.tolerance == bd.reconciliation["2024-12-31"].tolerance
    assert rec.tolerance < 3 * M


def test_unexplained_row_and_residual_share_one_sign(hlt):
    """HLT FY2025 (0001585689-26-000007): segments 4,808M against consolidated 12,039M."""
    bd = Financials(hlt).breakdown("Revenue")
    rec = bd.reconciliation["2025-12-31"]
    row = next(r for r in bd.rows if r.role == "unexplained")
    assert rec.status == "unexplained"
    assert rec.residual == row.amounts["2025-12-31"] == 7_231 * M
    assert rec.describe().startswith("+7,231,000,000")


def test_segments_that_tie_take_no_reconciling_rows():
    """1M apart with $1M rounding is a tie; two rows that net to -1M are not needed."""
    pf = _synthetic({"total": 1_000 * M, "x:A": 600 * M, "x:B": 401 * M,
                     "CI:us-gaap:CorporateNonSegmentMember": 3 * M,
                     "CI:us-gaap:IntersegmentEliminationMember": -4 * M})
    rows, rec = _reconcile(pf)
    assert rec.status == "tie"
    assert rec.rows_used == ()
    assert [r for r in rows if r["role"] == "reconciling"] == []


def test_a_segment_matching_others_by_coincidence_is_kept():
    """A = B + C by value, but leaving A out moves the sum away from the total."""
    names = ["x:A", "x:B", "x:C"]
    mv = MemberValues(amounts={"x:A": 1_200.0, "x:B": 500.0, "x:C": 700.0},
                      methods={m: "basis" for m in names})
    assert classify_tops({}, mv, names, Tolerance([0])).segments == ["x:B", "x:C"]
    tops = classify_tops({}, mv, names, Tolerance([0]), total=2_400.0)
    assert tops.segments == names and tops.subtotals == {}


def test_equal_split_parts_are_both_summed():
    """Two countries reporting the same amount are two amounts, not an alias."""
    from edgar.xbrl.segments.values import value_members
    seg_col, geo_col = dim_column(SEGMENT_AXIS), dim_column("srt:StatementGeographicalAxis")
    records = [{"numeric_value": 300.0, "decimals": "0", seg_col: None, geo_col: None}]
    for country in ("country:US", "country:CA"):
        records.append({"numeric_value": 150.0, "decimals": "0", seg_col: "x:A", geo_col: country})
    pf = PeriodFacts(pd.DataFrame(records), [seg_col, geo_col])
    mv = value_members(pf, ["x:A"], 300.0, Tolerance([0]))
    assert mv.amounts["x:A"] == 300.0


def _q_doc(fiscal_period, end="2026-06-30", document_type="10-Q"):
    return DocumentContext(end=pd.Timestamp(end).date(), fiscal_year=2026,
                           fiscal_period=fiscal_period, document_type=document_type, entity_name="X")


def test_ytd_is_the_group_ending_on_the_document_date_not_the_longest():
    """A Q2 10-Q that also tags a recast prior fiscal year: the six months are the YTD."""
    periods = [("2026-04-01", "2026-06-30", "x:A"), ("2026-01-01", "2026-06-30", "x:A"),
               ("2025-01-01", "2025-12-31", "x:A")]
    frame = _period_frame(periods)
    groups = reporting_periods(frame, frame, frame, _q_doc("Q2"))
    assert [p.key for p in groups["ytd"]] == ["duration_2026-01-01_2026-06-30"]
    assert "duration_2025-01-01_2025-12-31" not in [p.key for p in groups["default"] + groups["ytd"]]


def test_q1_year_to_date_is_the_quarter_and_missing_focus_follows_the_form():
    frame = _period_frame([("2026-01-01", "2026-03-31", "x:A"), ("2025-01-01", "2025-03-31", "x:A")])
    groups = reporting_periods(frame, frame, frame, _q_doc("Q1", end="2026-03-31"))
    assert groups["ytd"] == groups["default"] and len(groups["ytd"]) == 2
    assert not _q_doc(None).is_annual
    assert _q_doc(None, document_type="10-K").is_annual


def test_two_annual_periods_ending_the_same_day_get_distinct_columns():
    """A fiscal-year change: a full year and a short year both ending 2025-12-31."""
    doc = _q_doc("FY", end="2025-12-31", document_type="10-K")
    frame = _period_frame([("2025-01-01", "2025-12-31", "x:A"), ("2025-02-01", "2025-12-31", "x:A")])
    columns = [p.column for p in reporting_periods(frame, frame, frame, doc)["default"]]
    assert len(columns) == len(set(columns)) == 2


def test_periods_without_a_consolidated_fact_survive_distinct_nan_objects():
    """With no consolidated fact, the periods come from the segment facts. Under pandas 2 a
    duration's missing instant is a NaN object that is not the NaN in the groupby index, so
    tuple lookups never matched and every period was dropped (PNC's net income, 10-K 2025).
    Separate NaN objects in an object column reproduce that on any pandas version."""
    doc = _q_doc("FY", end="2025-12-31", document_type="10-K")
    segments = pd.DataFrame({
        "period_type": ["duration"] * 4,
        "period_start": ["2025-01-01", "2025-01-01", "2024-01-01", "2024-01-01"],
        "period_end": ["2025-12-31", "2025-12-31", "2024-12-31", "2024-12-31"],
        "period_instant": pd.Series([float("nan") for _ in range(4)], dtype=object),
        "_segment_member": ["x:A", "x:B", "x:A", "x:B"],
    })
    consolidated = segments.iloc[0:0]
    groups = reporting_periods(segments, consolidated, segments, doc)
    assert [p.key for p in groups["default"]] == ["duration_2025-01-01_2025-12-31",
                                                  "duration_2024-01-01_2024-12-31"]


def test_int_period_means_the_fiscal_year(unh):
    bd = Financials(unh).breakdown("Revenue", period=2024)
    assert bd.periods == ("2024-12-31",)
    assert Financials(unh).breakdown("Revenue").total(2025) == 447_567 * M


def test_a_member_keeps_one_shape_across_periods():
    """P's parts add up in FY2025 but not in FY2024: P is shown flat in both years, so its
    role is the same in every column and no child row stands without its parent."""
    from edgar.xbrl.segments import _consistent_run, _Labels
    from edgar.xbrl.segments.periods import ReportingPeriod

    class _NoCatalog:
        element_catalog = {}

    seg_col, ci_col = dim_column(SEGMENT_AXIS), dim_column(CONSOLIDATION_AXIS)
    amounts = {"2025": {"total": 1_000, "x:P": 600, "x:P1": 350, "x:P2": 250, "x:Q": 400},
               "2024": {"total": 900, "x:P": 500, "x:P1": 300, "x:P2": 100, "x:Q": 400}}
    records = []
    for year, values in amounts.items():
        for member, value in values.items():
            records.append({"concept": "us-gaap:Revenues", "numeric_value": float(value) * M,
                            "decimals": "-6", "period_start": f"{year}-01-01",
                            "period_end": f"{year}-12-31", "period_instant": None,
                            seg_col: None if member == "total" else member,
                            ci_col: None if member == "total" else OPERATING_SEGMENTS})
    cf = pd.DataFrame(records)
    selected = [ReportingPeriod(f"duration_{y}-01-01_{y}-12-31", f"{y}-12-31", f"FY{y}",
                                f"{y}-01-01", f"{y}-12-31", "annual") for y in amounts]
    tree = {"x:P": None, "x:P1": "x:P", "x:P2": "x:P", "x:Q": None}
    run = _consistent_run(selected, cf, [seg_col, ci_col], list(tree), tree,
                          _Labels(_NoCatalog(), pd.DataFrame()), None)
    for _, rows in run.per_period:
        assert {r["member"]: r["role"] for r in rows if r["role"] != "unexplained"} == {
            "x:P": "segment", "x:Q": "segment"}
