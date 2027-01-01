"""On Windows, some filings crashed or showed garbled quotes and dashes.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2308

lxml's Windows wheels bundle libxml2 2.11, the Linux and Mac wheels 2.14. The
older one leaves ``&#146;`` as U+0092 instead of an apostrophe, and loses the
whole document when the DOCTYPE has mismatched quotes. CI runs on Linux, where
the real-filing tests below pass without the fix, so ``repair_html`` is also
tested directly.
"""
from pathlib import Path

import pytest

from edgar import Filing
from edgar.documents import parse_html
from edgar.documents.utils import html_utils
from edgar.offerings.prospectus._fee_table.parsing import _parse_fee_table_html

FEE_TABLES = Path(__file__).parents[2] / "fixtures" / "fee_tables"
BAD_DOCTYPE = """<!DOCTYPE HTML PUBLIC'-//W3C//DTD HTML 3.2//EN">"""
GOOD_DOCTYPE = """<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 3.2//EN">"""


@pytest.fixture
def vcr_cassette_name():
    return "filing_text_baseline_0000065873-05-000060"


@pytest.mark.fast
@pytest.mark.vcr
def test_letter_with_a_malformed_doctype_is_read():
    """ALLTEL's letter to the SEC, accession 0000065873-05-000060."""
    filing = Filing(form="CORRESP", filing_date="2005-11-03", company="ALLTEL CORP",
                    cik=65873, accession_no="0000065873-05-000060")

    text = filing.text()

    assert "One Allied Drive, Little Rock, Arkansas 72202" in text
    assert "June 22, 2005" in text


@pytest.mark.fast
@pytest.mark.parametrize("accession, titles", [
    ("0001193125-25-067858", ["Common Stock, par value $0.0001 per share"]),
    ("0001193125-25-068799", [
        "Debt Securities of Thomson Reuters Corporation",
        "Debt Securities of TR Finance LLC",
        "Guarantees of Debt Securities of Thomson Reuters Corporation",
        "Guarantees of Debt Securities of TR Finance LLC",
    ]),
])
def test_a_row_of_dashes_is_not_a_security(accession, titles):
    """Vigil Neuroscience and Thomson Reuters. Thomson Reuters' F-3/A has no fee
    exhibit, so its fixture is the one from the original F-3, 0001193125-25-057913."""
    html = (FEE_TABLES / f"{accession}_exhibit.html").read_text(encoding="utf-8")

    result = _parse_fee_table_html(html, exhibit_url="https://example.org/ex107.htm")

    assert [s["security_title"] for s in result["securities"]] == titles


@pytest.mark.fast
def test_parsed_text_has_the_real_punctuation():
    html = "<p>the &#147;Company&#148;&#146;s offer</p>"
    assert parse_html(html).text() == "the “Company”’s offer"


@pytest.mark.fast
@pytest.mark.parametrize("raw, repaired", [
    ("a&#146;b", "a&#8217;b"),
    ("a&#0146;b", "a&#8217;b"),
    ("a&#146 b", "a&#8217; b"),
    ("a&#x92;b", "a&#8217;b"),
    ("a&#X97;b", "a&#8212;b"),
    (b"a&#146;b", b"a&#8217;b"),
    (BAD_DOCTYPE + "<p>x</p>", "<p>x</p>"),
    ((BAD_DOCTYPE + "<p>x</p>").encode(), b"<p>x</p>"),
])
def test_repair_html_fixes_what_old_libxml2_cannot_read(raw, repaired):
    assert html_utils.repair_html(raw) == repaired


@pytest.mark.fast
@pytest.mark.parametrize("html", [
    "a&#160;b",          # just outside the range
    "a&#127;b",
    "a&#1460;b",         # starts with 146
    "a&#x92F;b",         # starts with x92
    "a&#129;b",          # no Windows-1252 character
    "a&amp;#146;b",      # escaped, so it is text
    GOOD_DOCTYPE + "<p>x</p>",
    "<!DOCTYPE html><p>it's 5\" wide</p>",
])
def test_repair_html_leaves_other_html_alone(html):
    assert html_utils.repair_html(html) == html
    assert html_utils.repair_html(html.encode()) == html.encode()
