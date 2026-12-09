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
import io
import threading
import zipfile

import httpx2
import pytest

from edgar import httprequests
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
    """A file server that honours Range and If-Range, with scripted failures."""

    def __init__(self, body=BODY, etag=ETAG, cuts=(), shift=0, status=None):
        self.body, self.etag, self.cuts, self.shift, self.status = body, etag, list(cuts), shift, status
        self.requests, self.sent = [], 0

    def handler(self, request):
        self.requests.append(request)
        if self.status:
            return httpx2.Response(self.status)
        start, status = 0, 200
        wanted, validator = request.headers.get("Range"), request.headers.get("If-Range")
        if wanted and self.etag and validator == self.etag:
            start, status = int(wanted.removeprefix("bytes=").removesuffix("-")), 206
        body = self.body[start:]
        headers = {"Content-Length": str(len(body))}
        if self.etag:
            headers["ETag"] = self.etag
        if status == 206:
            headers["Content-Range"] = f"bytes {start + self.shift}-{len(self.body) - 1}/{len(self.body)}"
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
