"""Breakdown by geography, by product and by industry (design section 4, step 1; section 5.3).

Every amount asserted here was read from the filing's own XBRL instance on SEC (verbatim,
gzipped under tests/fixtures/xbrl_gz; see its README for accession numbers):

    MSFT 10-K FY2026   0001193125-26-323660   ten product lines; United States 170,794M
    CAT  10-K FY2025   0000018230-26-000008   four regions, North America 36,609M
    BA   10-K FY2025   0001628280-26-004357   non-U.S. 41,380M above its regions; U.S. 48,083M
    CSX  10-K FY2025   0000277948-26-000006   Total Merchandise 8,773M above its lines
    BSX  10-K FY2025   0000885725-26-000010   Emerging Markets 2,985M overlaps the regions
    JNJ  10-K FY2025   0000200406-26-000016   United States 53,752M ("U.S. Plans" in its pension note)
    JNJ  10-Q Q3 2026  0000200406-26-000197   United States 14,959M for the quarter
    ACN  10-K FY2026   0001467373-26-000049   five industry groups, Products 22,450,767K of 74,183,445K
"""
import functools
import gzip
import inspect
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.exceptions import SegmentDataNotFoundError
from edgar.financials import Financials
from edgar.xbrl import XBRL
from edgar.xbrl.segments import breakdown
from edgar.xbrl.segments.discovery import segment_roles
from edgar.xbrl.segments.hierarchy import member_tree

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[1] / "fixtures" / "xbrl_gz"
M = 1_000_000
GEO = "srt:StatementGeographicalAxis"
PRODUCT = "srt:ProductOrServiceAxis"


def _fixture(directory):
    @pytest.fixture(scope="module")
    def load(tmp_path_factory):
        dest = tmp_path_factory.mktemp(directory.replace("/", "_"))
        for gz in (FIXTURES / directory).glob("*.gz"):
            (dest / gz.name[:-3]).write_bytes(gzip.decompress(gz.read_bytes()))
        return functools.lru_cache(maxsize=1)(lambda: XBRL.from_directory(dest))
    return load


msft = _fixture("msft/10k_2026")
cat = _fixture("cat/10k_2025")
ba = _fixture("ba/10k_2025")
csx = _fixture("csx/10k_2025")
bsx = _fixture("bsx/10k_2025")
jnj = _fixture("jnj/10k_2025")
jnj_q = _fixture("jnj/10q_202609")
unh = _fixture("unh/10k_2025")
acn = _fixture("acn/10k_2026")


def _row(bd, member):
    rows = [r for r in bd.rows if r.member == member]
    assert len(rows) == 1, [(r.label, r.parent) for r in rows]
    return rows[0]


def _segments(bd):
    return [r for r in bd.rows if r.role == "segment"]


# ---------------------------------------------------------------------------
# One classification out of several (design section 5.3)
# ---------------------------------------------------------------------------

def test_product_uses_one_table_not_every_member(msft):
    """MSFT tags two product classifications that each add up to revenue: product versus
    service on the income statement, and ten lines in a disclosure. Summing every member
    would show twice revenue; the rows are the ten lines of one table."""
    bd = breakdown(msft(), "Revenue", by="product")
    assert bd.by == "product" and bd.axis == "srt:ProductOrServiceAxis"
    assert bd.classification == "Revenue Classified by Significant Product and Service Offerings"
    assert len(_segments(bd)) == 10
    assert _row(bd, "msft:ServerProductsAndCloudServicesMember").amounts["2026-06-30"] == 129_425 * M
    assert _row(bd, "msft:XBOXMember").amounts["2026-06-30"] == 21_790 * M
    assert _row(bd, "msft:LinkedInCorporationMember").label == "LinkedIn"
    assert bd.total() == 331_839 * M
    assert sum(r.amounts["2026-06-30"] for r in _segments(bd)) == 331_839 * M
    assert bd.reconciliation["2026-06-30"].status == "tie"
    assert "us-gaap:ProductMember" not in {r.member for r in bd.rows}
    assert any("other tables also break it down by product and add up: INCOME STATEMENTS" in w
               for w in bd.warnings)


def test_geography_regions(cat):
    bd = breakdown(cat(), "Revenue", by="geography")
    assert bd.classification == "Segment information - Disaggregation of revenue"
    amounts = {r.label: r.amounts["2025-12-31"] for r in _segments(bd)}
    assert amounts == {"North America": 36_609 * M, "Latin America": 6_988 * M,
                       "EAME": 12_793 * M, "Asia/Pacific": 11_199 * M}
    assert bd.reconciliation["2025-12-31"].status == "tie"
    assert bd.total() == 67_589 * M


