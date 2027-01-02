"""Regression tests for voting_proposals reading a cited 10-K item as a proposal.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2295

A proxy that cites its annual report, such as "Item 7. Management's Discussion
and Analysis" or "Part II, Item 8", got an extra proposal 7 or 8 that is not on
the ballot, because ``_PROPOSAL_PATTERN`` accepts "Item N" anywhere in the text.

The three VCR tests replay the primary DEF 14A document (one request each),
recorded from live SEC against main (f87bbd29) on 2026-12-30:
- Macy's 2021 (0001104659-21-047086): ballot items 1-4
- aTyr Pharma 2026 (0001339970-26-000021): proposals 1-5
- Mastercard 2025 (0001141391-25-000078): proposals 1-8, the control
"""

import pytest

from edgar.documents import HTMLParser, ParserConfig
from edgar.documents.utils.html_utils import remove_xml_declaration
from edgar.httprequests import download_file
from edgar.proxy.html_extractor import extract_voting_proposals

pytestmark = pytest.mark.fast

MACYS_2021_URL = "https://www.sec.gov/Archives/edgar/data/794367/000110465921047086/tm213648-1_def14a.htm"
ATYR_2026_URL = "https://www.sec.gov/Archives/edgar/data/1339970/000133997026000021/atyr-20260326.htm"
MASTERCARD_2025_URL = "https://www.sec.gov/Archives/edgar/data/1141391/000114139125000078/ma-20250428.htm"

BALLOT = "Proposal 1: Election of Directors named in this proxy statement\nProposal 2: Ratification of the appointment of the auditor\n"


def _proposals(url: str) -> dict:
    html = remove_xml_declaration(download_file(url))
    text = HTMLParser(ParserConfig(form="DEF 14A")).parse(html).text()
    return {p.number: p for p in extract_voting_proposals(text)}


def _numbers(text: str) -> list[int]:
    return [p.number for p in extract_voting_proposals(text)]


@pytest.mark.vcr
def test_macys_2021_mdna_citation_is_not_proposal_7():
    props = _proposals(MACYS_2021_URL)
    assert sorted(props) == [1, 2, 3, 4]
    assert "2021 EQUITY AND INCENTIVE COMPENSATION PLAN" in props[4].description


@pytest.mark.vcr
def test_atyr_2026_part_ii_citation_is_not_proposal_8():
    assert sorted(_proposals(ATYR_2026_URL)) == [1, 2, 3, 4, 5]


@pytest.mark.vcr
def test_mastercard_2025_keeps_its_real_proposal_7():
    props = _proposals(MASTERCARD_2025_URL)
    assert sorted(props) == [1, 2, 3, 4, 5, 6, 7, 8]
    assert props[7].proposal_type == "shareholder_proposal"
    assert "racial equity a" in props[7].description


@pytest.mark.parametrize(
    "citation",
    [
        # Title only, no "Part" (0001079973-26-000543)
        "See Item 12. Security Ownership of Certain Beneficial Owners and Management and Related Stockholder Matters.",
        # 0001193125-26-151305
        "is included beginning on page 42 under Part II, Item 7 - Management’s Discussion and Analysis of Financial Condition",
        # The title wraps onto the next line
        "see Item 8. Financial Statements and\nSupplementary Data in our Annual Report",
        # Only the "Part" prefix gives it away
        "as disclosed in Part III, Item 11. Executive Compensation of our Form 10-K/A",
        # 0001045309-20-000052
        "as described in Item 8 (Financial Statements and Supplementary Data) under Note 15",
        # 0000018926-26-000024
        "ITEM 8. Consolidated Financial Statements and Supplementary Data",
        # 0001653477-19-000071: a quoted title attributed to the report
        "see “Item 8. Financial Statements” in our 2018 Form 10-K",
        # A Form 10-Q item
        "see Item 4. Controls and Procedures in our Quarterly Report on Form 10-Q",
    ],
)
def test_report_item_citation_is_not_a_proposal(citation):
    assert _numbers(f"{BALLOT}{citation}\n") == [1, 2]


def test_citation_does_not_take_the_number_of_a_later_proposal():
    text = (
        "Item 1: Election of Directors named in this proxy statement\n"
        "Our results are discussed in Item 2. Management's Discussion and Analysis of our Form 10-Q.\n"
        "Item 2: Ratification of the appointment of the auditor\n"
    )
    props = extract_voting_proposals(text)
    assert [p.number for p in props] == [1, 2]
    assert props[1].proposal_type == "auditor_ratification"


@pytest.mark.parametrize(
    "ballot_item",
    [
        # MDC Partners 2021 (0001104659-21-063909) lists its financial statements as Item 1 of the meeting
        "Item 3 – Financial Statements for the year ended December 31, 2020",
        "Item 3. Executive Compensation Advisory Vote",
        "Item 3. Business Combination with Example Corp.",
        # A ballot item that is itself about the annual report
        "Item 3. Resolution to receive the Company's Annual Report on Form 10-K",
        # A heading in a proxy that is itself divided into parts
        "PART II\n\nItem 3. Approval of the 2026 Employee Stock Purchase Plan",
        # Only "Item N" cites a report; "Proposal N" is always the proxy's own
        "Proposal 3: Controls and Procedures report requested by a stockholder",
    ],
)
def test_ballot_items_that_resemble_a_citation_are_kept(ballot_item):
    assert _numbers(f"{BALLOT}{ballot_item}\n") == [1, 2, 3]
