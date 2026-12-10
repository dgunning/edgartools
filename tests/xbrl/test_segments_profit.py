"""Financials.segments(): revenue, primary profit measure, assets and views by segment.

Design: edgar/xbrl/design/segments-breakdown-design.md (sections 2, 7, 9, 10).

Every amount asserted here was read from the filing's own XBRL instance (verbatim, gzipped
under tests/fixtures/xbrl_gz; see its README for accession numbers):

    UNH  10-K FY2025  0000731766-26-000062   OperatingIncomeLoss ties: 18,964M; assets by segment
    MSFT 10-K FY2026  0001193125-26-323660   a single profit measure: OperatingIncomeLoss 155,237M
    XOM  10-K FY2025  0000034088-26-000045   NetIncomeLoss: segments + CorporateNonSegment -3,590M = 28,844M
    CI   10-K FY2025  0001739940-26-000006   company-specific measure; an NCI component skipped
    USB  10-K FY2025  0000036104-26-000011   pre-provision subtotal skipped for the pre-tax FTE measure
    PNC  10-K FY2025  0000713676-26-000020   NetIncomeLoss has no consolidated fact: not_checkable
    PBHC 10-K FY2024  0000950170-25-047820   no segment note: raises
"""
import functools
import gzip
import inspect
import textwrap
from pathlib import Path

import pytest
from rich.console import Console

from edgar.exceptions import NotFoundError, SegmentDataNotFoundError
from edgar.financials import Financials
from edgar.xbrl import XBRL
from edgar.xbrl.segments import ProfitMeasure, SegmentReport
from edgar.xbrl.segments.models import Breakdown
from edgar.xbrl.segments.profit import choose_primary, family_of, is_component, is_profit_like

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[1] / "fixtures" / "xbrl_gz"
M = 1_000_000
PRETAX = "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"


def _fixture(directory):
    @pytest.fixture(scope="module")
    def load(tmp_path_factory):
        dest = tmp_path_factory.mktemp(directory.replace("/", "_"))
        for gz in (FIXTURES / directory).glob("*.gz"):
            (dest / gz.name[:-3]).write_bytes(gzip.decompress(gz.read_bytes()))
        return functools.lru_cache(maxsize=1)(Financials(XBRL.from_directory(dest)).segments)
    return load


unh = _fixture("unh/10k_2025")
msft = _fixture("msft/10k_2026")
xom = _fixture("xom/10k_2025")
ci = _fixture("ci/10k_2025")
usb = _fixture("usb/10k_2025")
pnc = _fixture("pnc/10k_2025")
pbhc = _fixture("pbhc/10k_2024")


def _amount(bd, member, period):
    rows = [r for r in bd.rows if r.member == member]
    assert len(rows) == 1, [(r.label, r.parent) for r in rows]
    return rows[0].amounts[period]


def _text(renderable) -> str:
    console = Console(width=200, record=True)
    console.print(renderable)
    return console.export_text()


# ---------------------------------------------------------------------------
# Ground truth per filer
# ---------------------------------------------------------------------------

def test_unh_profit_is_operating_income_and_ties(unh):
    seg = unh()
    assert isinstance(seg, SegmentReport)
    assert seg.profit_choice.measure.concept == "us-gaap:OperatingIncomeLoss"
    assert seg.profit_choice.measure.family == "operating income"
    bd = seg.profit
    assert bd.concept == "us-gaap:OperatingIncomeLoss"
    assert bd.total("FY2025") == 18_964 * M
    assert _amount(bd, "unh:UnitedhealthcareMember", "2025-12-31") == 9_425 * M
    assert _amount(bd, "unh:OptumhealthMember", "2025-12-31") == -278 * M
    assert bd.reconciliation["2025-12-31"].status == "tie"
    # The pre-tax measure is also tagged by segment: the pick is not presented as certain.
    assert [m.concept for m in seg.profit_choice.alternatives] == [PRETAX]
    assert bd.warnings[0].startswith("Profit measure: Earnings from operations (us-gaap:OperatingIncomeLoss)")
    assert PRETAX in bd.warnings[0]


def test_msft_single_profit_measure_has_no_alternatives(msft):
    seg = msft()
    assert [m.concept for m in seg.profit_measures] == ["us-gaap:OperatingIncomeLoss"]
    assert not seg.profit_choice.ambiguous
    bd = seg.profit
    assert bd.total("FY2026") == 155_237 * M
    assert _amount(bd, "msft:IntelligentCloudMember", "2026-06-30") == 56_972 * M
    assert bd.reconciliation["2026-06-30"].status == "tie"