def test_geography_keeps_the_tables_hierarchy(ba):
    """Non-U.S. revenue is a parent of its regions in BA's table; the regions add up to it."""
    bd = breakdown(ba(), "Revenue", by="geography")
    non_us = _row(bd, "us-gaap:NonUsMember")
    assert non_us.role == "subtotal" and non_us.amounts["2025-12-31"] == 41_380 * M
    asia = _row(bd, "srt:AsiaMember")
    assert asia.parent == "us-gaap:NonUsMember" and asia.amounts["2025-12-31"] == 16_466 * M
    assert _row(bd, "country:US").amounts["2025-12-31"] == 48_083 * M
    assert bd.reconciliation["2025-12-31"].status == "tie"


def test_product_lines_under_a_group(csx):
    """The precise 8,773M, not the 8.8B CSX also tags in its narrative."""
    bd = breakdown(csx(), "Revenue", by="product")
    merch = _row(bd, "csx:TotalMerchandiseMember")
    assert merch.role == "subtotal" and merch.amounts["2025-12-31"] == 8_773 * M
    assert _row(bd, "csx:ChemicalsMember").parent == "csx:TotalMerchandiseMember"
    assert _row(bd, "csx:IntermodalMember").amounts["2025-12-31"] == 2_073 * M
    assert bd.total() == 14_092 * M and bd.reconciliation["2025-12-31"].ok


def test_overlapping_member_is_shown_as_a_gap_not_hidden(bsx):
    """BSX's Emerging Markets overlaps its regions; nothing drops it by value, so the gap shows.
    No table reconciles, so every member tagged is used and no table is named."""
    bd = breakdown(bsx(), "Revenue", by="geography")
    rec = bd.reconciliation["2025-12-31"]
    assert rec.status == "unexplained"
    assert bd.classification is None
    assert _row(bd, "bsx:EmergingMarketsMember").amounts["2025-12-31"] == 2_985 * M
    assert rec.residual == -2_984 * M
    assert bd.total() == 20_074 * M


def test_table_tagged_only_for_earlier_years_does_not_drop_the_latest_year(msft, monkeypatch):
    """Candidates are judged on the latest period asked for. Without the ten product lines'
    FY2026 facts, that table cannot cover FY2026, so the income statement's split is used."""
    import edgar.xbrl.segments as engine
    lines = set(member_tree(next(r for r in segment_roles(msft(), PRODUCT)
                                 if "Significant Product" in (r.definition or "")), PRODUCT))
    run = engine._classified_run

    def without_latest_lines(xbrl, axis, qname, cf, seg_col, *rest):
        stale = cf[seg_col].isin(lines) & (cf.period_end == "2026-06-30")
        return run(xbrl, axis, qname, cf[~stale], seg_col, *rest)

    monkeypatch.setattr(engine, "_classified_run", without_latest_lines)
    bd = breakdown(msft(), "Revenue", by="product")
    assert bd.periods[0] == "2026-06-30"
    assert bd.classification == "INCOME STATEMENTS"
    assert bd.total("2026-06-30") == 331_839 * M


def test_industry_groups(acn):
    """ACN tags revenue by industry group on us-gaap:EquitySecuritiesByIndustryAxis."""
    bd = breakdown(acn(), "Revenue", by="industry")
    assert bd.by == "industry" and bd.axis == "us-gaap:EquitySecuritiesByIndustryAxis"
    assert bd.classification == "SEGMENT REPORTING - Schedule of Revenues by Industry Group and Type of Work"
    assert {r.label: r.amounts["2026-08-31"] for r in _segments(bd)} == {
        "Communications, Media & Technology": 12_673_550_000,
        "Financial Services": 13_959_208_000,
        "Health & Public Service": 15_170_696_000,
        "Products": 22_450_767_000,
        "Resources": 9_929_224_000}
    assert [bd.total(p) for p in ("FY2026", "FY2025", "FY2024")] == [
        74_183_445_000, 69_672_977_000, 64_896_464_000]
    assert {r.status for r in bd.reconciliation.values()} == {"tie"}
    assert "FY2026: industry groups tie to the consolidated total." in str(bd.validate())


