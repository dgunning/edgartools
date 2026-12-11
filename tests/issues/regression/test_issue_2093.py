"""GitHub Issue: https://github.com/dgunning/edgartools/issues/2093

A dropped connection during a bulk archive download kept nothing: every retry,
and every later call, started again from byte zero. The daily feed archives run
to gigabytes, so on a slow or flaky link a download could fail for good after
hundreds of megabytes had already arrived.

The download now keeps the received bytes in ``<data_directory>/<archive>.part``
beside the destination and asks only for the rest (``Range`` plus ``If-Range``).
A fake transport stands in for the SEC, so nothing here touches the network.
"""

import asyncio
import gzip as _gzip
import io
import logging
import os
import threading
import time
import zipfile
from datetime import datetime, timedelta

import httpx2
import pytest

import edgar.settings
from edgar import httprequests
from edgar.storage import _management
from tests.test_bulk_refresh_atomicity import FILES, PREVIOUS, tree

pytestmark = pytest.mark.fast

download_bulk_data = httprequests.download_bulk_data.__wrapped__
URL = "https://example.invalid/bulk.zip"
ETAG = '"v1"'


def archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as handle:
        for name, value in FILES.items():
            handle.writestr(name, value)
    return buffer.getvalue()


BODY = archive()


class Dropped(httpx2.AsyncByteStream):
    """Send ``cut`` bytes of the body, then lose the connection."""

    def __init__(self, body: bytes, cut=None):
        self.body, self.cut = body, cut

    async def __aiter__(self):
        if self.cut is None:
            yield self.body
            return
        if self.cut:
            yield self.body[: self.cut]
        raise httpx2.ReadError("peer closed connection without sending complete message body")


class Server:
    """A file server that honours Range and If-Range, with scripted failures.

    ``cap`` limits each 206 to that many bytes. ``gzip`` serves the body with
    ``Content-Encoding: gzip``, as a proxy might; ranges then count encoded bytes.
    """

    def __init__(self, body=BODY, etag=ETAG, cuts=(), shift=0, status=None, cap=None, gzip=False):
        self.body = _gzip.compress(body, mtime=0) if gzip else body
        self.etag, self.cuts, self.shift, self.status, self.cap, self.gzip = etag, list(cuts), shift, status, cap, gzip
        self.requests, self.sent = [], 0

    def handler(self, request):
        self.requests.append(request)
        if self.status:
            return httpx2.Response(self.status)
        start, status = 0, 200
        wanted, validator = request.headers.get("Range"), request.headers.get("If-Range")
        if wanted and self.etag and validator == self.etag:
            start, status = int(wanted.removeprefix("bytes=").removesuffix("-")), 206
            if start >= len(self.body):
                # What SEC sends for a range past the end of the file.
                return httpx2.Response(416, headers={"Content-Range": f"bytes */{len(self.body)}"})
        body = self.body[start:]
        if status == 206 and self.cap:
            body = body[: self.cap]
        headers = {"Content-Length": str(len(body))}
        if self.etag:
            headers["ETag"] = self.etag
        if self.gzip:
            headers["Content-Encoding"] = "gzip"
        if status == 206:
            headers["Content-Range"] = f"bytes {start + self.shift}-{start + len(body) - 1}/{len(self.body)}"
        cut = self.cuts.pop(0) if self.cuts else None
        self.sent += len(body) if cut is None else cut
        return httpx2.Response(status, headers=headers, stream=Dropped(body, cut))


def run(root, server):
    async def call():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(server.handler)) as client:
            return await download_bulk_data(URL, root, client=client, disable_progress=True)

    return asyncio.run(call())


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    # The pause between attempts is policy, not behaviour under test.
    monkeypatch.setattr(httprequests, "_resume_delay", lambda stalls: 0, raising=False)


def part(root):
    return root / "bulk.zip.part"


def left_behind(root):
    """What a finished download leaves: the cache, the coordinator and the part's lock
    (lock files are kept, never unlinked, so their inode stays stable)."""
    return {root / "bulk", root / ".bulk.lock", root / ".bulk.zip.part.lock"}


def test_clean_download_leaves_only_the_cache(tmp_path):
    server = Server()
    assert tree(run(tmp_path, server)) == FILES
    assert set(tmp_path.iterdir()) == left_behind(tmp_path)
    assert len(server.requests) == 1
    assert "Range" not in server.requests[0].headers


