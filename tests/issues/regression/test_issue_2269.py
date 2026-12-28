"""Regression tests for extract_voting_proposals prefix collision, rule-line
descriptions, and proposal type classification.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2269

Bugs found on committed 2026 DEF 14A fixtures (tests/fixtures/html/proxy_7bl1/):
1. Amazon.com DEF 14A (0001104659-26-041026): Proposal 6 shared the same
   40-char prefix as Proposal 4 ("SHAREHOLDER PROPOSAL REQUESTING A REPORT"),
   so seen_descriptions dropped the real title and accepted a Unicode
   box-drawing rule line ("────...") classified as "company_proposal".
2. Coca-Cola DEF 14A (0001104659-26-028215): Proposals 4-8 shared the same
   40-char prefix ("vote on a shareowner proposal requesting"), dropping
   Proposals 6 and 7 completely and turning Proposal 8 into "────...".
   Additionally, "Elect as Directors" and "shareowner proposal" were both
   classified as "company_proposal".
"""
from pathlib import Path

import pytest

from edgar.documents import HTMLParser, ParserConfig
from edgar.documents.utils.html_utils import remove_xml_declaration
from edgar.proxy.html_extractor import extract_voting_proposals

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html" / "proxy_7bl1"


def _load_text(filename: str) -> str:
    html = remove_xml_declaration((FIXTURES / filename).read_text(encoding="utf-8"))
    return HTMLParser(ParserConfig(form="DEF 14A")).parse(html).text()


class TestVotingProposalsSynthetic:
    def test_distinct_shareholder_proposals_sharing_40_char_prefix_kept(self):
        text = (
            "Item 1: Election of Directors. The Board recommends a vote FOR.\n"
            "Item 2: SHAREHOLDER PROPOSAL REQUESTING A REPORT ON CHARITABLE PARTNERSHIPS.\n"
            "Item 3: SHAREHOLDER PROPOSAL REQUESTING A REPORT ON IMPACT OF CLIMATE COMMITMENTS.\n"
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert sorted(props) == [1, 2, 3]
        assert "CHARITABLE PARTNERSHIPS" in props[2].description
        assert "CLIMATE COMMITMENTS" in props[3].description
        assert props[2].proposal_type == "shareholder_proposal"
        assert props[3].proposal_type == "shareholder_proposal"

    def test_box_drawing_rule_line_rejected_as_description(self):
        text = (
            "Item 1: Election of Directors. The Board recommends a vote FOR.\n"
            "Item 2:\n" + "─" * 50 + "\n"
        )
        props = extract_voting_proposals(text)
        assert [p.number for p in props] == [1]

    def test_elect_as_directors_and_shareowner_classified(self):
        text = (
            "Item 1: Elect as Directors the 12 nominees named in this proxy statement.\n"
            "Item 2: Vote on a shareowner proposal requesting a report on packaging.\n"
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert props[1].proposal_type == "director_election"
        assert props[2].proposal_type == "shareholder_proposal"


class TestDef14aGroundTruth:
    def test_amzn_2026_keeps_all_seven_proposals_without_rule_lines(self):
        props = {p.number: p for p in extract_voting_proposals(_load_text("amzn_tm261382-1_def14a.htm"))}
        assert sorted(props) == [1, 2, 3, 4, 5, 6, 7]
        assert "CLIMATE COMMITMENTS" in props[6].description.upper()
        assert props[6].proposal_type == "shareholder_proposal"
        assert all("─" not in p.description for p in props.values())

    def test_ko_2026_keeps_all_eight_proposals_and_types(self):
        props = {p.number: p for p in extract_voting_proposals(_load_text("ko_ko-20260429xdef14a.htm"))}
        assert sorted(props) == [1, 2, 3, 4, 5, 6, 7, 8]
        assert props[1].proposal_type == "director_election"
        for num in (4, 5, 6, 7, 8):
            assert props[num].proposal_type == "shareholder_proposal"
        assert "sustainability disclosure" in props[8].description.lower()
        assert all("─" not in p.description for p in props.values())
