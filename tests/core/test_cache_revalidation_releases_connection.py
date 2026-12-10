"""A cache revalidation answered 304 must give its connection back to the pool.

httpxthrottlecache before 0.7.0 served a 304 Not Modified from the cache without
closing the network response (paultiq/httpxthrottlecache#60), so each revalidation
of a stale entry kept one pooled connection checked out. SEC index files go stale
after 30 minutes and submissions after 30 seconds, so a long session revalidated
often; after 100 leaks every request blocked in httpcore's wait_for_connection and
the process hung. Measured on 0.6.1 against SEC: the pool showed one more ACTIVE
connection after each stale refetch of a daily index. pyproject.toml now requires
0.7.0, and this test fails on 0.6.1.
"""
import httpx2
import pytest
from httpxthrottlecache.filecache.transport import CachingTransport

pytestmark = pytest.mark.fast

HOST = "www.sec.gov"
URL = f"https://{HOST}/Archives/edgar/daily-index/2012/QTR3/form.20120926.idx"


class TrackedStream(httpx2.SyncByteStream):
    def __init__(self, body: bytes):
        self.body = body
        self.closed = False

    def __iter__(self):
        yield self.body

    def close(self):
        self.closed = True


class Origin(httpx2.BaseTransport):
    """200 with Last-Modified on the first request, 304 on every revalidation."""

    def __init__(self):
        self.streams = []

    def handle_request(self, request):
        revalidating = "If-Modified-Since" in request.headers
        stream = TrackedStream(b"" if revalidating else b"form index")
        self.streams.append(stream)
        return httpx2.Response(
            304 if revalidating else 200,
            headers={"Last-Modified": "Wed, 26 Sep 2012 22:00:00 GMT",
                     "Date": "Wed, 26 Sep 2012 22:00:00 GMT"},
            stream=stream,
            request=request,
        )


def test_304_revalidation_closes_the_network_response(tmp_path):
    origin = Origin()
    # The cache dates an entry by the origin's Date header, which here is years old,
    # so against a 1-second budget the second request revalidates with If-Modified-Since
    transport = CachingTransport(cache_dir=tmp_path, cache_rules={HOST: {".*": 1}}, transport=origin)

    with httpx2.Client(transport=transport) as client:
        first = client.get(URL)
        second = client.get(URL)

    assert (first.status_code, first.content) == (200, b"form index")
    # The 304 is answered from the cache with the stored body
    assert (second.status_code, second.content) == (304, b"form index")
    assert len(origin.streams) == 2
    assert origin.streams[1].closed, "the 304 network response was never closed, so its connection leaks"
