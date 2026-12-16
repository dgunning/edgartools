"""
Company Intelligence Tool

The main "tell me about X" tool that combines profile, financials,
filings, and ownership in one call.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Optional

from edgar.exceptions import ValidationError
from edgar.ai.mcp.tools.base import (
    tool,
    success,
    error,
    resolve_company,
    format_company_profile,
    format_filing_summary,
    get_error_suggestions,
    truncate_text,
    ERROR_SUGGESTIONS,
)

logger = logging.getLogger(__name__)


@tool(
    name="edgar_company",
    read_only=True,
    description="""Use this as the starting point for any company-level question. Returns profile, financials, recent filings, and ownership data in one call. Control what's included with the 'include' parameter.

Examples:
- Company overview: identifier="AAPL"
- Financials only: identifier="MSFT", include=["financials"], periods=8
- Full analysis: identifier="AAPL", include=["profile", "financials", "filings", "ownership"]""",
    params={
        "identifier": {
            "type": "string",
            "description": "Company ticker (AAPL), CIK (320193), or name (Apple Inc)"
        },
        "include": {
            "type": "array",
            "items": {
                "type": "string",
                "enum": ["profile", "financials", "filings", "ownership"]
            },
            "description": "Data to include. Default: profile, financials, filings",
            "default": ["profile", "financials", "filings"]
        },
        "periods": {
            "type": "integer",
            "description": "Number of financial periods (default 4)",
            "default": 4
        },
        "period": {
            "type": "string",
            "description": "Period type: 'annual', 'quarterly', or 'ttm' (trailing twelve months)",
            "enum": ["annual", "quarterly", "ttm"],
            "default": "annual"
        },
        "annual": {
            "type": "boolean",
            "description": "Deprecated. Use 'period' instead. Annual (true) or quarterly (false) financials",
            "default": True
        },
        "as_of": {
            "type": "string",
            "description": "Point-in-time date YYYY-MM-DD for financials. Uses only filings made on or before this date, so a past period shows the value as first reported, not a later restatement. Default: latest data"
        }
    },
    required=["identifier"]
)
async def edgar_company(
    identifier: str,
    include: Optional[list[str]] = None,
    periods: int = 4,
    period: str = "annual",
    annual: bool = True,
    as_of: Optional[str] = None
) -> Any:
    """
    Get comprehensive company intelligence.

    Combines multiple data sources into a single response to minimize
    round trips while allowing control over what's included.
    """
    include = include or ["profile", "financials", "filings"]

    # Legacy support: if 'annual' is explicitly False and period wasn't changed, use quarterly
    if not annual and period == "annual":
        period = "quarterly"

    # Enforce period enum values gracefully
    if period not in ["annual", "quarterly", "ttm"]:
        period = "annual"

    try:
        cutoff = _parse_as_of(as_of) if "financials" in include else None
        company = resolve_company(identifier)

        result = {
            "company": company.name,
            "cik": str(company.cik),
        }

        # Profile - basic company info
        if "profile" in include:
            result["profile"] = _build_profile(company)

        # Financials - income, balance, cash flow
        if "financials" in include:
            result["financials"] = _build_financials(company, periods, period, cutoff)
            if "error_code" in result["financials"]:
                # Same top-level ``errors`` list that edgar_compare uses for a company it could not read
                result["errors"] = [{
                    "section": "financials",
                    "error": result["financials"]["error"],
                    "error_code": result["financials"]["error_code"],
                }]

        # Recent filings
        if "filings" in include:
            result["recent_filings"] = _build_filings(company)

        # Ownership - insiders and institutions
        if "ownership" in include:
            result["ownership"] = _build_ownership(company)

        # Determine next steps based on what was included
        next_steps = []
        if "financials" not in include:
            next_steps.append("Add 'financials' to include for financial statements")
        if "ownership" not in include:
            next_steps.append("Add 'ownership' to include for insider/institutional data")
        if "errors" not in result:
            next_steps.append("Use edgar_compare to compare with peer companies")
        next_steps.append("Use edgar_read to read specific filing sections (risk factors, MD&A, etc.)")

        return success(result, next_steps=next_steps)

    except ValueError as e:
        return error(str(e), suggestions=get_error_suggestions(e))
    except Exception as e:
        logger.exception(f"Error in edgar_company for {identifier}")
        return error(str(e), suggestions=get_error_suggestions(e))


def _build_profile(company) -> dict:
    """Build company profile section."""
    return format_company_profile(company)


def _format_statement(stmt) -> str | dict | list:
    """Format a statement object to its best string/dict representation."""
    if hasattr(stmt, 'to_llm_string'):
        return stmt.to_llm_string()
    elif hasattr(stmt, 'to_dict'):
        return stmt.to_dict()
    else:
        return str(stmt)


def _parse_as_of(as_of: Optional[str]) -> Optional[date]:
    """Parse the ``as_of`` tool argument (YYYY-MM-DD) into a filing-date cutoff."""
    if as_of is None or as_of == "":
        return None
    try:
        return date.fromisoformat(str(as_of).strip())
    except ValueError:
        raise ValidationError(f"Invalid as_of '{as_of}'. Use a date as YYYY-MM-DD, e.g. '2019-05-31'.",
                              parameter='as_of', invalid_value=as_of) from None


def _build_financials(company, periods: int, period: str, as_of: Optional[date] = None) -> dict:
    """Build financials section with all three statements.

    ``as_of`` is a filing-date cutoff: only facts from filings made on or before it are used.
    """
    financials = {
        "periods": periods,
        "period_type": period
    }
    if as_of is not None:
        financials["as_of"] = as_of.isoformat()

    if period == 'ttm' and as_of is None:
        # TTM mode: use Company methods which handle split-adjustment and Q4 derivation
        # Income Statement
        try:
            income = company.income_statement(period='ttm', periods=periods)
            financials["income_statement"] = _format_statement(income)
        except Exception as e:
            logger.debug(f"Could not get TTM income statement: {e}")
            financials["income_statement"] = {"error": str(e)}

        # Balance Sheet - not applicable for TTM (point-in-time data)
        financials["balance_sheet"] = {"note": "TTM not applicable for Balance Sheet (point-in-time data). Use period='annual' or 'quarterly' for balance sheet."}

        # Cash Flow Statement
        try:
            cash_flow = company.cash_flow_statement(period='ttm', periods=periods)
            financials["cash_flow"] = _format_statement(cash_flow)
        except Exception as e:
            logger.debug(f"Could not get TTM cash flow: {e}")
            financials["cash_flow"] = {"error": str(e)}
    else:
        # Annual/Quarterly mode (and any as_of view): use EntityFacts directly
        facts = company.get_facts()
        if facts is None:
            # ``Entity.get_facts()`` returns None when the SEC has no company facts.
            financials["error"] = f"No company facts found for CIK {company.cik}"
            financials["error_code"] = "NO_FACTS_DATA"
            financials["suggestions"] = ERROR_SUGGESTIONS["CompanyFactsNotFoundError"]
            return financials

        kwargs = {"period": period, "filed_by": as_of}

        # Income Statement
        try:
            income = facts.income_statement(periods=periods, **kwargs)
            financials["income_statement"] = _format_statement(income)
        except Exception as e:
            logger.debug(f"Could not get income statement: {e}")
            financials["income_statement"] = {"error": str(e)}

        # Balance Sheet
        if period == 'ttm':
            # Only reachable with as_of: the plain TTM path above handles the rest
            financials["balance_sheet"] = {"note": "TTM not applicable for Balance Sheet (point-in-time data). Use period='annual' or 'quarterly' for balance sheet."}
        else:
            try:
                balance = facts.balance_sheet(periods=periods, period=period, filed_by=as_of)
                financials["balance_sheet"] = _format_statement(balance)
            except Exception as e:
                logger.debug(f"Could not get balance sheet: {e}")
                financials["balance_sheet"] = {"error": str(e)}

        # Cash Flow
        try:
            cash_flow = facts.cash_flow_statement(periods=periods, **kwargs)
            financials["cash_flow"] = _format_statement(cash_flow)
        except Exception as e:
            logger.debug(f"Could not get cash flow: {e}")
            financials["cash_flow"] = {"error": str(e)}

    return financials


def _build_filings(company, limit: int = 10) -> list[dict]:
    """Build recent filings section."""
    try:
        filings = company.get_filings().head(limit)
        return [format_filing_summary(f) for f in filings]
    except Exception as e:
        logger.debug(f"Could not get filings: {e}")
        return [{"error": str(e)}]


def _build_ownership(company) -> dict:
    """Build ownership section with insider and institutional data."""
    ownership = {}

    # Insider transactions (Form 4)
    try:
        all_form4 = company.get_filings(form="4")
        total_form4_count = len(all_form4)
        form4_filings = all_form4.head(10)
        insider_txns = []

        for filing in form4_filings:
            try:
                txn = {
                    "date": str(filing.filing_date),
                    "accession": filing.accession_number,
                }
                # Try to get more details from the filing object
                try:
                    obj = filing.obj()
                    if hasattr(obj, 'reporting_owner'):
                        txn["insider"] = str(obj.reporting_owner)
                    if hasattr(obj, 'transactions'):
                        txn["transaction_count"] = len(obj.transactions)
                except Exception as e:
                    logger.debug(f"Could not parse Form 4 details: {e}")
                insider_txns.append(txn)
            except Exception as e:
                logger.debug(f"Could not parse Form 4: {e}")
                continue

        ownership["insider_transactions"] = insider_txns
        ownership["insider_filing_count"] = total_form4_count

    except Exception as e:
        logger.debug(f"Could not get insider data: {e}")
        ownership["insider_transactions"] = {"error": str(e)}

    # Institutional holders note
    ownership["institutional_note"] = (
        "To see what a specific fund/institution holds, use edgar_ownership with "
        "analysis_type='fund_portfolio' and the fund's CIK"
    )

    return ownership
