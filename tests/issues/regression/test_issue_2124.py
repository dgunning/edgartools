"""
Regression test for Issue #2124: Note.text included another note's whole text when the
note's role also listed that note's TextBlock.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2124

PulteGroup's note 1 role lists us-gaap:SegmentReportingDisclosureTextBlock, which is note 3's
only TextBlock, so note 1's text held all of note 3. A block that is another note's only
TextBlock is now left out, unless nothing of the note's own would be left (SanDisk) or the
note's own blocks are only parts of it (AMD). Those two keep the text the filer tagged.

Offline, verbatim and gzipped under tests/fixtures/xbrl_gz with each FilingSummary.xml; notes
built from them equal those of the live filings (checked 2026-12-15):
    PHM   10-K FY2023   0000822416-24-000010   phm/10k_2023
    SNDK  10-Q          0002023554-25-000004   sndk/10q_202412
    AMD   10-Q Q3 2026  0000002488-26-000191   amd/10q_202609
"""
import pytest

from tests.issues.regression._note_text_fixtures import load_notes

pytestmark = pytest.mark.fast

SEGMENT_OPENING = ("Our Homebuilding operations are engaged in the acquisition and development of "
                   "land primarily for residential purposes within the U.S.")


def _flat(text):
    return " ".join(text.split())


@pytest.fixture(scope="module")
def phm(tmp_path_factory):
    return load_notes("phm/10k_2023", tmp_path_factory.mktemp("phm"))


def test_policies_note_leaves_out_the_segment_note(phm):
    policies = phm["Summary of Significant Accounting Policies"]
    assert [b.concept for b in policies.statement.text_blocks()] == [
        "us-gaap_BasisOfPresentationAndSignificantAccountingPoliciesTextBlock",
        "us-gaap_SegmentReportingDisclosureTextBlock"]
    assert SEGMENT_OPENING not in _flat(policies.text)
    assert policies.text == policies.statement.text_blocks()[0].text


def test_segment_note_keeps_its_text(phm):
    assert SEGMENT_OPENING in _flat(phm["Segment Information"].text)


def test_one_block_under_two_notes_stays_in_both(tmp_path_factory):
    """SanDisk tagged printed notes 3 and 4 as one block listed under both roles."""
    notes = load_notes("sndk/10q_202412", tmp_path_factory.mktemp("sndk"))
    geo, revenues = notes[3], notes[4]
    assert geo.title == "Geographic Information and Concentrations of Risk"
    assert revenues.title == "Revenues"
    assert geo.text and geo.text == revenues.text


def test_note_whose_own_block_is_part_of_the_other_keeps_it(tmp_path_factory):
    """AMD's note 2 has as its own block only its last paragraph, which is also in note 1's
    block, so it keeps note 1's block and the repeat is left out."""
    notes = load_notes("amd/10q_202609", tmp_path_factory.mktemp("amd"))
    company, basis = notes[1], notes[2]
    own = basis.statement.text_blocks()[0]
    assert own.concept == "us-gaap_NewAccountingPronouncementsAndChangesInAccountingPrinciplesTextBlock"
    assert own.normalized in _flat(company.text)
    assert basis.text == company.text
