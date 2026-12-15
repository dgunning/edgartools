"""
Regression test for Issue #2123: Note.text returned the same text twice when two TextBlocks
in a note held the same text.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2123

Apple's Leases note lists us-gaap:LesseeOperatingLeasesTextBlock and
us-gaap:LesseeFinanceLeasesTextBlock, and Apple put the whole note in both. Statement.text()
joined every TextBlock of the role, so every paragraph appeared twice. A block whose text is
already in the note, as an exact repeat or wholly inside a longer block, is now left out.

Offline: Apple's FY2021 10-K (accession 0000320193-21-000105), verbatim and gzipped under
tests/fixtures/xbrl_gz/aapl/10k_2021 with its FilingSummary.xml. Notes built from it equal
those of the live filing (checked 2026-12-15).
"""
import pytest

from tests.issues.regression._note_text_fixtures import load_notes

pytestmark = pytest.mark.fast

OPENING = ("The Company has lease arrangements for certain equipment and facilities, "
           "including retail, corporate, manufacturing and data center space.")


@pytest.fixture(scope="module")
def leases(tmp_path_factory):
    return load_notes("aapl/10k_2021", tmp_path_factory.mktemp("aapl"))["Leases"]


def _flat(text):
    return " ".join(text.split())


def test_both_blocks_hold_the_same_note(leases):
    first, second = leases.statement.text_blocks()
    assert first.concept == "us-gaap_LesseeOperatingLeasesTextBlock"
    assert second.concept == "us-gaap_LesseeFinanceLeasesTextBlock"
    assert first.normalized == second.normalized


def test_note_text_holds_the_note_once(leases):
    assert _flat(leases.text).count(OPENING) == 1
    assert leases.text == leases.statement.text_blocks()[0].text


def test_statement_text_and_html_hold_it_once(leases):
    assert _flat(leases.statement.text()).count(OPENING) == 1
    assert leases.html.count("<") > 0
    assert leases.html == leases.statement.text_blocks(raw_html=True)[0].text