def test_xom_net_income_reconciles_through_corporate(xom):
    seg = xom()
    bd = seg.profit
    assert bd.concept == "us-gaap:NetIncomeLoss"
    rec = bd.reconciliation["2025-12-31"]
    assert rec.status == "tie_with_reconciling"
    assert rec.rows_used == ("us-gaap:CorporateNonSegmentMember",)
    assert _amount(bd, "us-gaap:CorporateNonSegmentMember", "2025-12-31") == -3_590 * M
    assert bd.total("FY2025") == 28_844 * M
    # Upstream is tagged by geography only: 5,063M US + 16,291M non-US.
    assert _amount(bd, "xom:UpstreamMember", "2025-12-31") == 21_354 * M
    families = {m.family for m in seg.profit_choice.alternatives}
    assert families == {"pre-tax income", "income after tax"}


def test_ci_company_measure_wins_over_its_nci_component(ci):
    seg = ci()
    measures = {m.concept: m for m in seg.profit_measures}
    nci = measures["ci:OtherSegmentItemsIncomeLossAttributableToNoncontrollingInterestsBeforeTax"]
    assert nci.component and nci.family == "component or partial subtotal"
    # Presented first, but a component: the adjusted pre-tax measure is the pick.
    assert nci.position < measures["ci:AdjustedIncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"].position
    bd = seg.profit
    assert bd.concept == "ci:AdjustedIncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
    assert _amount(bd, "ci:EvernorthMember", "2025-12-31") == 7_221 * M
    assert _amount(bd, "ci:CignaHealthcareMember", "2025-12-31") == 4_153 * M
    assert bd.total("FY2025") == 9_870 * M
    assert bd.reconciliation["2025-12-31"].status == "tie_with_reconciling"


def test_usb_pre_provision_subtotal_is_not_the_measure(usb):
    seg = usb()
    measures = {m.concept: m for m in seg.profit_measures}
    assert measures["usb:IncomeBeforeProvisionAndIncomeTaxes"].component
    bd = seg.profit
    assert bd.concept == ("usb:IncomeLossFromContinuingOperationsBeforeIncomeTaxes"
                          "ExtraordinaryItemsNoncontrollingInterestTaxableEquivalentBasis")
    assert _amount(bd, "usb:PaymentServicesMember", "2025-12-31") == 1_711 * M
    assert _amount(bd, "us-gaap:CorporateNonSegmentMember", "2025-12-31") == -545 * M
    assert bd.total("FY2025") == 9_633 * M
    assert {m.concept for m in seg.profit_choice.alternatives} == {"us-gaap:ProfitLoss", "us-gaap:NetIncomeLoss"}


def test_pnc_profit_without_consolidated_fact_is_not_checkable(pnc):
    """PNC tags NetIncomeLoss by segment and for the parent company only, so the segments
    cannot be checked; the display says so instead of calling the sum a consolidated total."""
    seg = pnc()
    bd = seg.profit
    assert bd.concept == "us-gaap:NetIncomeLoss"
    assert _amount(bd, "pnc:RetailBankingSegmentMember", "2025-12-31") == 5_045 * M
    rec = bd.reconciliation["2025-12-31"]
    assert rec.status == "not_checkable" and rec.consolidated is None and not rec.ok
    assert bd.total("FY2025") == 10_963 * M      # 5,045 + 5,446 + 472: the sum of rows
    text = _text(bd)
    assert "Sum of rows (no consolidated fact)" in text
    assert "Consolidated total" not in text
    assert "sum of rows" in _text(seg)


# ---------------------------------------------------------------------------
# Revenue, assets and views
# ---------------------------------------------------------------------------

def test_revenue_is_the_revenue_breakdown(unh):
    seg = unh()
    assert isinstance(seg.revenue, Breakdown)
    assert seg.revenue.total("FY2025") == 447_567 * M
    assert seg.revenue is seg.revenue      # computed once
    assert seg.profit is seg.profit


def test_unh_assets_by_segment_at_balance_sheet_dates(unh):
    bd = unh().assets
    assert bd.concept == "us-gaap:Assets"
    assert _amount(bd, "unh:UnitedhealthcareMember", "2025-12-31") == 124_051 * M
    assert bd.total("2025-12-31") == 309_581 * M
    assert bd.reconciliation["2025-12-31"].ok


def test_assets_not_tagged_raises_with_reason(ci):
    with pytest.raises(SegmentDataNotFoundError, match=r"does not tag total assets \(us-gaap:Assets\)"):
        _ = ci().assets


