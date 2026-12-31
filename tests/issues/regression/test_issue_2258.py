"""edgar_compare silently dropped companies after the tenth identifier.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2258

``edgar_compare`` caps named comparisons at ``_MAX_COMPANIES`` (10) via
``identifiers[:_MAX_COMPANIES]``. When more than 10 identifiers were passed,
the remaining tickers were omitted without appearing in the response data or
``next_steps``. They are now listed in ``data["not_compared"]`` with a
``next_steps`` entry explaining how to fetch the remaining companies.

All tests are offline.
"""

from unittest.mock import AsyncMock, patch

import pytest

from edgar.ai.mcp.tools import compare

pytestmark = [pytest.mark.fast, pytest.mark.regression]

TWELVE_TICKERS = [
    "AAPL", "MSFT", "GOOGL", "AMZN", "META",
    "NVDA", "JPM", "BAC", "WFC", "XOM",
    "CVX", "KO",
]


async def _fake_compare_company(identifier: str, metrics: list[str], periods: int, annual: bool) -> dict:
    return {
        "identifier": identifier,
        "name": f"{identifier} Corp.",
        "cik": "0000000000",
        "metrics": {"revenue": 1_000_000},
    }


@pytest.mark.asyncio
async def test_issue_2258_more_than_ten_identifiers_reports_not_compared():
    mock_compare = AsyncMock(side_effect=_fake_compare_company)
    with patch.object(compare, "_compare_company", mock_compare):
        response = await compare.edgar_compare(identifiers=TWELVE_TICKERS)

    assert response.success is True
    assert response.data["comparison"]["companies_count"] == 10
    assert [c["identifier"] for c in response.data["companies"]] == TWELVE_TICKERS[:10]
    assert response.data["not_compared"] == ["CVX", "KO"]
    assert mock_compare.call_count == 10
    assert any("CVX" in step and "KO" in step for step in response.next_steps)


@pytest.mark.asyncio
async def test_issue_2258_eleven_identifiers_suggests_edgar_company_for_single_leftover():
    mock_compare = AsyncMock(side_effect=_fake_compare_company)
    with patch.object(compare, "_compare_company", mock_compare):
        response = await compare.edgar_compare(identifiers=TWELVE_TICKERS[:11])

    assert response.success is True
    assert response.data["comparison"]["companies_count"] == 10
    assert response.data["not_compared"] == ["CVX"]
    assert any("CVX" in step and "edgar_company" in step for step in response.next_steps)


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [2, 10])
async def test_issue_2258_ten_or_fewer_identifiers_omits_not_compared(count):
    mock_compare = AsyncMock(side_effect=_fake_compare_company)
    with patch.object(compare, "_compare_company", mock_compare):
        response = await compare.edgar_compare(identifiers=TWELVE_TICKERS[:count])

    assert response.success is True
    assert response.data["comparison"]["companies_count"] == count
    assert "not_compared" not in response.data
    assert not any("not compared" in step.lower() for step in response.next_steps)


@pytest.mark.asyncio
async def test_issue_2258_industry_comparison_omits_not_compared():
    mock_industry = AsyncMock(return_value=TWELVE_TICKERS[:10])
    mock_compare = AsyncMock(side_effect=_fake_compare_company)
    with (
        patch.object(compare, "_get_industry_companies", mock_industry),
        patch.object(compare, "_compare_company", mock_compare),
    ):
        response = await compare.edgar_compare(industry="software", limit=15)

    assert response.success is True
    assert response.data["comparison"]["companies_count"] == 10
    assert "not_compared" not in response.data
