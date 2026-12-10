"""A filing's SGML download failed on httpx2 2.18 when one line passed 1 MiB.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2108

httpx2 2.18.0 caps `Response.iter_lines()` at 1,048,576 characters a line by default and raises
`DecodingError` past it. Filing agents often write a whole inline XBRL document on one line, and
`read_content()` streamed the full submission `.txt` with `iter_lines()`, so `Filing.sgml()` fell
back to the filing homepage and lost the documents. `iter_response_lines()` turns the cap off
where httpx2 has one.

Ground truth: Apple 10-K for FY2024, accession 0000320193-24-000123. The body of its primary
document `aapl-20240928.htm` is one line of 1,502,685 characters (measured from the submission
`.txt`, 2026-12-09).
"""
import httpx2
import pytest

from edgar import find
from edgar.httprequests import iter_response_lines
from edgar.sgml import sgml_common
from edgar.sgml.sgml_common import FilingSGML, read_content

LONG = 1_502_685  # Apple's line, above httpx2's 1,048,576 default


def _response(body: bytes) -> httpx2.Response:
    return httpx2.Response(200, content=body)


@pytest.mark.fast
def test_long_line_is_read_whole():
    body = b"<DOCUMENT>\r\n" + b"x" * LONG + b"\n</DOCUMENT>\n"
    lines = list(iter_response_lines(_response(body)))
    assert [len(line) for line in lines] == [10, LONG, 11]


@pytest.mark.fast
def test_read_content_streams_a_long_line(monkeypatch):
    body = b"<TEXT>\n" + b"y" * LONG + b"\n</TEXT>\n"
    monkeypatch.setattr(sgml_common, "stream_with_retry", lambda url, bypass_cache=False: iter([_response(body)]))
    lines = list(read_content("https://www.sec.gov/Archives/edgar/data/1/x.txt"))
    assert lines == ["<TEXT>\n", "y" * LONG + "\n", "</TEXT>\n"]


@pytest.mark.fast
def test_httpx2_without_a_line_limit_is_called_plainly(monkeypatch):
    """Before 2.18, iter_lines() takes no max_line_length; passing one would raise TypeError."""

    class OldResponse:
        def iter_lines(self):
            yield "a"

    monkeypatch.setattr("edgar.httprequests._ITER_LINES_HAS_LIMIT", False)
    assert list(iter_response_lines(OldResponse())) == ["a"]


@pytest.mark.network
def test_apple_10k_sgml_keeps_its_primary_document():
    filing = find("0000320193-24-000123")
    sgml = FilingSGML.from_filing(filing)
    content = sgml.get_content("aapl-20240928.htm")
    assert max(len(line) for line in content.splitlines()) == LONG