def test_views_name_the_axes_revenue_is_tagged_on(unh, xom):
    assert unh().views == ["segment", "customer", "srt:ConsolidatedEntitiesAxis"]
    assert xom().views[:3] == ["segment", "product", "geography"]


def test_any_profit_measure_is_obtainable_as_a_breakdown(unh):
    seg = unh()
    pretax = next(m for m in seg.profit_measures if m.concept == PRETAX)
    bd = seg.breakdown(pretax)
    assert bd.concept == PRETAX
    assert bd.periods == ("2025-12-31", "2024-12-31", "2023-12-31")


# ---------------------------------------------------------------------------
# Silence checks
# ---------------------------------------------------------------------------

def test_filing_without_a_segment_note_raises(pbhc):
    with pytest.raises(SegmentDataNotFoundError) as err:
        pbhc()
    assert isinstance(err.value, NotFoundError)
    assert "no revenue or profit measure is tagged on the segment axis" in err.value.reason
    assert "PATHFINDER BANCORP" in str(err.value)


def test_no_profit_measure_raises_with_reason():
    report = SegmentReport(xbrl=None, filing="X 10-K", measures=(), views=["segment"], has_assets=False)
    assert report.profit_choice is None
    with pytest.raises(SegmentDataNotFoundError, match="no profit-like concept"):
        _ = report.profit


# ---------------------------------------------------------------------------
# The rule's parts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("qname, expected", [
    ("lyv:AdjustedOperatingIncome", True),          # widened pattern (Live Nation AOI)
    ("cmcsa:AdjustedEBITDA", True),
    ("us-gaap:OperatingIncomeLoss", True),
    ("us-gaap:Revenues", False),
    ("us-gaap:CostsAndExpenses", False),
    ("us-gaap:IncomeTaxExpenseBenefit", False),
    ("us-gaap:InterestAndDividendIncomeOperating", False),
    ("us-gaap:EarningsPerShareBasic", False),
    # Filer-defined names for the segment measure.
    ("abc:SegmentOperatingProfit", True),
    ("abc:OperatingIncome", True),
    ("abc:AdjustedEBIT", True),
    ("abc:SegmentNetIncome", True),
    # Expense words after "Before" or "Excluding" say what the measure leaves out: EBIT.
    ("us-gaap:IncomeLossFromContinuingOperationsBeforeInterestExpenseInterestIncomeIncomeTaxes"
     "ExtraordinaryItemsNoncontrollingInterestsNet", True),
    ("abc:AdjustedEBITDAExcludingStockBasedCompensationExpense", True),
    # Profit-like words that are never the measure.
    ("abc:IncomeTaxBenefit", False),
    ("us-gaap:IncomeLossFromDiscontinuedOperationsNetOfTax", False),
    ("us-gaap:OtherComprehensiveIncomeLossNetOfTax", False),
    ("abc:RetainedEarnings", False),
    ("cvx:NonoperatingIncome", False),
    ("us-gaap:NoninterestIncomeOtherOperatingIncome", False),
    ("us-gaap:IncomeLossFromContinuingOperationsPerBasicShare", False),
    ("abc:DebitCardFees", False),                   # EBIT is matched case-sensitively
])
def test_profit_like_classifier(qname, expected):
    assert is_profit_like(qname) is expected


@pytest.mark.parametrize("qname, label, expected", [
    ("ci:OtherSegmentItemsIncomeLossAttributableToNoncontrollingInterestsBeforeTax", "", True),
    ("usb:IncomeBeforeProvisionAndIncomeTaxes", "Income (loss) before provision and income taxes", True),
    ("x:SegmentResult", "Less: income attributable to noncontrolling interests", True),
    ("us-gaap:NetIncomeLossAttributableToNoncontrollingInterest", "", True),
    # Standard concepts are matched by QName, never by words: this is JNJ's segment measure.
    (PRETAX, "Earnings before provision for taxes on income", False),
    ("ci:AdjustedIncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
     "Pre-tax adjusted income (loss) from operations", False),
    ("lyv:AdjustedOperatingIncome", "AOI", False),
    # "Before provision for income taxes" is pre-tax income, the measure itself.
    ("abc:IncomeBeforeProvisionForIncomeTaxes", "Income before provision for income taxes", False),
    ("abc:AdjustedPretaxIncome", "Adjusted income before the provision for income taxes", False),
    # A filer's own equity-method line is a slice, like the standard concept.
    ("abc:EquityInEarningsOfUnconsolidatedAffiliates", "", True),
])
def test_component_test_is_narrow(qname, label, expected):
    assert is_component(qname, label) is expected


