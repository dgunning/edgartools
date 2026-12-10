"""A finished quarter whose SEC full index has no rows is rebuilt from the daily indexes.

SEC's 2026-12-05 rebuild of Archives/edgar/full-index left 2012 Q2, Q3 and Q4 as a
header with no rows, so get_filings(2012, 3) returned 0 filings with no warning. The
fixtures are SEC's files as served on 2026-12-10: the header-only 2012 Q3 form and xbrl
indexes, and two daily form indexes (tests/fixtures/full_index/README.md and
tests/fixtures/daily_index/README.md).
"""
import gzip
import logging
from datetime import date
from pathlib import Path

import pytest

import edgar._filings as filings_module
from edgar._filings import fetch_filing_index
from edgar.exceptions import EdgarError, TransportError

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parent.parent / "fixtures"
Q3_DAILY = "form.20120926.idx"   # 1,893 rows, 1,837 filed in 2012 Q3
Q4_DAILY = "form.20121004.idx"   # 2,420 rows, 53 filed in 2012 Q3 and disseminated late


def _fixture_for(url: str) -> Path:
    path = url.split("/Archives/edgar/", 1)[1]
    area, rest = path.split("/", 1)
    if area == "full-index":
        return FIXTURES / "full_index" / rest
    return FIXTURES / "daily_index" / f"{rest}.gz"


@pytest.fixture
def sec(monkeypatch):
    """Serve SEC's 2012 index files from fixtures; URLs in `sec.failing` raise."""
    class FakeSec:
        failing = set()
        listings = {3: [Q3_DAILY], 4: [Q4_DAILY]}

        def download_text(self, url):
            if url.rsplit("/", 1)[1] in self.failing:
                raise TransportError(f"HTTP 504 from {url}")
            return gzip.decompress(_fixture_for(url).read_bytes()).decode()

        def download_json(self, url):
            quarter = int(url.split("/QTR")[1][0])
            return {"directory": {"item": [{"name": name} for name in self.listings.get(quarter, [])]
                                  + [{"name": "master.20120926.idx"}, {"name": "company.20120926.idx"}]}}

    fake = FakeSec()
    monkeypatch.setattr(filings_module, "download_text", fake.download_text)
    monkeypatch.setattr(filings_module, "download_json", fake.download_json)
    monkeypatch.setattr(filings_module, "current_year_and_quarter", lambda: (2026, 4))
    return fake


def test_empty_past_quarter_is_rebuilt_from_daily_indexes(sec, caplog):
    with caplog.at_level(logging.WARNING):
        (year, quarter), table = fetch_filing_index((2012, 3), "form")

    df = table.to_pandas()
    assert (year, quarter) == (2012, 3)
    # Every row filed in Q3 from both daily files, and nothing filed outside it
    assert len(df) == 1_837 + 53
    assert df.filing_date.min() >= date(2012, 7, 1)
    assert df.filing_date.max() <= date(2012, 9, 30)
    # A filing disseminated and filed on 2012-09-26
    ascena = df[df.accession_number == "0001144204-12-053044"].iloc[0]
    assert (ascena.form, ascena.company, ascena.cik, ascena.filing_date) == (
        "10-K", "Ascena Retail Group, Inc.", 1498301, date(2012, 9, 26))
    # Filed in Q3 but disseminated on 2012-10-04, so it lives in a Q4 daily index
    late = df[df.accession_number == "0001104659-12-050598"].iloc[0]
    assert (late.form, late.company, late.filing_date) == ("485BPOS", "ADVANCED SERIES TRUST", date(2012, 7, 24))
    assert "rebuilt 1,890 filings from 2 daily indexes" in caplog.text


def test_failed_daily_file_in_the_quarter_raises(sec):
    sec.failing = {Q3_DAILY}
    with pytest.raises(TransportError, match=r"2012 Q3 is empty .* 1 of the daily indexes .* could not be downloaded") as raised:
        fetch_filing_index((2012, 3), "form")
    assert raised.value.url.endswith(f"daily-index/2012/QTR3/{Q3_DAILY}")


def test_quarter_with_no_rows_in_any_daily_index_raises(sec):
    sec.listings = {3: [], 4: []}
    with pytest.raises(EdgarError, match=r"2012 Q3 is empty .* daily indexes returned no filings either"):
        fetch_filing_index((2012, 3), "form")


def test_failed_next_quarter_daily_file_is_skipped_with_a_warning(sec, caplog):
    sec.failing = {Q4_DAILY}
    with caplog.at_level(logging.WARNING):
        _, table = fetch_filing_index((2012, 3), "form")
    assert table.num_rows == 1_837
    assert "skipped 1 of 1 next-quarter daily indexes" in caplog.text


def test_daily_file_is_retried_once(sec, monkeypatch):
    calls = []
    serve = sec.download_text

    def flaky(url):
        calls.append(url)
        if url.endswith(Q3_DAILY) and calls.count(url) == 1:
            raise TransportError(f"HTTP 504 from {url}")
        return serve(url)

    monkeypatch.setattr(filings_module, "download_text", flaky)
    _, table = fetch_filing_index((2012, 3), "form")
    assert table.num_rows == 1_837 + 53


def test_empty_xbrl_index_returns_no_rows_with_a_warning(sec, caplog):
    # There is no daily xbrl index to rebuild from, and the header-only file used to
    # fail inside pyarrow with "no kernel matching input types (null)"
    with caplog.at_level(logging.WARNING):
        _, table = fetch_filing_index((2012, 3), "xbrl")
    assert table.num_rows == 0
    assert "Use index='form'" in caplog.text


def test_empty_current_quarter_is_not_rebuilt(sec, monkeypatch):
    # The current quarter's index can legitimately be empty on its first day
    monkeypatch.setattr(filings_module, "current_year_and_quarter", lambda: (2012, 3))
    _, table = fetch_filing_index((2012, 3), "form")
    assert table.num_rows == 0