def test_dropped_connections_resume_instead_of_starting_over(tmp_path):
    server = Server(cuts=[100, 0, 150])
    assert tree(run(tmp_path, server)) == FILES
    ranges = [(r.headers.get("Range"), r.headers.get("If-Range")) for r in server.requests]
    assert ranges == [(None, None), ("bytes=100-", ETAG), ("bytes=100-", ETAG), ("bytes=250-", ETAG)]
    # Every byte crossed the wire once.
    assert server.sent == len(BODY)
    assert set(tmp_path.iterdir()) == left_behind(tmp_path)


def test_a_failed_call_keeps_the_part_beside_the_cache_and_the_next_call_continues(tmp_path):
    flaky = Server(cuts=[120] + [0] * 50)
    with pytest.raises(IOError, match="Failed to download"):
        run(tmp_path, flaky)
    # The part is in the data directory, not in the per-call staging directory,
    # which is removed on failure.
    assert part(tmp_path).read_bytes() == BODY[:120]
    assert list(tmp_path.glob(".bulk-*")) == []
    assert not (tmp_path / "bulk").exists()

    healthy = Server()
    assert tree(run(tmp_path, healthy)) == FILES
    assert healthy.requests[0].headers["Range"] == "bytes=120-"
    assert healthy.sent == len(BODY) - 120
    assert not part(tmp_path).exists()


def test_changed_file_on_the_server_replaces_the_part(tmp_path):
    part(tmp_path).write_bytes(b"bytes of an older archive")
    (tmp_path / "bulk.zip.part.etag").write_text('"v0"', encoding="utf-8")
    server = Server()
    assert tree(run(tmp_path, server)) == FILES
    assert server.requests[0].headers["If-Range"] == '"v0"'
    assert set(tmp_path.iterdir()) == left_behind(tmp_path)


def test_partial_content_at_the_wrong_offset_is_never_appended(tmp_path):
    server = Server(cuts=[100], shift=7)
    assert tree(run(tmp_path, server)) == FILES
    # The 206 for the wrong range is dropped, and the file comes again from zero.
    assert [r.headers.get("Range") for r in server.requests] == [None, "bytes=100-", None]


@pytest.mark.parametrize("etag", [None, 'W/"v1"'])
def test_without_a_strong_etag_a_part_is_not_resumed(tmp_path, etag):
    server = Server(etag=etag, cuts=[100])
    assert tree(run(tmp_path, server)) == FILES
    assert [r.headers.get("Range") for r in server.requests] == [None, None]


def test_an_incomplete_archive_is_never_published(tmp_path):
    target = tmp_path / "bulk"
    target.mkdir()
    for name, content in PREVIOUS.items():
        (target / name).write_bytes(content)
    server = Server(cuts=[100] + [0] * 50)
    with pytest.raises(IOError, match="Failed to download"):
        run(tmp_path, server)
    assert tree(target) == PREVIOUS
    # One request with progress, then the cap on attempts that add nothing.
    assert len(server.requests) == 1 + httprequests.BULK_RESUME_STALLS


def test_attempts_are_capped_even_while_bytes_trickle_in(tmp_path):
    server = Server(cuts=[1] * 100)
    with pytest.raises(IOError, match="Failed to download"):
        run(tmp_path, server)
    assert len(server.requests) == httprequests.BULK_RESUME_ATTEMPTS
    assert part(tmp_path).read_bytes() == BODY[: httprequests.BULK_RESUME_ATTEMPTS]


def test_error_status_is_not_retried_and_keeps_the_part(tmp_path):
    part(tmp_path).write_bytes(BODY[:50])
    (tmp_path / "bulk.zip.part.etag").write_text(ETAG, encoding="utf-8")
    server = Server(status=404)
    with pytest.raises(IOError, match="HTTP 404"):
        run(tmp_path, server)
    assert len(server.requests) == 1
    assert part(tmp_path).read_bytes() == BODY[:50]


class Paused(httpx2.AsyncByteStream):
    """Send the body in two halves with a pause between, counting open responses."""

    def __init__(self, counter: dict):
        self.counter = counter

    async def __aiter__(self):
        self.counter["open"] += 1
        self.counter["most"] = max(self.counter["most"], self.counter["open"])
        try:
            half = len(BODY) // 2
            yield BODY[:half]
            await asyncio.sleep(0.3)  # the other call starts while this one is mid-download
            yield BODY[half:]
        finally:
            self.counter["open"] -= 1