def test_family_priority_then_presentation_order():
    def m(q, pos, component=False):
        rank, family = family_of(q, component)
        return ProfitMeasure(concept=q, label=q, family=family, rank=rank, position=pos, component=component)

    measures = [m(PRETAX, 0), m("us-gaap:NetIncomeLoss", 1), m("us-gaap:OperatingIncomeLoss", 2),
                m("us-gaap:GrossProfit", 3)]
    assert choose_primary(measures).measure.concept == "us-gaap:OperatingIncomeLoss"
    measures.append(m("x:SegmentProfit", 4))
    assert choose_primary(measures).measure.concept == "x:SegmentProfit"
    measures[-1] = m("x:IncomeBeforeProvision", 4, component=True)
    choice = choose_primary(measures)
    assert choice.measure.concept == "us-gaap:OperatingIncomeLoss"
    assert "x:IncomeBeforeProvision" not in [a.concept for a in choice.alternatives]
    assert choose_primary([]) is None


def test_two_company_specific_measures_are_alternatives():
    def m(q, pos):
        rank, family = family_of(q)
        return ProfitMeasure(concept=q, label=q, family=family, rank=rank, position=pos)

    choice = choose_primary([m("abc:AdjustedOperatingIncome", 0), m("abc:AdjustedEBITDA", 1)])
    assert choice.measure.concept == "abc:AdjustedOperatingIncome"
    assert choice.ambiguous and [a.concept for a in choice.alternatives] == ["abc:AdjustedEBITDA"]
    # Standard taxonomies other than us-gaap are not company-specific.
    assert family_of("ifrs-full:GrossProfit") == (5, "gross profit")


def test_cached_error_is_raised_fresh_each_time(unh):
    seg = unh()
    depths = []
    for _ in range(3):
        with pytest.raises(SegmentDataNotFoundError) as err:
            seg.breakdown("us-gaap:NoSuchConcept")
        tb, n = err.value.__traceback__, 0
        while tb:
            tb, n = tb.tb_next, n + 1
        depths.append(n)
    assert len(set(depths)) == 1, depths


def test_engine_accepts_a_profit_measure(unh):
    from edgar.xbrl.segments import breakdown
    seg = unh()
    pretax = next(m for m in seg.profit_measures if m.concept == PRETAX)
    assert breakdown(seg._xbrl, pretax).concept == PRETAX


def test_total_row_says_consolidated_only_when_every_period_has_the_fact():
    from types import SimpleNamespace

    from edgar.xbrl.segments.render import _total_label
    def bd(*facts):
        periods = [f"p{i}" for i in range(len(facts))]
        return SimpleNamespace(periods=periods, reconciliation={p: SimpleNamespace(consolidated=f)
                                                                for p, f in zip(periods, facts, strict=True)})
    assert _total_label(bd(1.0, 2.0)) == "Consolidated total"
    assert _total_label(bd(1.0, None)) == "Total (sum of rows where no consolidated fact)"
    assert _total_label(bd(None, None)) == "Sum of rows (no consolidated fact)"


# ---------------------------------------------------------------------------
# Display and the documented example
# ---------------------------------------------------------------------------

def test_rich_summary_names_the_choice_and_views(xom):
    text = _text(xom())
    assert "Exxon Mobil Corporation — Segments" in text
    assert "Upstream, Energy Products, Chemical Products, Specialty Products" in text
    assert "(us-gaap:NetIncomeLoss), net income" in text
    assert "not marked in XBRL" in text
    assert "Alternatives" in text
    assert "segment, product, geography" in text
    assert str(xom()).startswith("SegmentReport(")


def test_documented_example_runs(unh):
    doc = inspect.getdoc(Financials.segments)
    block = doc.split("Example (UnitedHealth FY2025 10-K, 0000731766-26-000062):", 1)[1]
    code = textwrap.dedent("\n".join(line for line in block.splitlines() if line.strip()))
    fin = type("Fin", (), {"segments": staticmethod(unh)})()
    namespace = {"fin": fin}
    exec(compile(code, "<Financials.segments docstring>", "exec"), namespace)  # noqa: S102
    assert namespace["earnings"] == 18_964_000_000
    assert namespace["status"] == "tie"
    assert namespace["measures"] == ["us-gaap:OperatingIncomeLoss", PRETAX]
    assert namespace["pretax"].concept == PRETAX
    assert namespace["views"] == ["segment", "customer", "srt:ConsolidatedEntitiesAxis"]
