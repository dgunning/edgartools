"""
search_filings(items=...) must not return filings for other 8-K items (GH #2207).

EFTS sometimes ignores the ``items`` parameter of a full-text search and returns
filings whose item lists do not contain the requested item. Those hits are not
dropped silently, because that would make the total wrong. The search raises.

The responses below are saved shapes of EFTS hits, so the test does not depend
on SEC being reachable.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2207
"""
import json
from types import SimpleNamespace

import pytest

from edgar.exceptions import TransportError
from edgar.search import efts


def _hit(adsh, items):
    return {
        "_id": f"{adsh}:doc.htm",
        "_score": 1.0,
        "_source": {
            "adsh": adsh,
            "form": "8-K",
            "file_date": "2026-12-01",
            "display_names": ["ACME CORP  (ACME)  (CIK 0000123456)"],
            "ciks": ["0000123456"],
            "items": items,
            "file_type": "8-K",
        },
    }


def _body(hits):
    return json.dumps({
        "took": 5,
        "timed_out": False,
        "hits": {"total": {"value": len(hits), "relation": "eq"}, "max_score": 1.0, "hits": hits},
        "aggregations": {},
    }).encode()


def _serve(monkeypatch, bodies):
    """Serve the saved bodies in order, one per EFTS request."""
    calls = []
    remaining = list(bodies)

    def fake_get(url, params=None, **kwargs):
        calls.append(dict(params or {}))
        return SimpleNamespace(content=remaining.pop(0))

    monkeypatch.setattr("edgar.httprequests.get_with_retry", fake_get)
    return calls


# Requested item 1.05; SEC returned one filing for 2.02 among the matches.
WRONG_ITEM_BODY = _body([
    _hit("0000123456-26-000001", ["1.05", "9.01"]),
    _hit("0000123456-26-000002", ["2.02", "9.01"]),
])

RIGHT_ITEM_BODY = _body([
    _hit("0000123456-26-000001", ["1.05", "9.01"]),
    _hit("0000123456-26-000003", ["1.05"]),
])


def test_wrong_item_in_response_raises(monkeypatch):
    _serve(monkeypatch, [WRONG_ITEM_BODY])

    with pytest.raises(TransportError, match="2.02"):
        efts.search_filings(items="1.05")


def test_matching_items_are_returned(monkeypatch):
    calls = _serve(monkeypatch, [RIGHT_ITEM_BODY])

    result = efts.search_filings(items="1.05")

    assert [r.accession_number for r in result.results] == ["0000123456-26-000001", "0000123456-26-000003"]
    assert calls[0]["items"] == "1.05"


def test_wrong_item_beyond_the_limit_raises(monkeypatch):
    # EFTS's answer to items=5.02 for 2025 was the 19 filings for item 1.05 (seen
    # 2026-12-28). Its first hit also lists 7.01, so items=7.01 with limit=1 kept only
    # that hit, and the wrong total of 19 went unnoticed.
    _serve(monkeypatch, [_body([
        _hit("0001834584-25-000202", ["1.05", "7.01", "9.01"]),
        _hit("0001834584-25-000196", ["1.05"]),
    ])])

    with pytest.raises(TransportError, match="1.05"):
        efts.search_filings(items="7.01", limit=1)


def test_limit_still_caps_the_results(monkeypatch):
    _serve(monkeypatch, [RIGHT_ITEM_BODY])

    result = efts.search_filings(items="1.05", limit=1)

    assert [r.accession_number for r in result.results] == ["0000123456-26-000001"]
    assert result.total == 2


def test_wrong_item_on_later_page_raises(monkeypatch):
    # First page is correct, the second page (fetched by next()) has the wrong item.
    first_page = _body([_hit(f"0000123456-26-{i:06d}", ["1.05"]) for i in range(1, 3)])
    second_page = _body([_hit("0000123456-26-000009", ["7.01"])])
    first_page = json.loads(first_page)
    first_page["hits"]["total"]["value"] = 4
    first_page = json.dumps(first_page).encode()
    _serve(monkeypatch, [first_page, second_page])

    search = efts.search_filings(items="1.05")
    with pytest.raises(TransportError, match="7.01"):
        search.next()
