"""Regression tests for proxy card board_recommendation bleed across proposals.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2278

On proxy cards that group recommendations (e.g. "recommends a vote FOR all
the nominees listed in Proposal 1 and FOR Proposals 2 and 3" followed by
"recommends a vote AGAINST Proposals 4 through 7"), the forward-only window
anchored on "Proposal 1" or an item title missed the preceding FOR header and
matched the later AGAINST sentence intended for shareholder proposals.

Reproduced offline on committed 2026 DEF 14A fixtures
(tests/fixtures/html/proxy_7bl1/):
- AMZN (0001104659-26-041026): Proposal 1 returned 'AGAINST' instead of 'FOR'.
- KO (0001104659-26-028215): Proposals 1 and 3 returned 'AGAINST' instead of 'FOR'.
"""
from pathlib import Path

import pytest

from edgar.documents import HTMLParser, ParserConfig
from edgar.documents.utils.html_utils import remove_xml_declaration
from edgar.proxy.html_extractor import _extract_recommendation, extract_voting_proposals

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html" / "proxy_7bl1"


def _load_text(filename: str) -> str:
    html = remove_xml_declaration((FIXTURES / filename).read_text(encoding="utf-8"))
    return HTMLParser(ParserConfig(form="DEF 14A")).parse(html).text()


class TestRecommendationScopeSynthetic:
    def test_compound_for_and_later_against_range_do_not_bleed(self):
        text = (
            "Proposal 1: Election of Directors\n"
            "Proposal 2: Ratification of Auditors\n"
            "Proposal 3: Advisory Vote on Executive Compensation\n"
            "Proposal 4: Shareholder Proposal on Reporting\n"
            "Proposal 5: Shareholder Proposal on Governance\n"
            + "\n" * 5
            + "The Board of Directors recommends a vote FOR all the nominees listed in "
            "Proposal 1 and FOR Proposals 2 and 3. For Against Abstain "
            "The Board of Directors recommends a vote AGAINST Proposals 4 through 5."
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert props[1].board_recommendation == "FOR"
        assert props[2].board_recommendation == "FOR"
        assert props[3].board_recommendation == "FOR"
        assert props[4].board_recommendation == "AGAINST"
        assert props[5].board_recommendation == "AGAINST"

    def test_mixed_compound_sentence_resolves_per_proposal(self):
        sentence = (
            "The Board of Directors recommends a vote FOR Proposal 1 "
            "and AGAINST Proposals 2 and 3."
        )
        assert _extract_recommendation(sentence, proposal_num=1) == "FOR"
        assert _extract_recommendation(sentence, proposal_num=2) == "AGAINST"
        assert _extract_recommendation(sentence, proposal_num=3) == "AGAINST"
        assert _extract_recommendation(sentence, proposal_num=4) is None

    def test_hyphen_and_en_dash_ranges_supported(self):
        text = "The Board of Directors recommends a vote AGAINST Proposals 4\u20136."
        assert _extract_recommendation(text, proposal_num=1) is None
        assert _extract_recommendation(text, proposal_num=4) == "AGAINST"
        assert _extract_recommendation(text, proposal_num=6) == "AGAINST"
        assert _extract_recommendation(text, proposal_num=7) is None

    def test_column_header_does_not_override_skipped_targeted_recommendation(self):
        text = (
            "The Board of Directors recommends a vote AGAINST Proposals 4 through 7. "
            "For Against Abstain"
        )
        assert _extract_recommendation(text, proposal_num=1) is None
        assert _extract_recommendation(text, proposal_num=4) == "AGAINST"

    def test_unscoped_earlier_recommendation_does_not_bleed_backward(self):
        text = (
            "Proposal 1: Election of Directors.\n"
            "The Board of Directors recommends a vote FOR each nominee.\n"
            "Proposal 2: Shareholder Proposal Requesting a Report."
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert props[1].board_recommendation == "FOR"
        assert props[2].board_recommendation is None


class TestRecommendationScopeFiledWording:
    """Wording copied from filed proxies."""

    def test_nominees_joined_to_numbered_proposals(self):
        """JPMorgan 2026 DEF 14A, 0000019617-26-000096."""
        text = (
            "Management proposals\n"
            "The Board of Directors recommends you vote FOR each director nominee and proposals 2 and 3\n\n\n"
            "(for more information see page referenced):\n"
        )
        assert _extract_recommendation(text, proposal_num=1, is_director_election=True) == "FOR"
        assert _extract_recommendation(text, proposal_num=2) == "FOR"
        assert _extract_recommendation(text, proposal_num=4) is None

    def test_that_the_stockholders_vote(self):
        """Corbus 2025 DEF 14A, 0000950170-25-048603."""
        text = (
            "PROPOSAL 1: TO ELECT SEVEN DIRECTORS TO SERVE UNTIL THE NEXT ANNUAL MEETING\n\n"
            "THE BOARD OF DIRECTORS RECOMMENDS THAT THE STOCKHOLDERS VOTE FOR THE ELECTION OF THE DIRECTOR NOMINEES.\n\n"
            "PROPOSAL 2: RATIFY THE APPOINTMENT OF EISNERAMPER LLP AS OUR INDEPENDENT REGISTERED PUBLIC ACCOUNTING FIRM\n\n"
            "THE BOARD OF DIRECTORS RECOMMENDS THAT THE STOCKHOLDERS VOTE FOR THE RATIFICATION OF THE "
            "INDEPENDENT REGISTERED PUBLIC ACCOUNTING FIRM.\n"
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert props[1].board_recommendation == "FOR"
        assert props[2].board_recommendation == "FOR"


class TestRecommendationScopeFixtures:
    def test_amzn_2026_def14a_proposal_1_is_for(self):
        props = {p.number: p for p in extract_voting_proposals(_load_text("amzn_tm261382-1_def14a.htm"))}
        assert props[1].board_recommendation == "FOR"
        assert props[2].board_recommendation == "FOR"
        assert props[3].board_recommendation == "FOR"
        for num in (4, 5, 6, 7):
            assert props[num].board_recommendation == "AGAINST"

    def test_ko_2026_def14a_proposals_1_and_3_are_for(self):
        props = {p.number: p for p in extract_voting_proposals(_load_text("ko_ko-20260429xdef14a.htm"))}
        assert props[1].board_recommendation == "FOR"
        assert props[2].board_recommendation == "FOR"
        assert props[3].board_recommendation == "FOR"
        for num in (6, 7, 8):
            assert props[num].board_recommendation == "AGAINST"
