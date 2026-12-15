"""
Regression test for Issue #2125: Note.text was None when the note's text was tagged with a
text fact that isn't a TextBlock.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2125

Dell's note 1, "Basis of Presentation", is tagged us-gaap:BasisOfAccounting, and Note.text
read only TextBlocks. A note with no TextBlock now falls back to its longest fact formatted
as HTML, as a note's text is. Plain strings, such as the names and dates of an insider
trading arrangement, are not taken for the note's text.

Offline: Dell's 10-Q for the quarter ended 2020-05-01 (accession 0001571996-20-000034),
verbatim and gzipped under tests/fixtures/xbrl_gz/dell/10q_202005 with its FilingSummary.xml.
Notes built from it equal those of the live filing (checked 2026-12-15).
"""
from unittest.mock import Mock

import pytest

from edgar.xbrl.notes import Note
from tests.issues.regression._note_text_fixtures import load_notes

pytestmark = pytest.mark.fast


@pytest.fixture(scope="module")
def basis(tmp_path_factory):
    return load_notes("dell/10q_202005", tmp_path_factory.mktemp("dell"))["Basis of Presentation"]


def test_note_without_a_textblock_reads_its_text_fact(basis):
    assert basis.statement.text_blocks() == []
    text = " ".join(basis.text.split())
    assert text.startswith("NOTE 1 - BASIS OF PRESENTATION References in these Notes to the "
                           "Condensed Consolidated Financial Statements to the “Company” or "
                           "“Dell Technologies” mean Dell Technologies Inc.")
    assert text.endswith("The impact of the adoption of this standard was immaterial to the "
                         "Condensed Consolidated Financial Statements.")


def test_html_reads_the_same_fact(basis):
    assert basis.html.lstrip().startswith("<")
    assert "BASIS OF PRESENTATION" in basis.html


def test_plain_string_facts_are_not_note_text():
    """Disney's "Insider Trading Arrangements" note carries only ecd facts such as a name, a
    title and dates: still no text."""
    statement = Mock()
    statement.text_blocks.return_value = []
    statement.get_raw_data.return_value = [
        {"concept": "ecd_TrdArrIndName", "values": {"d": "Sonia L. Coleman"}},
        {"concept": "ecd_TrdArrIndTitle",
         "values": {"d": "Senior Executive Vice President, Chief People Officer"}},
        {"concept": "ecd_TrdArrAdoptionDate", "values": {"d": "August 27, 2026"}},
    ]
    note = Note(number=20, title="Insider Trading Arrangements", short_name="Insider Trading Arrangements",
                role="r", statement=statement)
    assert note.text is None