def test_industry_by_axis_qname_and_from_a_statement_line(acn):
    by_name = breakdown(acn(), "Revenue", by="us-gaap:EquitySecuritiesByIndustryAxis")
    assert by_name.by == "industry" and by_name.total("FY2026") == 74_183_445_000
    line = acn().statements.income_statement().search("revenue")[0].breakdown("industry")
    assert _row(line, "acn:ProductsMember").amounts["2026-08-31"] == 22_450_767_000


# ---------------------------------------------------------------------------
# Labels and members
# ---------------------------------------------------------------------------

def test_member_label_comes_from_the_table(jnj):
    """JNJ's facts label country:US "U.S. Plans", a label from its pension note."""
    bd = breakdown(jnj(), "Revenue", by="geography")
    us = _row(bd, "country:US")
    assert us.label == "United States"
    assert us.amounts[bd.periods[0]] == 53_752 * M
    assert bd.reconciliation[bd.periods[0]].status == "tie"


def test_country_codes_are_members_of_the_tree(ba):
    """ISO country members ('country_US') are members, not domains to pass through."""
    x = ba()
    role = next(r for r in segment_roles(x, GEO) if "Foreign Countries" in (r.definition or ""))
    assert "country:US" in member_tree(role, GEO)


def test_segment_axis_tree_ignores_country_codes():
    """Only geography and product read country codes as members; a segment tree is unchanged."""
    node = SimpleNamespace
    nodes = {"us-gaap_StatementBusinessSegmentsAxis": node(children=["us-gaap_SegmentDomain"]),
             "us-gaap_SegmentDomain": node(children=["country_US", "x_InternationalMember"]),
             "country_US": node(children=["x_RetailUSMember"]),
             "x_RetailUSMember": node(children=[]), "x_InternationalMember": node(children=[])}
    role = node(all_nodes=nodes)
    assert member_tree(role) == {"x:RetailUSMember": None, "x:InternationalMember": None}
    geo = {k.replace("us-gaap_StatementBusinessSegmentsAxis", "srt_StatementGeographicalAxis"): v
           for k, v in nodes.items()}
    assert member_tree(node(all_nodes=geo), GEO) == {
        "country:US": None, "x:RetailUSMember": "country:US", "x:InternationalMember": None}


def test_ten_q_quarter_by_geography(jnj_q):
    bd = breakdown(jnj_q(), "Revenue", by="geography", period="Q3 FY2026")
    assert _row(bd, "country:US").amounts[bd.periods[0]] == 14_959 * M
    assert bd.total() == 25_399 * M


def test_segment_breakdown_has_no_classification(unh):
    assert breakdown(unh(), "Revenue").classification is None


# ---------------------------------------------------------------------------
# Entry points, messages and errors
# ---------------------------------------------------------------------------

def test_statement_line_breaks_down_by_product(msft):
    bd = msft().statements.income_statement()["Revenue"].breakdown("product")
    assert len(_segments(bd)) == 10
    assert bd.total("FY2026") == 331_839 * M


def test_validation_message_names_the_rows(cat):
    report = breakdown(cat(), "Revenue", by="geography").validate()
    assert report.ok
    assert "FY2025: geographic areas tie to the consolidated total." in str(report)


def test_axis_not_tagged_names_the_axis(unh):
    with pytest.raises(SegmentDataNotFoundError) as err:
        breakdown(unh(), "Revenue", by="geography")
    assert "geography axis (srt:StatementGeographicalAxis)" in err.value.reason


def test_documented_example_runs(msft):
    doc = inspect.getdoc(Financials.breakdown)
    block = doc.split("Example (Microsoft FY2026 10-K, 0001193125-26-323660):", 1)[1]
    block = block.split("Example (UnitedHealth", 1)[0]
    code = textwrap.dedent("\n".join(line for line in block.splitlines() if line.strip()))
    namespace = {"fin": Financials(msft())}
    exec(compile(code, "<Financials.breakdown docstring>", "exec"), namespace)  # noqa: S102
    assert namespace["lines"] == 10
    assert namespace["table"] == "Revenue Classified by Significant Product and Service Offerings"
    assert namespace["us_revenue"] == 170_794_000_000


def test_documented_industry_example_runs(acn):
    doc = inspect.getdoc(Financials.breakdown)
    block = doc.split("Example (Accenture FY2026 10-K, 0001467373-26-000049):", 1)[1]
    code = textwrap.dedent("\n".join(line for line in block.splitlines() if line.strip()))
    namespace = {"fin": Financials(acn())}
    exec(compile(code, "<Financials.breakdown docstring>", "exec"), namespace)  # noqa: S102
    assert len(namespace["groups"]) == 5
    assert namespace["largest"] == "Products"
