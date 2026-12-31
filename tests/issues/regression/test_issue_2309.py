"""A sliced search must resume after its last document, even within one filing.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2309
"""
import json
from types import SimpleNamespace

import pytest

from edgar import search_filings


@pytest.fixture
def results(monkeypatch):
    # Four exhibits of the same 10-K. Comparing only accession numbers hides duplicates.
    accession = "0000072741-02-000051"
    hits = [
        {"_id": f"{accession}:{name}", "_source": {"adsh": accession, "form": "10-K"}}
        for name in ("y58564f.txt", "y58564k.txt", "y58564g.txt", "y58564n.txt")
    ]

    def get(url, params):
        page = hits[params.get("from", 0):]
        body = {"hits": {"total": {"value": len(hits)}, "hits": page}}
        return SimpleNamespace(content=json.dumps(body).encode())

    monkeypatch.setattr("edgar.httprequests.get_with_retry", get)
    return search_filings("tariff", forms="10-K", limit=2)


def test_fetch_more_after_slice(results):
    page = results[1:2].fetch_more(1)
    assert [hit.document_id for hit in page] == ["y58564k.txt", "y58564g.txt"]
    assert page.fetch_more(1)[-1].document_id == "y58564n.txt"
    assert results.next()[0].document_id == "y58564g.txt"


def test_tail_of_later_page_reaches_end(results):
    last = results.next().tail(1)
    assert last[0].document_id == "y58564n.txt"
    assert last.next() is None


def test_nested_slice_stops_before_end_of_page(results):
    page = results.fetch_more(2)[1:][-2:-1]
    assert page.next()[0].document_id == "y58564n.txt"
