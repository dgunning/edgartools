"""MCP revenue breakdowns (GH #2169) from the filings' original XBRL.

Microsoft FY2026 10-K, 0001193125-26-323660, segment and geographic revenue.
UnitedHealth FY2025 10-K, 0000731766-26-000062, Optum subtotal and eliminations.
"""

import gzip
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from edgar import Filing
from edgar.xbrl import XBRL

pytest.importorskip("mcp")

from edgar.ai.mcp.server import call_tool, list_tools

pytestmark = [pytest.mark.fast, pytest.mark.asyncio]


@pytest.fixture(scope="module")
def reports(tmp_path_factory):
    """Parse the same offline 10-K instances used by the breakdown engine tests."""
    result = {}
    for directory in ("msft/10k_2026", "unh/10k_2025"):
        source = Path(__file__).parents[1] / "fixtures" / "xbrl_gz" / directory
        meta = dict(line.split("=", 1) for line in (source / "filing_metadata.txt").read_text().splitlines())
        filing = Filing(int(meta["cik"]), meta["company"], meta["form"], meta["filing_date"], meta["accession"])
        dest = tmp_path_factory.mktemp(meta["ticker"])
        for gz in source.glob("*.gz"):
            (dest / gz.stem).write_bytes(gzip.decompress(gz.read_bytes()))
        result[meta["ticker"]] = filing, XBRL.from_directory(dest)
    return result


@pytest.fixture
def company(monkeypatch, reports):
    # Only replace the two network boundaries. Call the registered MCP handler
    # through the server so response serialization is part of every assertion.
    from edgar.ai.mcp.tools import breakdown

    company = Mock()
    company.get_filings.return_value.latest.return_value = reports["MSFT"][0]
    monkeypatch.setattr(breakdown, "resolve_company", Mock(return_value=company))
    by_accession = {filing.accession_no: xb for filing, xb in reports.values()}
    monkeypatch.setattr(XBRL, "from_filing", lambda filing: by_accession[filing.accession_no])
    return company


async def call(**arguments):
    content, = await call_tool("edgar_breakdown", arguments)
    return json.loads(content.text, parse_constant=pytest.fail)


async def test_discovery_and_three_years_from_one_filing(company):
    tool, = [t for t in await list_tools() if t.name == "edgar_breakdown"]
    assert tool.annotations.readOnlyHint
    assert tool.inputSchema["required"] == ["identifier"]
    assert tool.inputSchema["properties"]["by"]["default"] == "segment"

    result = await call(identifier="MSFT")
    company.get_filings.assert_called_once_with(form="10-K", amendments=False, trigger_full_load=False)
    assert result["success"], result
    data = result["data"]
    assert data["filing"]["accession_number"] == "0001193125-26-323660"
    assert data["periods"] == ["2026-06-30", "2025-06-30", "2024-06-30"]
    cloud, = [r for r in data["rows"] if r["member"] == "msft:IntelligentCloudMember"]
    assert cloud["role"] == "segment"
    assert cloud["amounts"] == {
        "2026-06-30": 137_791_000_000, "2025-06-30": 106_265_000_000, "2024-06-30": 87_464_000_000,
    }
    assert data["reconciliation"]["2026-06-30"]["consolidated"] == 331_839_000_000
    assert [data["reconciliation"][p]["status"] for p in data["periods"]] == ["tie"] * 3


async def test_geography_and_period(company):
    data = (await call(identifier="MSFT", by="geography", period="FY2025"))["data"]
    assert data["by"] == "geography"
    assert data["periods"] == ["2025-06-30"]
    assert data["period_labels"] == {"2025-06-30": "FY2025"}
    us, = [r for r in data["rows"] if r["label"] == "United States"]
    assert us["amounts"] == {"2025-06-30": 144_546_000_000}


async def test_subtotals_and_eliminations_keep_their_roles(company, reports):
    company.get_filings.return_value.latest.return_value = reports["UNH"][0]
    data = (await call(identifier="UNH"))["data"]
    rows = data["rows"]
    optum, = [r for r in rows if r["member"] == "unh:TotalOptumMember"]
    assert optum["role"] == "subtotal"
    assert optum["amounts"]["2025-12-31"] == 270_620_000_000
    elim, = [r for r in rows if r["parent"] == optum["member"] and r["role"] == "reconciling"]
    assert elim["amounts"]["2025-12-31"] == -5_480_000_000
    rec = data["reconciliation"]["2025-12-31"]
    assert rec["status"] == "tie_with_reconciling"
    assert rec["consolidated"] == 447_567_000_000


@pytest.mark.parametrize("params", [{"by": "segmnt"}, {"period": ""}, {"period": "FY1999"}])
async def test_invalid_input(company, params):
    result = await call(identifier="MSFT", **params)
    assert not result["success"]
    assert result["error_code"] == "INVALID_ARGUMENTS"
    assert result["error"]


async def test_missing_annual_filing_and_missing_xbrl(company, monkeypatch):
    monkeypatch.setattr(XBRL, "from_filing", lambda filing: None)
    result = await call(identifier="MSFT")
    assert result["error_code"] == "NO_XBRL_DATA"
    company.get_filings.return_value.latest.return_value = None
    result = await call(identifier="MSFT")
    assert result["error_code"] == "FILING_NOT_FOUND"


async def test_searches_older_pages_only_if_necessary(company, reports):
    company.get_filings.return_value.latest.side_effect = [None, reports["MSFT"][0]]
    result = await call(identifier="MSFT")
    assert result["data"]["filing"]["accession_number"] == "0001193125-26-323660"
    assert company.get_filings.call_count == 2
    company.get_filings.assert_called_with(form="10-K", amendments=False)


async def test_empty_identifier_does_not_query_sec(company):
    assert (await call(identifier="  "))["error_code"] == "INVALID_ARGUMENTS"
    company.get_filings.assert_not_called()


async def test_unavailable_axis(company):
    result = await call(identifier="MSFT", by="industry")
    assert result["error_code"] == "NO_BREAKDOWN_DATA"
    assert "industry" in result["error"].lower()
