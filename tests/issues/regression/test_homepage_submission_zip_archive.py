"""The filing index page's submission zip is not listed as an attachment.

GitHub Issue: https://github.com/dgunning/edgartools/issues/674

In December 2026 SEC began adding a row to some filing index pages, after the
"Complete submission text file" row: "Complete submission files archive", a zip
of the whole submission. ``Attachments.load`` read it as one more document, so
``filing.homepage.attachments`` listed the zip, and so did ``filing.attachments``
whenever the SGML fetch failed and the #674 homepage fallback was used. The zip
holds copies of the documents already listed, so ``download()`` fetched them
a second time. It broke ``test_issue_674_fallback_simulation``, which pins the
fallback's document list.

Ground truth: NVIDIA's 10-Q for the quarter ended 2021-05-02, accession
0001045810-21-000064. Its index page, saved verbatim on 2026-12-15 (see the
fixture README), lists seven documents, the submission text file
0001045810-21-000064.txt (7,571,457 bytes), the archive 0001045810-21-000064.zip
(1,999,818 bytes) and six XBRL data files.
"""
import gzip
import pathlib

import pytest

from edgar.attachments import Attachments, FilingHomepage, parse_homepage_html

pytestmark = pytest.mark.fast

ACCESSION = "0001045810-21-000064"
FIXTURE = (pathlib.Path(__file__).parents[2] / "fixtures" / "issues" / "regression"
           / "homepage_zip_archive" / f"{ACCESSION}-index.htm.gz")


def _html() -> bytes:
    return gzip.decompress(FIXTURE.read_bytes())


@pytest.fixture(scope="module")
def homepage() -> FilingHomepage:
    root = parse_homepage_html(_html())
    return FilingHomepage(f"file://{FIXTURE}", root, Attachments.load(root))


def test_the_fixture_has_the_archive_row():
    """Without the row the tests below would pass on the old parser too."""
    html = _html().decode()
    assert "Complete submission files archive" in html
    assert f"{ACCESSION}.zip" in html


def test_the_archive_is_not_an_attachment(homepage):
    names = [a.document for a in homepage.attachments]
    assert f"{ACCESSION}.zip" not in names
    assert names == [
        "nvda-20210502.htm", "ex102globalrsuagreement-20.htm",
        "nvda2022q1ex311.htm", "nvda2022q1ex312.htm",
        "nvda2022q1ex321.htm", "nvda2022q1ex322.htm",
        "nvda-20210502_g1.jpg", f"{ACCESSION}.txt",
        "nvda-20210502.xsd", "nvda-20210502_cal.xml", "nvda-20210502_def.xml",
        "nvda-20210502_lab.xml", "nvda-20210502_pre.xml", "nvda-20210502_htm.xml",
    ]


def test_the_submission_text_file_is_still_found(homepage):
    text = homepage.attachments.text_document
    assert text.document == f"{ACCESSION}.txt"
    assert text.size == 7_571_457


def test_the_primary_document_is_unchanged(homepage):
    primary = homepage.attachments.primary_html_document
    assert primary.document == "nvda-20210502.htm"
    assert primary.document_type == "10-Q"
