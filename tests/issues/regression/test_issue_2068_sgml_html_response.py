"""SEC's 502 or 504 page where a filing's submission text should be.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2068

SEC sometimes answers a filing's .txt with a 502 Bad Gateway or 504 Gateway
Time-out page. SEC_502_PAGE and SEC_504_PAGE are the bodies SEC served, byte
for byte.

Filing: Tatsuro Ueda's Form 4 for Toyota Motor (TM), 0000947871-26-001066,
filed 2026-11-30. On that day edgartools kept getting SEC_502_PAGE for its .txt
for 4m47s, while a new client got the filing at once.
"""

import pytest

from edgar import Filing
from edgar.httprequests import is_unreachable
from edgar.ownership import Form4
from edgar.sgml import sgml_common
from edgar.sgml.sgml_parser import SECHTMLResponseError

pytestmark = pytest.mark.regression

SEC_502_PAGE = (
    "<html>\r\n"
    "<head><title>502 Bad Gateway</title></head>\r\n"
    "<body>\r\n"
    "<center><h1>502 Bad Gateway</h1></center>\r\n"
    "</body>\r\n"
    "</html>\r\n"
)

SEC_504_PAGE = (
    "<html>\r\n"
    "<head><title>504 Gateway Time-out</title></head>\r\n"
    "<body>\r\n"
    "<center><h1>504 Gateway Time-out</h1></center>\r\n"
    "</body>\r\n"
    "</html>\r\n"
)


@pytest.mark.parametrize("page", [SEC_502_PAGE, SEC_504_PAGE], ids=["502", "504"])
def test_sec_error_pages_are_html_responses_not_missing_filings(page):
    # Filing.sgml() re-raises a FilingNotFoundError without trying anything else.
    with pytest.raises(SECHTMLResponseError):
        sgml_common.parse_submission_text(page)


@pytest.mark.vcr
def test_full_sgml_when_sec_first_answers_with_a_502_page(monkeypatch):
    # Exercise the network-source path regardless of the developer's storage settings.
    monkeypatch.setattr("edgar._filings.is_using_local_storage", lambda: False)
    monkeypatch.setattr("edgar.storage.datamule.is_using_datamule_storage", lambda: False)
    filing = Filing(
        form="4",
        company="Ueda Tatsuro",
        cik=2119451,
        filing_date="2026-11-30",
        accession_no="0000947871-26-001066",
    )
    # The first read gets SEC's 502 page; the refetch goes to SEC.
    monkeypatch.setattr(
        sgml_common, "read_content_as_string", lambda source, *args, **kwargs: SEC_502_PAGE
    )

    sgml = filing.sgml()

    # The values asserted are from the filing's submission text on SEC.
    assert sgml.header.period_of_report == "2026-11-25"
    assert filing.sgml() is sgml
    form4 = filing.obj()
    assert isinstance(form4, Form4)
    assert form4.issuer.name == "TOYOTA MOTOR CORP/"
    award = form4.non_derivative_table.transactions.data.iloc[0]
    assert award["Shares"] == 87
    assert award["Price"] == 21.13


def test_an_html_page_from_sec_is_not_a_network_failure():
    assert not is_unreachable(SECHTMLResponseError("SEC returned HTML"))


def test_a_page_that_survives_the_refetch_raises_and_names_the_url(monkeypatch):
    monkeypatch.setattr("edgar._filings.is_using_local_storage", lambda: False)
    monkeypatch.setattr("edgar.storage.datamule.is_using_datamule_storage", lambda: False)
    filing = Filing(
        form="4",
        company="Ueda Tatsuro",
        cik=2119451,
        filing_date="2026-11-30",
        accession_no="0000947871-26-001066",
    )
    reads, refetches = [], []

    def error_page(source, *args, **kwargs):
        reads.append(source)
        return SEC_502_PAGE

    def error_page_again(source):
        refetches.append(source)
        return SEC_504_PAGE

    # Both the read and the refetch get a page: a proxy, a mirror or a lasting SEC
    # error. It raises rather than returning a homepage-only SGML without a header.
    monkeypatch.setattr(sgml_common, "read_content_as_string", error_page)
    monkeypatch.setattr(sgml_common, "_fetch_url_directly", error_page_again)

    with pytest.raises(SECHTMLResponseError, match="0000947871-26-001066.txt") as raised:
        filing.sgml()

    assert raised.value.url == filing.text_url
    assert reads == [filing.text_url]
    assert refetches == [filing.text_url]
    assert filing._sgml is None
