"""TenD rendering crashed when the Filing's date was a string.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2092

``Filing.__init__`` takes ``filing_date`` as a string and stores it unchanged, so a Filing built
directly (as the crash sweep does) carries '2026-12-01' rather than a ``date``. ``TenD.filing_date``
passed it through despite its ``-> date`` annotation, and ``TenD.__rich__`` then called
``.strftime`` on it: AttributeError. ``TenD.filing_date`` now parses an ISO string.

Ground truth: Wells Fargo Commercial Mortgage Trust 2026-5C10, 10-D, accession
0001888524-26-022008, filed 2026-12-01 (CIK 2136440), the filing the sweep reported.
"""
from datetime import date

import pytest
from rich.console import Console

from edgar import Filing
from edgar.abs.ten_d import TenD

ACCESSION = "0001888524-26-022008"


def _filing(filing_date):
    return Filing(cik=2136440, company="Wells Fargo Commercial Mortgage Trust 2026-5C10",
                  form="10-D", filing_date=filing_date, accession_no=ACCESSION)


@pytest.mark.fast
def test_string_filing_date_is_parsed():
    assert TenD(_filing("2026-12-01")).filing_date == date(2026, 12, 1)


@pytest.mark.fast
def test_date_filing_date_is_unchanged():
    assert TenD(_filing(date(2026, 12, 1))).filing_date == date(2026, 12, 1)


@pytest.mark.fast
def test_malformed_filing_date_raises():
    with pytest.raises(ValueError, match="Invalid isoformat"):
        _ = TenD(_filing("12/01/2026")).filing_date


@pytest.mark.network
def test_render_with_string_filing_date():
    console = Console(record=True, width=100)
    console.print(TenD(_filing("2026-12-01")))
    text = console.export_text()
    assert "December 01, 2026" in text
    assert "Oct 20, 2026 to Nov 18, 2026" in text
