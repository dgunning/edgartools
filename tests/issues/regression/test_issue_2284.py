"""Regression tests for false board_recommendation matches in voting_proposals.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2284

Root causes reported against ProxyStatement.voting_proposals /
extract_voting_proposals():
1. The unscoped ``vote (FOR|AGAINST|ABSTAIN) (this|the|each) (proposal|nominee|director)``
   pattern matched vote-counting prose (e.g. ATN International 0001104659-25-042478:
   "they will have the effect of a vote against this proposal") and ordinary
   prose (e.g. NextEra Energy 0001104659-26-038551: "one vote for each director
   nominee").
2. Neighbouring proposals bled into each other: an unscoped recommendation under
   Proposal 4 (e.g. UnitedHealth 0001104659-25-036829: "The Board has recommended
   a vote against this proposal") leaked back to Proposal 3, and a director-only
   recommendation from the summary (e.g. Procter & Gamble 0001193125-25-191749:
   "The Board of Directors recommends a vote FOR each Director nominee") leaked
   onto Item 5.
3. Adverb/auxiliary phrasing such as "Board unanimously recommends" and
   "Board has recommended" missed the primary pattern, retries stopped after
   4 occurrences without checking "Item N", and the loop stopped at the first
   unscoped match instead of preferring a later explicit recommendation.
4. Valid shareholder-proposal phrasing such as "The Board recommends you vote
   AGAINST this proposal" (Exxon Mobil 0001193125-18-115091 and Walmart
   0000104169-24-000078) must continue to return 'AGAINST'.

Two module-level VCR tests replay cassettes recorded against main (5f58b38c)
on 2026-12-28 (one request each, primary DEF 14A HTML):
- UnitedHealth Group 2025 DEF 14A (0001104659-25-036829)
- Exxon Mobil 2018 DEF 14A (0001193125-18-115091)
Three more, recorded against main (c3850956) on 2027-01-01, cover answers that were
still blank after the first fix because the board's words sat outside the search:
- Walt Disney 2022 DEF 14A (0001193125-22-012592): "FOR the following proposals:"
  heads the ballot lines numbered 2 and 3 on the proxy card
- Cavium 2012 DEF 14A (0001193125-12-178826): "FOR the following:" heads ballot line 1.
  Its proposals 2 and 3 are recommended with "A VOTE IN FAVOR OF", which was not read
- Marygold 2026 DEF 14A (0001493152-26-043868): "FOR THE ELECTION OF EACH DIRECTOR
  NOMINEE" follows 27,000 characters of biographies, past the 12,000 searched
  (NextEra 2026, 0001104659-26-038551, has the same cause at 42,000 characters)
TestRecommendationCommittedFixtures uses committed 2026 DEF 14A fixtures under
tests/fixtures/html/proxy_7bl1/. TestRecommendationWordingSynthetic uses
synthetic excerpts quoting the wording from the issue and sampled filings.
"""
from pathlib import Path

import pytest

from edgar.documents import HTMLParser, ParserConfig
from edgar.documents.utils.html_utils import remove_xml_declaration
from edgar.httprequests import download_file
from edgar.proxy.html_extractor import _classify_proposal, _extract_recommendation, extract_voting_proposals

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html" / "proxy_7bl1"
UNH_2025_URL = "https://www.sec.gov/Archives/edgar/data/731766/000110465925036829/tm252303-2_def14a.htm"
XOM_2018_URL = "https://www.sec.gov/Archives/edgar/data/34088/000119312518115091/d527562ddef14a.htm"
DIS_2022_URL = "https://www.sec.gov/Archives/edgar/data/1744489/000119312522012592/d249883ddef14a.htm"
CAVM_2012_URL = "https://www.sec.gov/Archives/edgar/data/1175609/000119312512178826/d336195ddef14a.htm"
MGLD_2026_URL = "https://www.sec.gov/Archives/edgar/data/1005101/000149315226043868/formdef14a.htm"


