"""get_filings(form=...) falls back to the last quarter while the new year has no filings.

On 2027-01-01 SEC answered 403 for the 2027 Q1 index, because nothing had been filed yet.
get_filings() returned 2026 Q4, but get_filings(form="4") returned no filings. The index
rows below are SEC's own lines from the 2026 Q4 form index as served that day.
"""
import pytest

import edgar._filings as filings_module
from edgar import get_filings
from edgar.exceptions import TransportError

pytestmark = pytest.mark.fast

HEADER = """\
Description:           Master Index of EDGAR Dissemination Feed by Form Type
Last Data Received:    December 31, 2026
Comments:              webmaster@sec.gov
Anonymous FTP:         ftp://ftp.sec.gov/edgar/




Form Type   Company Name                                                  CIK         Date Filed  File Name
---------------------------------------------------------------------------------------------------------------------------------------------
"""
Q4_2026 = HEADER + """\
10-K             Adapti, Inc.                                                  1420924     2026-12-31  edgar/data/1420924/0001493152-26-059104.txt         
4                5E Advanced Materials, Inc.                                   1888654     2026-12-31  edgar/data/1888654/0001168534-26-000013.txt         
4/A              Bellevue Capital Partners, LLC                                1907225     2026-12-31  edgar/data/1907225/0000950142-26-003409.txt         
8-K              ABVC BIOPHARMA, INC.                                          1173313     2026-12-31  edgar/data/1173313/0001213900-26-134567.txt         
"""
FORM_4, FORM_4A = "0001168534-26-000013", "0000950142-26-003409"
EIGHT_K, TEN_K = "0001213900-26-134567", "0001493152-26-059104"


@pytest.fixture
def sec(monkeypatch):
    """SEC on 2027-01-01. Set `sec["2027/QTR1"]` to give the new year an index."""
    indexes = {"2026/QTR4": Q4_2026}

    def download_text(url):
        for quarter, text in indexes.items():
            if f"/full-index/{quarter}/" in url:
                return text
        raise TransportError(f"HTTP 403 from {url}", url=url, status_code=403)

    monkeypatch.setattr(filings_module, "download_text", download_text)
    monkeypatch.setattr(filings_module, "current_year_and_quarter", lambda: (2027, 1))
    monkeypatch.setattr(filings_module, "is_start_of_quarter", lambda: True)
    return indexes


def _accessions(filings):
    return set(filings.data["accession_number"].to_pylist())


@pytest.mark.parametrize("new_year_index", [None, HEADER], ids=["no index yet", "index without rows"])
@pytest.mark.parametrize("arguments, expected", [
    ({}, {FORM_4, FORM_4A, EIGHT_K, TEN_K}),
    ({"form": "4"}, {FORM_4, FORM_4A}),
    ({"form": "4", "amendments": False}, {FORM_4}),
    ({"form": ["8-K", "10-K"]}, {EIGHT_K, TEN_K}),
    ({"priority_sorted_forms": ["4"]}, {FORM_4, FORM_4A, EIGHT_K, TEN_K}),
])
def test_last_quarter_is_used_until_the_year_has_filings(sec, new_year_index, arguments, expected):
    if new_year_index:
        sec["2027/QTR1"] = new_year_index
    assert _accessions(get_filings(**arguments)) == expected


@pytest.mark.parametrize("arguments", [
    {"year": 2027},
    {"year": 2027, "quarter": 1, "form": "4"},
    {"filing_date": "2027-01-01"},
    {"filing_date": "2027-01-01:", "form": "4"},
])
def test_a_requested_period_without_filings_stays_empty(sec, arguments):
    assert len(get_filings(**arguments)) == 0


def test_no_fallback_once_the_year_has_filings(sec):
    # Synthetic: the 8-K line with a 2027 date, standing in for the first filing of the year
    sec["2027/QTR1"] = HEADER + Q4_2026.splitlines()[-1].replace("2026-12-31", "2027-01-04") + "\n"
    assert len(get_filings(form="4")) == 0
    assert _accessions(get_filings(form="8-K")) == {EIGHT_K}