def test_two_calls_for_one_archive_in_one_event_loop_both_finish(tmp_path):
    """The part's lock is held for the whole download, so waiting for it must not block
    the event loop: a blocking wait stops the loop the first call needs, and both hang."""
    counter = {"open": 0, "most": 0}

    def handler(request):
        return httpx2.Response(200, headers={"Content-Length": str(len(BODY)), "ETag": ETAG},
                               stream=Paused(counter))

    async def both():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
            return await asyncio.gather(
                *(download_bulk_data(URL, tmp_path, client=client, disable_progress=True) for _ in range(2)))

    outcome = {}
    # A thread with a deadline: a blocked event loop cannot time itself out.
    worker = threading.Thread(target=lambda: outcome.update(paths=asyncio.run(both())), daemon=True)
    worker.start()
    worker.join(timeout=20)
    assert not worker.is_alive(), "two concurrent calls for one archive hung"
    assert outcome["paths"] == [tmp_path / "bulk", tmp_path / "bulk"]
    assert tree(tmp_path / "bulk") == FILES
    # One writer per part: the second download starts only after the first has finished.
    assert counter["most"] == 1
    assert set(tmp_path.iterdir()) == left_behind(tmp_path)


def test_stream_file_is_left_alone(tmp_path, monkeypatch):
    async def refuse(*args, **kwargs):
        raise AssertionError("download_bulk_data must not use stream_file")

    monkeypatch.setattr(httprequests, "stream_file", refuse)
    assert tree(run(tmp_path, Server())) == FILES
    assert "stream_file" in httprequests.__all__


def test_content_range_of_a_real_sec_archive():
    # Measured 2026-12-01: a ranged GET for the first 1,024 bytes of
    # https://www.sec.gov/Archives/edgar/Feed/2026/QTR4/20261116.nc.tar.gz
    # answered 206 with this header.
    assert httprequests._content_range("bytes 0-1023/3143880329") == (0, 3143880329)
    assert httprequests._content_range("bytes 100-199/*") == (100, None)
    assert httprequests._content_range(None) == (None, None)
    # The form a 416 carries (RFC 9110 section 14.4): no range, only the length.
    assert httprequests._content_range("bytes */3143880329") == (None, 3143880329)


def stored_part(root, data, etag=ETAG):
    part(root).write_bytes(data)
    (root / "bulk.zip.part.etag").write_text(etag, encoding="utf-8")


def test_a_complete_part_is_published_when_the_range_is_past_its_end(tmp_path):
    # The process stopped after the last byte landed but before the part was moved.
    stored_part(tmp_path, BODY)
    server = Server()
    assert tree(run(tmp_path, server)) == FILES
    assert [r.headers.get("Range") for r in server.requests] == [f"bytes={len(BODY)}-"]
    assert server.sent == 0
    assert set(tmp_path.iterdir()) == left_behind(tmp_path)


def test_a_part_longer_than_the_file_is_downloaded_again(tmp_path):
    stored_part(tmp_path, BODY + b"stray")
    server = Server()
    assert tree(run(tmp_path, server)) == FILES
    assert [r.headers.get("Range") for r in server.requests] == [f"bytes={len(BODY) + 5}-", None]


def test_an_encoded_response_is_not_resumed(tmp_path):
    # Decoded bytes on disk do not line up with ranges over the encoded body.
    server = Server(gzip=True, cuts=[60])
    assert tree(run(tmp_path, server)) == FILES
    assert [r.headers.get("Range") for r in server.requests] == [None, None]


def test_an_encoded_range_is_never_appended(tmp_path):
    stored_part(tmp_path, BODY[:50])
    server = Server(gzip=True)
    assert tree(run(tmp_path, server)) == FILES
    assert [r.headers.get("Range") for r in server.requests] == ["bytes=50-", None]


def test_short_ranges_that_add_bytes_do_not_use_up_the_attempts(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=httprequests.logger.name)
    stored_part(tmp_path, BODY[:1])
    server = Server(cap=4)
    assert tree(run(tmp_path, server)) == FILES
    assert len(server.requests) > httprequests.BULK_RESUME_ATTEMPTS
    resumes = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Resuming")]
    assert resumes and all(message.endswith("incomplete response") for message in resumes)


