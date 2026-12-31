"""
Regression test: Form N-PX management alignment uses Item 1(l) semantics.

Per SEC Form N-PX Item 1(l), the XML field ``managementRecommendation`` records
whether the disclosed vote was ``FOR`` or ``AGAINST`` management's recommendation
(or ``NONE`` when management made no recommendation), not what management itself
recommended. Comparing ``how_voted != management_recommendation`` misclassified
``(AGAINST, AGAINST)`` as aligned with management and ``(AGAINST, FOR)`` or
``(3 YEARS, FOR)`` as against management.

Ground truth: KIM, LLC Form N-PX (CIK 0001888968, accession 0001021408-25-000030,
filed 2025-01-31), stored verbatim at
``data/NPX/EDGAR Form N-PX XML Samples/KIM_LLC_proxy_votes.xml``.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2259
"""
import pytest

from edgar.npx.models import ProxyTable, VoteCategory, VoteRecord
from edgar.npx.npx import ProxyVotes
from edgar.npx.parsing import ProxyVoteTableExtractor
from tests.paths import REPO_ROOT

pytestmark = [pytest.mark.fast, pytest.mark.regression]

KIM_PROXY_VOTES_XML = (
    REPO_ROOT / "data" / "NPX" / "EDGAR Form N-PX XML Samples" / "KIM_LLC_proxy_votes.xml"
)


def _make_table(issuer: str, records: list[VoteRecord], category: str = "CORPORATE GOVERNANCE") -> ProxyTable:
    return ProxyTable(
        issuer_name=issuer,
        meeting_date="06/01/2025",
        vote_description="Test proposal",
        shares_voted=sum(r.shares_voted for r in records),
        shares_on_loan=0.0,
        vote_categories=[VoteCategory(category_type=category)],
        vote_records=records,
    )


def test_kim_llc_against_management_ground_truth():
    """KIM, LLC (0001021408-25-000030) has 2 votes against management: BigCommerce and FREYR Battery."""
    proxy_vote_table = ProxyVoteTableExtractor.from_file(KIM_PROXY_VOTES_XML).extract()
    votes = ProxyVotes(proxy_tables=proxy_vote_table.proxy_tables)

    against = votes.against_management()
    issuers = [" ".join(pt.issuer_name.split()) for pt in against.proxy_tables]
    assert issuers == ["BIGCOMMERCE HOLDINGS, INC.", "FREYR Battery SA"]

    assert votes.management_alignment_rate() == pytest.approx(5 / 7)

    summary = votes.summary_by_category()
    row = summary.loc[summary["category"] == "SECTION 14A SAY-ON-PAY VOTES"].iloc[0]
    assert row["total_votes"] == 7
    assert row["for_votes"] == 4
    assert row["against_votes"] == 1
    assert row["abstain_votes"] == 1
    assert row["other_votes"] == 1
    assert row["with_management"] == 5
    assert row["against_management"] == 2


def test_management_recommendation_matrix():
    """Every (how_voted, management_recommendation) combination follows Form N-PX Item 1(l)."""
    tables = [
        # Against management (managementRecommendation == AGAINST)
        _make_table("Against-Against", [VoteRecord("AGAINST", 100.0, "AGAINST")]),
        _make_table("For-Against", [VoteRecord("FOR", 100.0, "AGAINST")]),
        _make_table("Abstain-Against", [VoteRecord("ABSTAIN", 100.0, "AGAINST")]),
        _make_table("Withhold-Against", [VoteRecord("WITHHOLD", 100.0, "AGAINST")]),
        # With management (managementRecommendation == FOR)
        _make_table("For-For", [VoteRecord("FOR", 100.0, "FOR")]),
        _make_table("Against-For", [VoteRecord("AGAINST", 100.0, "FOR")]),
        _make_table("ThreeYears-For", [VoteRecord("3 YEARS", 100.0, "FOR")]),
        _make_table("Abstain-For", [VoteRecord("ABSTAIN", 100.0, "FOR")]),
        _make_table("Withhold-For", [VoteRecord("WITHHOLD", 100.0, "FOR")]),
        # No management recommendation (excluded from with/against counts)
        _make_table("NoRec-None", [VoteRecord("FOR", 100.0, "NONE")]),
        _make_table("NoRec-Empty", [VoteRecord("AGAINST", 100.0, "")]),
    ]
    votes = ProxyVotes(proxy_tables=tables)

    against_issuers = [pt.issuer_name for pt in votes.against_management().proxy_tables]
    assert against_issuers == [
        "Against-Against",
        "For-Against",
        "Abstain-Against",
        "Withhold-Against",
    ]

    # 5 FOR management, 4 AGAINST management, 2 NONE/empty excluded -> 5 / 9
    assert votes.management_alignment_rate() == pytest.approx(5 / 9)

    summary = votes.summary_by_category()
    row = summary.iloc[0]
    assert row["total_votes"] == 11
    assert row["with_management"] == 5
    assert row["against_management"] == 4


def test_split_vote_and_case_normalization():
    """Split votes on one matter and lowercase/whitespace values are classified consistently."""
    tables = [
        _make_table(
            "Split Matter",
            [
                VoteRecord("FOR", 60.0, " for "),
                VoteRecord("AGAINST", 40.0, "against"),
            ],
        ),
        _make_table("Aligned Only", [VoteRecord("AGAINST", 50.0, "for")]),
    ]
    votes = ProxyVotes(proxy_tables=tables)

    assert [pt.issuer_name for pt in votes.against_management().proxy_tables] == ["Split Matter"]
    assert votes.management_alignment_rate() == pytest.approx(2 / 3)

    row = votes.summary_by_category().iloc[0]
    assert row["with_management"] == 2
    assert row["against_management"] == 1