def _load_text(filename: str) -> str:
    html = remove_xml_declaration((FIXTURES / filename).read_text(encoding="utf-8"))
    return HTMLParser(ParserConfig(form="DEF 14A")).parse(html).text()


def _load_url_text(url: str) -> str:
    html = remove_xml_declaration(download_file(url))
    return HTMLParser(ParserConfig(form="DEF 14A")).parse(html).text()


class TestRecommendationWordingSynthetic:
    def test_abstention_vote_counting_text_is_not_a_recommendation(self):
        """ATN International wording (0001104659-25-042478) quoted in the issue."""
        text = (
            "Proposal 1: Election of Directors\n"
            "Abstentions will be counted for quorum purposes, and they will have "
            "the effect of a vote against this proposal.\n"
            "Proposal 2: Ratification of Independent Registered Public Accounting Firm\n"
            "Abstentions will have the effect of a vote against this proposal.\n"
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert props[1].board_recommendation is None
        assert props[2].board_recommendation is None

    def test_ordinary_prose_one_vote_for_each_director_nominee_ignored(self):
        """NextEra Energy wording (0001104659-26-038551) quoted in the issue."""
        prose = (
            "Each share of common stock is entitled to one vote for each director "
            "nominee and one vote for each other item to be voted on."
        )
        assert _extract_recommendation(prose, proposal_num=4) is None
        assert _extract_recommendation(prose, proposal_num=1, is_director_election=True) is None

    def test_proponent_urge_and_rule_14a_prose_ignored(self):
        proponent = "For these reasons, we urge shareholders to vote FOR this proposal."
        rule_prose = "Rule 14a-4(c) under the Securities Exchange Act of 1934 to vote against the proposal."
        assert _extract_recommendation(proponent, proposal_num=4) is None
        assert _extract_recommendation(rule_prose, proposal_num=4) is None

    def test_neighbouring_proposal_unscoped_recommendation_does_not_bleed(self):
        """UnitedHealth pattern (0001104659-25-036829) quoted in the issue."""
        text = (
            "Proposal 1: Election of Directors\n"
            "The Board of Directors recommends a vote FOR each nominee.\n\n"
            "Proposal 2: Ratification of Independent Auditors\n"
            "The Board of Directors recommends a vote FOR ratification.\n\n"
            "Proposal 3: Advisory Vote to Approve Executive Compensation\n"
            "Shareholders are asked to approve executive compensation on an advisory basis.\n\n"
            "Proposal 4: Shareholder Proposal Requesting a Report on Lobbying\n"
            "The Board has recommended a vote against this proposal.\n"
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert props[1].board_recommendation == "FOR"
        assert props[2].board_recommendation == "FOR"
        assert props[3].board_recommendation is None
        assert props[4].board_recommendation == "AGAINST"

    def test_director_nominee_summary_does_not_bleed_to_shareholder_item(self):
        """Procter & Gamble pattern (0001193125-25-191749) quoted in the issue."""
        text = "The Board of Directors recommends a vote FOR each Director nominee."
        assert _extract_recommendation(text, proposal_num=1, is_director_election=True) == "FOR"
        assert _extract_recommendation(text, proposal_num=5, is_director_election=False) is None

        full_text = (
            "Item 1: Election of Directors\n"
            "Item 5: Shareholder Proposal Requesting a Report on Packaging\n"
            "The Board of Directors recommends a vote FOR each Director nominee.\n"
        )
        props = {p.number: p for p in extract_voting_proposals(full_text)}
        assert props[5].board_recommendation is None

    def test_counted_and_quoted_nominee_phrases_stay_scoped_to_directors(self):
        """Command Center (0001654954-18-005850) and Hasbro (0001193125-25-072854) wording."""
        seven = "THE BOARD OF DIRECTORS RECOMMENDS THAT YOU VOTE \u201cFOR\u201d ALL SEVEN NOMINEES FOR THE BOARD OF DIRECTORS."
        hasbro = "The Board of Directors unanimously recommends a vote \u201cFOR ALL\u201d of the following Board nominees."
        assert _extract_recommendation(seven, proposal_num=1, is_director_election=True) == "FOR"
        assert _extract_recommendation(seven, proposal_num=2, is_director_election=False) is None
        assert _extract_recommendation(hasbro, proposal_num=1, is_director_election=True) == "FOR"
        assert _extract_recommendation(hasbro, proposal_num=3, is_director_election=False) is None

    def test_unanimously_recommends_beats_vote_counting_prose(self):
        text = (
            "Proposal 1: Election of Directors\n"
            "Abstentions will have the effect of a vote against this proposal.\n"
            "The Board unanimously recommends a vote FOR all director nominees.\n"
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert props[1].board_recommendation == "FOR"

    def test_later_explicit_recommendation_overrides_earlier_unscoped(self):
        filler = "Background disclosure paragraph. " * 200
        text = (
            "Proposal 1: Election of Directors\n"
            "The Board recommends a vote FOR each nominee.\n\n"
            "Proposal 2: Advisory Vote on Executive Compensation\n"
            "Proxy summary text. The Board recommends a vote AGAINST this proposal.\n\n"
            "Proposal 3: Shareholder Proposal on Governance\n"
            f"{filler}\n\n"
            "Proxy Card\n"
            "Proposal 2: Advisory Vote on Executive Compensation\n"
            "The Board recommends a vote FOR Proposal 2.\n"
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert props[2].board_recommendation == "FOR"

    def test_retries_past_four_item_headings_and_skips_decimal_numbers(self):
        """P&G Item 5 (0001193125-25-191749) pattern: >4 Item N hits plus Item 1.01/10/1A noise."""
        repeated = "\n".join(f"Item 1 summary reference {i}." for i in range(5))
        distractors = "\n".join([
            "Item 1.01: Entry into a Material Definitive Agreement",
            "Item 1.02: Termination of a Material Definitive Agreement",
            "Item 1.03: Bankruptcy or Receivership",
            "Item 1A: Risk Factors",
            "Item 1B: Unresolved Staff Comments",
            "Item 10: Directors, Executive Officers and Corporate Governance",
            "Item 11: Executive Compensation",
            "Item 12: Security Ownership",
        ])
        filler = "Background disclosure paragraph. " * 400
        text = (
            "Item 1: Election of Directors\n"
            f"{repeated}\n"
            f"{distractors}\n"
            f"{filler}\n"
            "Item 1: Nominees for the Board\n"
            "The Board of Directors recommends a vote FOR each nominee.\n"
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert props[1].board_recommendation == "FOR"

    def test_compound_director_nominees_and_numbered_proposals(self):
        """MKS Instruments (0001193125-25-069811) summary wording and misclassified shareholder guard."""
        sentence = (
            "The Board of Directors recommends that you vote FOR each director nominee "
            "and FOR each of Proposals 2, 3, 4, 5, and 6."
        )
        assert _extract_recommendation(
            sentence, proposal_num=1, explicit_only=True, is_director_election=True
        ) == "FOR"
        assert _extract_recommendation(
            sentence, proposal_num=2, explicit_only=True, is_director_election=False
        ) == "FOR"
        # A shareholder proposal on majority voting for directors (num > 1) must not take P1's FOR.
        assert _extract_recommendation(
            sentence, proposal_num=7, explicit_only=True, is_director_election=True
        ) is None
        assert _extract_recommendation(
            sentence, proposal_num=7, explicit_only=True, is_director_election=False
        ) is None

    def test_director_only_guard_handles_board_possessive_and_governance_policies(self):
        board_nom = "The Board recommends a vote FOR all of the Board\u2019s nominees to serve until the next annual meeting of stockholders."
        assert _extract_recommendation(board_nom, proposal_num=3, is_director_election=False) is None
        assert _extract_recommendation(board_nom, proposal_num=1, is_director_election=True) == "FOR"
        for text in (
            "The Board recommends a vote FOR director resignation policy.",
            "The Board recommends a vote AGAINST director bylaws.",
            "The Board recommends a vote AGAINST director majority vote standard.",
            "The Board recommends a vote AGAINST director term limits.",
        ):
            expected = "FOR" if "FOR" in text else "AGAINST"
            assert _extract_recommendation(text, proposal_num=3, is_director_election=False) == expected

    def test_explicit_proxy_card_header_within_600_chars(self):
        """Exxon Mobil 2026 (0001193125-26-147614): header sits 474 chars before Item 6."""
        gap = "Independent Chair, prior vote history and descriptive text. " * 7
        text = (
            "Item 1: Election of Directors\n"
            "THE BOARD OF DIRECTORS RECOMMENDS A VOTE AGAINST PROPOSALS 5 AND 6:\n"
            f"Item 5: {gap}\n"
            "Item 6: Proposal requesting modification of retail voting program.\n"
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert props[6].board_recommendation == "AGAINST"

    def test_board_recommends_you_vote_against_preserved(self):
        """Exxon Mobil (0001193125-18-115091) and Walmart (0000104169-24-000078) wording."""
        text = (
            "Proposal 1: Election of Directors\n"
            "The Board recommends you vote FOR each nominee.\n\n"
            "Proposal 2: Shareholder Proposal Requesting a Lobbying Report\n"
            "The Board recommends you vote AGAINST this proposal.\n"
        )
        props = {p.number: p for p in extract_voting_proposals(text)}
        assert props[1].board_recommendation == "FOR"
        assert props[2].board_recommendation == "AGAINST"

    def test_board_of_trustees_and_has_recommended_supported(self):
        assert _classify_proposal("ELECTION OF TRUSTEES") == "director_election"
        assert _extract_recommendation(
            "THE BOARD OF TRUSTEES UNANIMOUSLY RECOMMENDS A VOTE \u201cFOR\u201d THE PROPOSAL.",
            proposal_num=1,
        ) == "FOR"
        assert _extract_recommendation(
            "The Board has recommended a vote against this proposal.",
            proposal_num=4,
        ) == "AGAINST"
        assert _extract_recommendation(
            "The Board of Directors unanimously recommends that shareholders vote FOR.",
            proposal_num=2,
        ) == "FOR"

    def test_recommendation_without_colon_in_prose_ignored(self):
        prose = "We considered the Committee's recommendation for executive compensation."
        assert _extract_recommendation(prose, proposal_num=3) is None
        assert _extract_recommendation("Board Recommendation: FOR", proposal_num=3) == "FOR"


class TestNeighbouringAndAlternativeWordings:
    """Wordings from filings outside the first sample; each one gave a wrong or missing answer."""

    @staticmethod
    def _recs(text):
        return {p.number: p.board_recommendation for p in extract_voting_proposals(text)}

    def test_list_header_does_not_describe_the_item_above_it(self):
        """Walt Disney 2022 (0001193125-22-012592) proxy card."""
        recs = self._recs(
            "Proposal 1: Election of Directors\n"
            "Proposal 3: Consideration of an advisory vote to approve executive compensation.\n"
            "The Board of Directors recommends you vote AGAINST the following proposals:\n"
            "4. Shareholder proposal requesting an annual report\n"
        )
        assert recs[3] is None

    def test_shareholder_list_header_does_not_describe_auditor_item(self):
        """Walmart 2023 (0000104169-23-000034): "Ratification of" is cut short, so its type is unknown."""
        text = "The Board recommends a vote AGAINST each of the following shareholder proposals, in each case if properly presented"
        assert _extract_recommendation(text, proposal_num=4) is None

    def test_numbered_list_header_is_still_read(self):
        """Starbucks 2026 (0001213900-26-007780) proxy card."""
        text = "The Board of Directors recommends you vote FOR the following proposals 2 and 3:"
        assert _extract_recommendation(text, proposal_num=3) == "FOR"
        assert _extract_recommendation(text, proposal_num=4) is None

    def test_clause_wrapped_over_blank_lines_stays_with_directors(self):
        """Walt Disney 2021 (0001193125-21-011571) voting page."""
        text = "The Board of Directors recommends you vote FOR\n\n\n  each of\n  the following Directors:\n"
        assert _extract_recommendation(text, proposal_num=4) is None
        assert _extract_recommendation(text, proposal_num=1, is_director_election=True) == "FOR"

    @pytest.mark.parametrize("text, expected", [
        # UPS 2026 (0001628280-26-019856)
        ("Board Recommendation: Vote AGAINST this proposal because: ...", "AGAINST"),
        # Cato 2026 (0001206774-26-000206)
        ("The directors recommend that shareholders vote FOR the proposal to ratify the selection", "FOR"),
        # Aehr Test Systems 1999 (0000950005-99-000845)
        ("MANAGEMENT RECOMMENDS THAT SHAREHOLDERS VOTE FOR THE AMENDMENT TO 1996 STOCK OPTION PLAN", "FOR"),
        # BlackRock North American 1997 (0000950007-97-000064)
        ('The Board of Directors of each Trust recommends that you vote "FOR" the ratification', "FOR"),
        # Exxon Mobil 2023 (0001193125-23-100079)
        ("The Board carefully considered this proposal and recommends you vote AGAINST it", "AGAINST"),
        # Costco 2024 (0000909832-24-000072)
        ("The Audit Committee and Board of Directors unanimously recommend that you vote FOR Proposal 2.", "FOR"),
    ])
    def test_other_recommendation_wordings(self, text, expected):
        assert _extract_recommendation(text, proposal_num=2) == expected

    @pytest.mark.parametrize("title", [
        "ELECTION OF CLASS I DIRECTORS",  # Super Micro 2026 (0001375365-26-000008)
        "Elect M. Michele Burns, Josh Silverman, and Fred Wilson as Class II directors",  # Etsy 2026 (0001370637-26-000026)
    ])
    def test_election_titles_that_do_not_say_election_of_directors(self, title):
        recs = self._recs(f"Proposal 1: {title}\nOur Board recommends a vote FOR each nominee for director.\n")
        assert recs[1] == "FOR"

    def test_neighbours_against_does_not_stop_the_search_for_say_on_pay(self):
        """Honeywell 2026 (0000773840-26-000029): the summary discusses proposal 5 first."""
        recs = self._recs(
            "Proposal 1: Election of Directors\n"
            "Proposal 2: Advisory Vote to Approve Executive Compensation\n"
            "Honeywell's Board recommends \u201cAGAINST\u201d this proposal.\n"
            "PROPOSAL 2: Advisory Vote to Approve Executive Compensation\n"
            "THE BOARD OF DIRECTORS UNANIMOUSLY RECOMMENDS A VOTE FOR THIS PROPOSAL.\n"
        )
        assert recs[2] == "FOR"

    def test_director_and_pay_advice_do_not_reach_shareholder_proposals(self):
        """NIKE 2026 (0000320187-26-000089) and UPS 2026 (0001628280-26-019856)."""
        nike = "The Board of Directors recommends that the Class A Shareholders vote FOR the election of each of the applicable nominees listed below."
        assert _extract_recommendation(nike, proposal_num=5) is None
        recs = self._recs(
            "Proposal 1: Election of Directors\n"
            "Proposal 6: Shareowner Proposal Requesting a Third-Party Evaluation\n"
            "The board recommends you vote FOR the advisory vote to approve NEO compensation.\n"
        )
        assert recs[6] is None

    def test_against_a_shareholder_proposal_does_not_reach_item_one(self):
        """Home Depot 2026 (0000354950-26-000090): item 1 is the director election, under a garbled title."""
        recs = self._recs(
            "ELECTION OF DIRECTORS\n(ITEM 1 ON THE PROXY CARD)\n"
            "The Board recommends that you vote against this shareholder proposal.\n"
        )
        assert recs[1] is None


class TestRecommendationOutsideTheSearchedSection:
    """Explicit recommendations that came back None because of where they are printed."""

    CARD = (
        "The Board of Directors recommends you vote FOR each of the following Directors:\n"
        "1. Election of Directors For Against Abstain\n"
        "1a. Susan E. Arnold\n1b. Mary T. Barra\n"
        "The Board of Directors recommends you vote FOR the following proposals: For Against Abstain\n"
        "2. Ratification of the appointment of PricewaterhouseCoopers LLP as the Company\u2019s accountants\n"
        "fiscal 2022.\n"
        "3. Consideration of an advisory vote to approve executive compensation.\n"
        "The Board of Directors recommends you vote AGAINST the following proposals: For Against Abstain\n"
        "4. Shareholder proposal requesting an annual report disclosing information regarding lobbying\n"
        "5. Shareholder proposal requesting amendment of the special meeting right\n"
    )

    @pytest.mark.parametrize("num, expected", [
        (1, None), (2, "FOR"), (3, "FOR"), (4, "AGAINST"), (5, "AGAINST"), (6, None),
    ])
    def test_list_header_describes_the_ballot_lines_under_it(self, num, expected):
        """Walt Disney 2022 (0001193125-22-012592) proxy card."""
        assert _extract_recommendation(self.CARD, proposal_num=num, explicit_only=True) == expected

    def test_numbered_nominees_are_not_read_as_proposals(self):
        """Cavium 2012 (0001193125-12-178826) card header, with nominees numbered like ballot lines."""
        card = (
            "The Board of Directors recommends you vote FOR the following:\n"
            "1. Election of Directors\nNominees\n{}"
            "The Board of Directors recommends you vote FOR proposals 3 and 4.\n"
        )
        for nominees in ("01 Sanjay Mehrotra\n02 Anthony Pantuso\n", "1. Sanjay Mehrotra\n2. Anthony Pantuso\n",
                         "2. Anthony Pantuso\n"):
            text = card.format(nominees)
            assert _extract_recommendation(text, proposal_num=1, explicit_only=True) == "FOR"
            assert _extract_recommendation(text, proposal_num=2, explicit_only=True) is None

    def test_numbered_lines_after_the_list_are_not_part_of_it(self):
        text = (
            "The Board recommends you vote FOR the following proposals:\n"
            "2. Ratification of the appointment of the auditor\n"
            "4. Shareholder proposal requesting a lobbying report\n"
        )
        assert _extract_recommendation(text, proposal_num=2, explicit_only=True) == "FOR"
        assert _extract_recommendation(text, proposal_num=4, explicit_only=True) is None

    @pytest.mark.parametrize("below", [
        "The Board makes no recommendation on the following proposal:\n3. Approve the lobbying report\n",
        "The Board takes no position on the following proposal:\n3. Approve the lobbying report\n",
        "Shareholder Proposals\n3. Shareholder proposal requesting a lobbying report\n",
        "3. Advisory vote on the frequency of say on pay votes. 1 Year 2 Years 3 Years\n",
    ])
    def test_for_list_does_not_run_into_items_the_board_did_not_back(self, below):
        text = (
            "The Board recommends you vote FOR the following proposals:\n"
            "2. Ratification of the appointment of the auditor\n" + below
        )
        assert _extract_recommendation(text, proposal_num=2, explicit_only=True) == "FOR"
        assert _extract_recommendation(text, proposal_num=3, explicit_only=True) is None

    @staticmethod
    def _long_election(sentence):
        biographies = "Nominee biography and qualifications. " * 1200  # 45,600 characters
        return (
            "PROPOSAL 1: ELECTION AS DIRECTORS OF THE NOMINEES SPECIFIED IN THIS PROXY STATEMENT\n"
            f"{biographies}\n{sentence}\n"
            "PROPOSAL 2: RATIFICATION OF APPOINTMENT OF DELOITTE & TOUCHE LLP\n"
        )

    def test_nominee_recommendation_after_long_biographies(self):
        """NextEra 2026 (0001104659-26-038551) wording, 42,000 characters below its heading."""
        text = self._long_election("The Board unanimously recommends a vote FOR the election of all nominees.")
        props = {p.number: p.board_recommendation for p in extract_voting_proposals(text)}
        assert props == {1: "FOR", 2: None}

    @pytest.mark.parametrize("sentence", [
        "The Board recommends a vote AGAINST each nominee of the dissident group.",
        "The Board does not recommend a vote FOR the nominees of the dissident group.",
        "The Board recommends a vote FOR this proposal.",
        "Each nominee was recommended by the Governance Committee.",
    ])
    def test_distant_text_that_does_not_back_the_nominees_stays_none(self, sentence):
        props = {p.number: p.board_recommendation for p in extract_voting_proposals(self._long_election(sentence))}
        assert props[1] is None

    @pytest.mark.parametrize("sentence, expected", [
        ("THE BOARD OF DIRECTORS RECOMMENDS A VOTE IN FAVOR OF PROPOSAL 2.", "FOR"),  # Cavium 2012
        ("The Board unanimously recommends that shareholders vote in favor of the ratification.", "FOR"),  # CubeSmart 2022
        ("The Board recommends voting in favour of Proposals 2 and 3.", "FOR"),
        ("THE BOARD OF DIRECTORS RECOMMENDS A VOTE IN FAVOR OF PROPOSAL 3.", None),
        # Cavium 2017 (0001193125-17-140732): picks a frequency, does not back a proposal
        ("THE BOARD OF DIRECTORS RECOMMENDS A VOTE IN FAVOR OF \u201cONE YEAR\u201d ON PROPOSAL 2", None),
        # Walmart 2023 (0000104169-23-000034): a list of the voting choices
        ("Voting choices and board recommendation: \u2022 vote in favor of the ratification;", None),
        ("The Board does not recommend voting in favor of Proposal 2.", None),
    ])
    def test_vote_in_favor_of_is_a_for(self, sentence, expected):
        assert _extract_recommendation(f"Proposal 2: Ratification of Auditors\n{sentence}\n", proposal_num=2) == expected

    def test_in_favor_of_keeps_shareholder_proposals_against(self):
        """Enphase 2020 (0001463101-20-000053): proposals 3 and 5 in favor, 4 against."""
        text = (
            "PROPOSAL 1 ELECTION OF DIRECTORS\n"
            "THE BOARD OF DIRECTORS RECOMMENDS A VOTE IN FAVOR OF THE NAMED NOMINEES.\n"
            "PROPOSAL 3 APPROVAL OF AMENDMENT TO THE CERTIFICATE OF INCORPORATION\n"
            "THE BOARD OF DIRECTORS RECOMMENDS A VOTE IN FAVOR OF PROPOSAL 3.\n"
            "Enphase Energy, Inc. | 2020 Proxy Statement | 18\n"
            "PROPOSAL 4 STOCKHOLDER PROPOSAL REGARDING SUSTAINABILITY REPORTING\n"
            "THE BOARD OF DIRECTORS RECOMMENDS A VOTE AGAINST PROPOSAL NO. 4 FOR THE FOLLOWING REASONS:\n"
            "Our board of directors does not believe that producing this report would be a productive use of resources.\n"
            "PROPOSAL 5 RATIFICATION OF SELECTION OF INDEPENDENT ACCOUNTING FIRM\n"
            "THE BOARD OF DIRECTORS RECOMMENDS A VOTE IN FAVOR OF THIS PROPOSAL 5.\n"
        )
        props = {p.number: p.board_recommendation for p in extract_voting_proposals(text)}
        assert props == {1: "FOR", 3: "FOR", 4: "AGAINST", 5: "FOR"}


class TestRecommendationCommittedFixtures:
    def test_amzn_and_ko_2026_def14a_recommendations_preserved(self):
        amzn = {p.number: p for p in extract_voting_proposals(_load_text("amzn_tm261382-1_def14a.htm"))}
        assert [amzn[n].board_recommendation for n in range(1, 8)] == [
            "FOR", "FOR", "FOR", "AGAINST", "AGAINST", "AGAINST", "AGAINST"
        ]
        ko = {p.number: p for p in extract_voting_proposals(_load_text("ko_ko-20260429xdef14a.htm"))}
        assert [ko[n].board_recommendation for n in (1, 2, 3, 6, 7, 8)] == [
            "FOR", "FOR", "FOR", "AGAINST", "AGAINST", "AGAINST"
        ]


@pytest.mark.vcr
def test_unitedhealth_2025_def14a_recommendations():
    """UnitedHealth Group 2025 DEF 14A (0001104659-25-036829), cassette recorded on main."""
    props = {p.number: p for p in extract_voting_proposals(_load_url_text(UNH_2025_URL))}
    # Issue #2284: Proposal 3 returned AGAINST on main instead of FOR.
    assert props[3].board_recommendation == "FOR"
    assert props[1].board_recommendation == "FOR"
    assert props[2].board_recommendation == "FOR"
    assert props[5].board_recommendation == "AGAINST"


@pytest.mark.vcr
def test_exxon_mobil_2018_def14a_control_recommendations():
    """Exxon Mobil 2018 DEF 14A (0001193125-18-115091) control, cassette recorded on main."""
    props = {p.number: p for p in extract_voting_proposals(_load_url_text(XOM_2018_URL))}
    # Control: shareholder proposals 4, 5, and 7 must stay AGAINST (and 6 becomes AGAINST).
    assert props[4].board_recommendation == "AGAINST"
    assert props[5].board_recommendation == "AGAINST"
    assert props[6].board_recommendation == "AGAINST"
    assert props[7].board_recommendation == "AGAINST"
    assert props[1].board_recommendation == "FOR"
    assert props[2].board_recommendation == "FOR"
    assert props[3].board_recommendation == "FOR"


@pytest.mark.vcr
def test_disney_2022_def14a_recommendations():
    """Walt Disney 2022 DEF 14A (0001193125-22-012592), cassette recorded on main."""
    props = {p.number: p for p in extract_voting_proposals(_load_url_text(DIS_2022_URL))}
    # Proxy card: "recommends you vote FOR the following proposals:" heads items 2 and 3.
    assert props[2].board_recommendation == "FOR"
    assert props[3].board_recommendation == "FOR"
    # "recommends you vote AGAINST the following proposals:" heads the shareholder items.
    assert props[4].board_recommendation == "AGAINST"
    assert props[5].board_recommendation == "AGAINST"


@pytest.mark.vcr
def test_cavium_2012_def14a_recommends_its_nominee():
    """Cavium 2012 DEF 14A (0001193125-12-178826), cassette recorded on main."""
    props = {p.number: p for p in extract_voting_proposals(_load_url_text(CAVM_2012_URL))}
    assert props[1].proposal_type == "director_election"
    assert props[1].board_recommendation == "FOR"
    # "THE BOARD OF DIRECTORS RECOMMENDS A VOTE IN FAVOR OF PROPOSAL 2." (and 3)
    assert props[2].board_recommendation == "FOR"
    assert props[3].board_recommendation == "FOR"


@pytest.mark.vcr
def test_marygold_2026_def14a_recommends_its_nominees():
    """Marygold 2026 DEF 14A (0001493152-26-043868), cassette recorded on main."""
    props = {p.number: p for p in extract_voting_proposals(_load_url_text(MGLD_2026_URL))}
    assert props[1].proposal_type == "director_election"
    assert props[1].board_recommendation == "FOR"
    assert props[2].board_recommendation == "FOR"
