"""
Screen Tool

Company discovery by industry (SIC), exchange, and state.
All filtering uses local reference data — zero SEC API calls.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from edgar.ai.mcp.tools.base import (
    tool,
    success,
    error,
    get_error_suggestions,
    _cell_text,
)

logger = logging.getLogger(__name__)


@tool(
    name="edgar_screen",
    read_only=True,
    description="""Use this to discover or screen companies by industry, exchange, or state. Returns matching companies from SEC reference data — instant results, no API calls. Combine filters to narrow results.

Examples:
- By industry: industry="software"
- By SIC code: sic=2834 (pharmaceutical)
- By exchange: exchange="NYSE"
- By state: state="DE" (Delaware)
- Combined: industry="semiconductor", exchange="Nasdaq", limit=20""",
    params={
        "industry": {
            "type": "string",
            "description": "Industry keyword to search SIC descriptions (e.g., 'software', 'pharmaceutical', 'banking')"
        },
        "sic": {
            "type": "integer",
            "description": "Exact SIC code (e.g., 2834 for pharma, 7372 for software)"
        },
        "exchange": {
            "type": "string",
            "enum": ["NYSE", "Nasdaq", "OTC", "CBOE"],
            "description": "Stock exchange filter"
        },
        "state": {
            "type": "string",
            "description": "US state code for state of incorporation (e.g., 'DE', 'CA', 'NY')"
        },
        "limit": {
            "type": "integer",
            "description": "Max companies to return (default 25, max 100)",
            "default": 25
        }
    },
    required=[]
)
async def edgar_screen(
    industry: Optional[str] = None,
    sic: Optional[int] = None,
    exchange: Optional[str] = None,
    state: Optional[str] = None,
    limit: int = 25,
) -> Any:
    """Discover companies by industry, exchange, or state."""
    try:
        if not any([industry, sic, exchange, state]):
            return error(
                "At least one filter required",
                suggestions=[
                    "Use industry='software' to find software companies",
                    "Use exchange='NYSE' to list NYSE-listed companies",
                    "Use state='DE' to find Delaware-incorporated companies",
                    "Use sic=2834 for pharmaceutical companies",
                ]
            )

        limit = min(max(limit, 1), 100)

        from edgar.reference import (
            get_companies_by_industry,
            get_companies_by_exchanges,
            get_companies_by_state,
        )

        df = None

        # Apply industry/SIC filter
        if industry or sic:
            df = get_companies_by_industry(
                sic=sic,
                sic_description_contains=industry,
            )

        # Apply exchange filter
        if exchange:
            if df is not None and 'exchange' in df.columns:
                df = df[df['exchange'] == exchange]
            elif df is not None:
                pass  # DataFrame lacks exchange column; skip filter
            else:
                df = get_companies_by_exchanges(exchange)

        # Apply state filter
        if state:
            if df is not None:
                if 'state_of_incorporation' in df.columns:
                    df = df[df['state_of_incorporation'] == state.upper()]
                else:
                    # df lacks state column (e.g., exchange-only query) — intersect with state data
                    state_df = get_companies_by_state(state.upper())
                    if state_df is not None and not state_df.empty:
                        df = df[df['cik'].isin(state_df['cik'])]
            else:
                df = get_companies_by_state(state.upper())

        if df is None or df.empty:
            return error(
                "No companies match the specified filters",
                suggestions=[
                    "Try a broader industry keyword",
                    "Check state code (use 2-letter abbreviation like 'DE', 'CA')",
                    "Try a different exchange",
                ]
            )

        # Build response
        total = len(df)
        df = df.head(limit)

        companies = []
        for _, row in df.iterrows():
            # `row.get('name') or ...` let a NaN name through, because NaN is
            # truthy, and a bare NaN reaches to_json as the literal `NaN`.
            company = {
                "cik": str(row.get('cik', '')),
                "name": _cell_text(row.get('name')) or _cell_text(row.get('company')) or "",
            }
            ticker = _cell_text(row.get('ticker'))
            if ticker and ticker != 'None':
                company["ticker"] = ticker
            ex = _cell_text(row.get('exchange'))
            if ex and ex != 'None':
                company["exchange"] = ex
            sic_desc = _cell_text(row.get('sic_description'))
            if sic_desc:
                company["industry"] = sic_desc

            companies.append(company)

        result = {
            "companies": companies,
            "count": len(companies),
            "total_matches": total,
        }

        # Describe active filters
        filters = {}
        if industry:
            filters["industry"] = industry
        if sic:
            filters["sic"] = sic
        if exchange:
            filters["exchange"] = exchange
        if state:
            filters["state"] = state
        result["filters"] = filters

        if total > limit:
            result["note"] = f"Showing {limit} of {total} matches. Increase limit for more."

        next_steps = [
            "Use edgar_company with a ticker or CIK for detailed company analysis",
            "Use edgar_compare with multiple tickers to compare companies",
            "Use edgar_trends to analyze financial trends for a company",
        ]

        return success(result, next_steps=next_steps)

    except Exception as e:
        logger.exception("Error in edgar_screen")
        return error(str(e), suggestions=get_error_suggestions(e))