def test_a_second_download_of_the_same_archive_says_it_is_waiting(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=httprequests.logger.name)
    result = {}
    with httprequests._bulk_file_lock(tmp_path / ".bulk.zip.part.lock"):
        worker = threading.Thread(target=lambda: result.update(path=run(tmp_path, Server())))
        worker.start()
        deadline = time.monotonic() + 10
        while "Waiting" not in caplog.text and time.monotonic() < deadline:
            time.sleep(0.01)
        assert worker.is_alive()
    worker.join(10)
    waits = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Waiting")]
    assert waits == [f"Waiting for another bulk download to release {tmp_path / '.bulk.zip.part.lock'}"]
    assert tree(result["path"]) == FILES


@pytest.fixture
def data_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(edgar.settings, "get_edgar_data_directory", lambda: tmp_path)
    monkeypatch.setattr(_management, "_storage_cache", None)
    filings = tmp_path / "filings"
    (filings / datetime.now().strftime("%Y%m%d")).mkdir(parents=True)
    (filings / datetime.now().strftime("%Y%m%d") / "0000000000-26-000001.nc").write_bytes(b"a filing")
    # Where download_bulk_data leaves them: beside the directory it fills.
    parts = {
        tmp_path / "companyfacts.zip.part": b"c" * 1000,
        tmp_path / "companyfacts.zip.part.etag": b'"c1"',
        filings / "20261116.nc.tar.gz.part": b"f" * 2000,
        filings / "20261116.nc.tar.gz.part.etag": b'"f1"',
    }
    for path, data in parts.items():
        path.write_bytes(data)
    # The companyfacts part was abandoned 60 days ago; the feed part is in use.
    old = (datetime.now() - timedelta(days=60)).timestamp()
    for path in (tmp_path / "companyfacts.zip.part", tmp_path / "companyfacts.zip.part.etag"):
        os.utime(path, (old, old))
    return tmp_path, parts


def test_storage_info_counts_partial_downloads(data_directory):
    root, parts = data_directory
    today = datetime.now()
    (root / "filings" / today.strftime("%Y%m%d") / "0000000000-26-000002.nc.gz").write_bytes(b"z" * 30)
    info = _management.storage_info(force_refresh=True)
    assert info.by_type["partial_downloads"] == 4
    assert info.by_type["filings"] == 2
    assert info.file_count == 6
    assert info.filing_count == 2
    assert info.by_year == {today.year: 2}
    part_bytes = sum(len(data) for data in parts.values())
    assert info.total_size_compressed == part_bytes + len(b"a filing") + 30
    # A .gz file counts as about 70% smaller than its content.
    assert info.total_size_bytes == part_bytes + len(b"a filing") + 100


def test_analyze_storage_reports_partial_downloads(data_directory):
    analysis = _management.analyze_storage(force_refresh=True)
    assert any("4 partial download files" in issue for issue in analysis.issues)
    assert any("partial_only=True" in recommendation for recommendation in analysis.recommendations)


def test_cleanup_storage_removes_partial_downloads_by_age(data_directory):
    root, parts = data_directory
    abandoned = [root / "companyfacts.zip.part", root / "companyfacts.zip.part.etag"]
    expected = {"files_deleted": 2, "bytes_freed": 1000 + len(b'"c1"'), "errors": 0}

    assert _management.cleanup_storage(days=30, dry_run=True, partial_only=True) == expected
    assert all(path.exists() for path in parts)

    assert _management.cleanup_storage(days=30, dry_run=False, partial_only=True) == expected
    assert [path for path in parts if path.exists()] == [path for path in parts if path not in abandoned]
    assert len(list((root / "filings").rglob("*.nc"))) == 1


def test_cleanup_storage_keeps_a_part_whose_download_is_running(data_directory):
    """A running download can go minutes without a write, so age alone could remove its part."""
    root, parts = data_directory
    with httprequests._bulk_file_lock(root / ".companyfacts.zip.part.lock"):
        result = _management.cleanup_storage(days=30, dry_run=False, partial_only=True)
    assert result == {"files_deleted": 0, "bytes_freed": 0, "errors": 0}
    assert all(path.exists() for path in parts)


def test_cleanup_storage_includes_partial_downloads_with_old_filings(data_directory):
    root, parts = data_directory
    result = _management.cleanup_storage(days=30, dry_run=True)
    assert result["files_deleted"] == 2
