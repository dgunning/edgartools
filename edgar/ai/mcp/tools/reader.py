"""
Section Reader Tool (edgar_read)

Read text content from specific sections of SEC filings. Extracts narrative
content like risk factors, MD&A, business descriptions, items, and financial
tables from 10-K, 10-Q, 8-K, proxy statements, 13D/G, 13F, and other forms.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional
import pandas as pd

from edgar import find
from edgar.ai.mcp.tools.base import (
    tool,
    success,
    error,
    resolve_company,
    format_filing_summary,
    classify_error,
    truncate_text,
    _holding_rows,
)

logger = logging.getLogger(__name__)

NO_XBRL_NOTE = ("This filing has no XBRL, so there are no structured financial statements. "
                "Filings from before SEC's 2009-2011 XBRL phase-in have none; the statements are in the text.")
NO_XBRL_NEXT_STEP = {
    "10-K": "Read the statements as text with sections=['Item 8']",
    "10-Q": "Read the statements as text with sections=['Part I, Item 1']",
    "*": "Read the filing's text with sections=['full_text']",
}

# Section mapping for different form types.
# For 10-K: maps MCP section names to the friendly-name keys accepted by TenK.__getitem__
SECTION_MAP_10K = {
    "business": "business",
    "risk_factors": "risk_factors",
    "mda": "mda",
    "financials": "financials",
    "controls": "controls_procedures_9a",
    "legal": "legal_proceedings",
}

# For 10-Q: maps MCP section names to the Part/Item keys accepted by TenQ.__getitem__
SECTION_MAP_10Q = {
    "financials": "Part I, Item 1",
    "mda": "Part I, Item 2",
    "risk_factors": "Part II, Item 1A",
    "legal": "Part II, Item 1",
    "controls": "Part I, Item 4",
    "market_risk": "Part I, Item 3",
}

# For 20-F: maps MCP section names to keys accepted by TwentyF.__getitem__
SECTION_MAP_20F = {
    "business": "Item 4",           # Information on the Company
    "risk_factors": "Item 3",       # Key Information (includes risk factors)
    "mda": "Item 5",                # Operating and Financial Review (MD&A equivalent)
    "financials": "financials",     # XBRL data via CompanyReport.financials
    "directors": "Item 6",          # Directors, Senior Management and Employees
    "shareholders": "Item 7",       # Major Shareholders and Related Party Transactions
    "financial_info": "Item 8",     # Financial Information section
    "controls": "Item 15",          # Controls and Procedures
}

# For 6-K: Current reports for foreign private issuers (unstructured)
SECTION_MAP_6K = {
    "financials": "financials",     # Financial statements via XBRL if available
    "full_text": "full_text",       # Full document text
}

# Form types that have dedicated extractors (keyed by base form, without /A suffix)
FORM_EXTRACTORS = {"10-K", "10-Q", "8-K", "DEF 14A", "SC 13D", "SC 13G", "SC 13D/A", "SC 13G/A", "13F-HR"}

# Schedule 13D/G form names: "SC 13D" until December 2024, "SCHEDULE 13D" since
SCHEDULE_13D_FORMS = ("SC 13D", "SCHEDULE 13D")
SCHEDULE_13G_FORMS = ("SC 13G", "SCHEDULE 13G")

# Rows of a 13F-HR ``holdings`` section returned when the caller sets no ``limit``.
DEFAULT_HOLDINGS_LIMIT = 30

# Characters returned per text section when the caller sets no ``max_chars``.
DEFAULT_MAX_CHARS = 6000

# Share of the 6,000-character section cap given to each 8-K earnings statement.
EARNINGS_STATEMENT_CHARS = 1800


@tool(
    name="edgar_read",
    read_only=True,
    description="""Use this to read the text content of specific sections from a filing. Extracts narrative content like risk factors, MD&A, business descriptions, financial tables, and event items.

Use edgar_filing first to identify a filing, then edgar_read to extract its content.

Available sections by form type:
- 10-K/10-Q: business, risk_factors, mda, financials, controls, legal
- 20-F: business, risk_factors, mda, financials, directors, shareholders, controls
- 8-K: items, press_release, earnings
- DEF 14A: compensation, pay_performance, governance
- SC 13D / SCHEDULE 13D: ownership, purpose
- SC 13G / SCHEDULE 13G: ownership
- 13F-HR: holdings, summary

Examples:
- Read risk factors: identifier="AAPL", form="10-K", sections=["risk_factors"]
- Read 8-K event: identifier="AAPL", form="8-K", sections=["items"]
- Read CEO pay: identifier="AAPL", form="DEF 14A", sections=["compensation"]
- Read every 13F holding: identifier="1067983", form="13F-HR", sections=["holdings"], limit=0""",
    params={
        "accession_number": {
            "type": "string",
            "description": "Filing accession number (e.g., 0000320193-23-000077)"
        },
        "identifier": {
            "type": "string",
            "description": "Company identifier (alternative - gets most recent filing of form type)"
        },
        "form": {
            "type": "string",
            "description": "Form type (used with identifier to get most recent)"
        },
        "sections": {
            "type": "array",
            "items": {
                "type": "string",
            },
            "description": "Sections to extract. Use 'summary' for metadata only, 'all' for everything. "
                           "Available sections depend on form type.",
            "default": ["summary"]
        },
        "limit": {
            "type": "integer",
            "description": "Max rows in the 13F-HR 'holdings' section (default 30). 0 returns every row, "
                           "which for large managers can be thousands of rows and a large payload. "
                           "Validated for all forms, applied only to 13F holdings.",
            "default": DEFAULT_HOLDINGS_LIMIT,
            "minimum": 0
        },
        "max_chars": {
            "type": "integer",
            "description": "Maximum characters per text section (default 6000). Large values can return "
                           "very large results, up to a whole filing in one response. "
                           "Does not apply to 13F-HR holdings, which are bounded by the 'limit' parameter.",
            "default": DEFAULT_MAX_CHARS,
            "minimum": 1
        }
    },
    required=[]
)
async def edgar_read(
    accession_number: Optional[str] = None,
    identifier: Optional[str] = None,
    form: Optional[str] = None,
    sections: Optional[list[str]] = None,
    limit: Optional[int] = DEFAULT_HOLDINGS_LIMIT,
    max_chars: Optional[int] = DEFAULT_MAX_CHARS,
) -> Any:
    """
    Read SEC filing content.

    Can retrieve by accession number or find the most recent filing
    of a given type for a company.

    ``limit`` caps the rows of a 13F-HR ``holdings`` section; ``0`` returns all
    of them. It is validated for every form but applied only to 13F holdings,
    which are also exempt from the character cap that every other section gets,
    so the rows ``limit`` asks for are all returned.

    ``max_chars`` controls the maximum characters per text section (default 6000).
    Does not apply to 13F-HR holdings.
    """
    sections = sections or ["summary"]
    original_limit, original_max_chars = limit, max_chars

    limit = _coerce_int(limit, default=DEFAULT_HOLDINGS_LIMIT, minimum=0)
    if limit is None:
        return error(
            f"Invalid limit: {original_limit!r}",
            suggestions=[
                "Use a non-negative integer: 30 (the default), a larger number, or 0 for every row",
            ],
            error_code="INVALID_ARGUMENTS"
        )

    max_chars = _coerce_int(max_chars, default=DEFAULT_MAX_CHARS, minimum=1)
    if max_chars is None:
        return error(
            f"Invalid max_chars: {original_max_chars!r}",
            suggestions=[
                f"Use a positive integer: {DEFAULT_MAX_CHARS} (the default) or a different limit",
            ],
            error_code="INVALID_ARGUMENTS"
        )

    try:
        # Get the filing
        filing = await _get_filing(accession_number, identifier, form)
        if filing is None:
            return error(
                "Could not find filing",
                suggestions=[
                    "Provide accession_number for a specific filing",
                    "Or provide identifier + form for most recent"
                ],
                error_code="FILING_NOT_FOUND"
            )

        # Build response with metadata
        result = {
            "filing": format_filing_summary(filing),
            "form_type": filing.form,
        }

        # Determine available sections based on form type
        available = _get_section_list(filing.form)
        result["available_sections"] = available

        # "summary" alone means metadata only, unless the form has a summary section
        metadata_only = sections == ["summary"] and "summary" not in available

        # Extract requested sections
        if not metadata_only:
            extracted = await _extract_sections(filing, sections, limit=limit, max_chars=max_chars)
            result["sections"] = extracted

        # Next steps
        next_steps = []
        if metadata_only:
            next_steps.append("Add sections like 'business', 'risk_factors', 'mda' to read content")
        # A filing with no XBRL has no structured statements. That is an answer,
        # not a failure, but a bare None does not say so (GH #1582).
        if "financials" in result.get("sections", {}) and result["sections"]["financials"] is None \
                and filing.xbrl() is None:
            result["notes"] = {"financials": NO_XBRL_NOTE}
            next_steps.append(NO_XBRL_NEXT_STEP.get(filing.form.replace("/A", "").strip(), NO_XBRL_NEXT_STEP["*"]))
        next_steps.append("Use edgar_company for full company analysis")

        return success(result, next_steps=next_steps)

    except Exception as e:
        logger.exception("Error in edgar_read")
        classified = classify_error(e)
        return error(
            classified["message"],
            suggestions=classified["suggestions"],
            error_code=classified["error_code"]
        )


def _coerce_int(value: Any, default: int, minimum: int) -> Optional[int]:
    """Return ``value`` as an int of at least ``minimum``, or None if it is invalid.

    ``None`` means "not set" and gives ``default``. JSON Schema counts 30.0 as an
    integer, so integral floats are accepted. ``bool`` is an int subclass, so
    ``True`` is rejected rather than silently meaning 1.
    """
    if value is None:
        return default
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        return None
    return value


async def _get_filing(
    accession_number: Optional[str],
    identifier: Optional[str],
    form: Optional[str]
):
    """Get filing by accession number or company+form."""
    from edgar import Filing

    if accession_number:
        # Direct lookup by accession number. Without identifier + form to fall
        # back on, let the failure reach the caller: a malformed accession raises
        # ValidationError, and its message says what the format is (GH #1582).
        try:
            return find(search_id=accession_number)
        except Exception as e:
            if not (identifier and form):
                raise
            logger.debug(f"Direct accession lookup failed for '{accession_number}': {e}")

    if identifier and form:
        # Get most recent filing of this type for company
        company = resolve_company(identifier)
        filings = company.get_filings(form=form)
        if filings and len(filings) > 0:
            return filings[0]

    return None


async def _extract_sections(filing, sections: list[str], limit: int = DEFAULT_HOLDINGS_LIMIT,
                           max_chars: int = DEFAULT_MAX_CHARS) -> dict[str, Any]:
    """Extract requested sections from filing."""
    extracted = {}

    try:
        if "all" in sections:
            # Extract all available sections
            sections_to_extract = _get_section_list(filing.form)
        else:
            available = _get_section_list(filing.form)
            sections_to_extract = [s for s in sections if s != "summary" or "summary" in available]

        # Get the typed object (TenK, TenQ, EightK, etc.). ``full_text`` reads the
        # filing's own text and needs none, so a form with no typed object still
        # serves it.
        obj = None
        if any(s != "full_text" for s in sections_to_extract):
            obj = filing.obj()
            if obj is None:
                extracted["error"] = f"Could not parse {filing.form} filing into a structured object"
                sections_to_extract = [s for s in sections_to_extract if s == "full_text"]

        for section in sections_to_extract:
            if section == "full_text":
                # Typed filing objects do not all support ``obj['full_text']``
                # (40-F returns None, 6-K and registration statements raise), so
                # read the filing's own text, and say so when there is none.
                # A failure here is reported for this section only.
                try:
                    content = filing.text() or "Full text is not available for this filing."
                except Exception as e:
                    logger.warning(f"Could not read full text: {e}")
                    content = f"Could not read the filing's full text: {e}"
            else:
                content = _extract_section(obj, filing.form, section, limit=limit)
            if content:
                text = str(content)
                if _is_13f_holdings(filing.form, section):
                    # Bounded by ``limit``, so the character cap would only cut
                    # off rows the caller asked for.
                    extracted[section] = text
                else:
                    extracted[section] = truncate_text(text, max_chars=max_chars)
            else:
                extracted[section] = None

    except Exception as e:
        logger.warning(f"Could not extract sections: {e}")
        extracted["error"] = str(e)

        # Try to get raw text as fallback
        try:
            if hasattr(filing, 'text'):
                extracted["raw_text_preview"] = truncate_text(filing.text(), max_chars=min(4000, max_chars))
        except Exception as e:
            logger.debug(f"Could not get raw text fallback: {e}")

    return extracted


def _is_13f_holdings(form_type: str, section: str) -> bool:
    """True for the ``holdings`` section of a 13F-HR (or 13F-HR/A) filing."""
    return form_type.replace("/A", "").strip() == "13F-HR" and section == "holdings"


def _get_section_list(form_type: str) -> list[str]:
    """Get list of extractable sections for a form type."""
    base = form_type.replace("/A", "").strip()
    if base == "10-K":
        return list(SECTION_MAP_10K.keys())
    elif base == "10-Q":
        return list(SECTION_MAP_10Q.keys())
    elif base == "20-F":
        return list(SECTION_MAP_20F.keys())
    elif base == "6-K":
        return list(SECTION_MAP_6K.keys())
    elif base == "8-K":
        return ["items", "press_release", "earnings"]
    elif base == "DEF 14A":
        return ["compensation", "pay_performance", "governance"]
    elif base in SCHEDULE_13D_FORMS:
        return ["ownership", "purpose"]
    elif base in SCHEDULE_13G_FORMS:
        return ["ownership"]
    elif base == "13F-HR":
        return ["holdings", "summary"]
    else:
        return ["full_text"]


def _extract_section(obj, form_type: str, section: str, limit: int = DEFAULT_HOLDINGS_LIMIT) -> Optional[str]:
    """Extract a specific section from a filing object.

    Routes to form-specific extractors for structured forms, with
    fallback to __getitem__ for 10-K/10-Q narrative sections. ``limit`` only
    affects the 13F-HR ``holdings`` section.
    """
    base = form_type.replace("/A", "").strip()

    # Special handling for financials (10-K/10-Q)
    if section == "financials":
        return _extract_financials(obj)

    # Route to form-specific extractors
    if base == "8-K":
        return _extract_8k_section(obj, section)
    elif base == "DEF 14A":
        return _extract_proxy_section(obj, section)
    elif base in SCHEDULE_13D_FORMS or base in SCHEDULE_13G_FORMS:
        return _extract_schedule13_section(obj, section)
    elif base == "13F-HR":
        return _extract_13f_section(obj, section, limit=limit)

    # For 10-K/10-Q narrative sections, look up the canonical key
    if base == "10-K":
        section_key = SECTION_MAP_10K.get(section)
    elif base == "10-Q":
        section_key = SECTION_MAP_10Q.get(section)
    elif base == "20-F":
        section_key = SECTION_MAP_20F.get(section)
    elif base == "6-K":
        section_key = SECTION_MAP_6K.get(section)
    else:
        section_key = None

    if section_key:
        try:
            content = obj[section_key]
            if content:
                return str(content)
        except (KeyError, TypeError, AttributeError):
            pass

    # Last-resort fallback: try the section name directly as a __getitem__ key
    try:
        content = obj[section]
        if content:
            return str(content)
    except (KeyError, TypeError, AttributeError):
        pass

    return None


def _extract_financials(obj) -> Optional[str]:
    """Extract XBRL financial statements from a filing object."""
    try:
        fin = obj.financials
        if fin is not None:
            parts = []
            for name, method in [("Income Statement", "income_statement"),
                                 ("Balance Sheet", "balance_sheet"),
                                 ("Cash Flow Statement", "cash_flow_statement")]:
                try:
                    stmt = getattr(fin, method)()
                    if stmt is not None:
                        parts.append(f"=== {name} ===\n{stmt}")
                except Exception:
                    pass
            if parts:
                return "\n\n".join(parts)
            return str(fin)
    except Exception:
        pass
    return None


def _extract_8k_section(obj, section: str) -> Optional[str]:
    """Extract sections from an 8-K (CurrentReport) object."""
    if section == "items":
        try:
            items = obj.items
            if not items:
                return "No items detected in this 8-K."
            parts = [f"Items: {', '.join(items)}"]
            for item_name in items:
                try:
                    content = obj[item_name]
                    if content:
                        parts.append(f"\n--- {item_name} ---\n{content}")
                except (KeyError, TypeError):
                    pass
            return "\n".join(parts)
        except Exception as e:
            logger.debug(f"Could not extract 8-K items: {e}")
            return None

    elif section == "press_release":
        try:
            press_releases = getattr(obj, 'press_releases', None)
            if press_releases:
                # ``str(press_releases)`` renders the attachments table, not the release.
                text = press_releases[0].text()
                if text:
                    # The converted text pads tables with runs of blanks that
                    # would spend the section cap on layout.
                    return re.sub(r"[ \t]{2,}", " ", text)
            if hasattr(obj, 'has_press_release') and not obj.has_press_release:
                return "No press release attached to this 8-K."
        except Exception as e:
            logger.debug(f"Could not extract press release: {e}")
        return None

    elif section == "earnings":
        try:
            if hasattr(obj, 'has_earnings') and not obj.has_earnings:
                return "This 8-K does not contain earnings data."
            # ``CurrentReport.income_statement`` and friends are properties that
            # return a FinancialTable, or None when the release has no such table.
            parts = []
            for name, attr in [("Income Statement", "income_statement"),
                               ("Balance Sheet", "balance_sheet"),
                               ("Cash Flow", "cash_flow_statement")]:
                table = getattr(obj, attr, None)
                if table:
                    # Each statement gets its own share of the 6,000-character
                    # section cap, so a long income statement cannot push the
                    # balance sheet and cash flow out of the response.
                    body = truncate_text(_format_earnings_table(table), max_chars=EARNINGS_STATEMENT_CHARS)
                    parts.append(f"=== {name} ===\n{body}")
                else:
                    parts.append(f"=== {name} ===\nNot found in this earnings release.")
            return "\n\n".join(parts)
        except Exception as e:
            logger.debug(f"Could not extract earnings: {e}")
        return None

    return None


def _format_earnings_table(table) -> str:
    """Render a ``FinancialTable`` as one compact line per row.

    The markdown export pads every cell to the widest label, which would spend
    most of the section cap on blanks.
    """
    df = table.dataframe
    lines = []
    if table.scale.name != "UNITS":
        lines.append(f"(amounts in {table.scale.name.lower()}; per-share and share counts as filed)")
    lines.append("Item | " + " | ".join(" ".join(str(c).split()) for c in df.columns))
    for label, row in df.iterrows():
        cells = ["" if pd.isna(v) else (format(v, ",.10g") if isinstance(v, (int, float)) else str(v))
                 for v in row]
        lines.append(f"{label} | " + " | ".join(cells))
    return "\n".join(lines)


def _extract_proxy_section(obj, section: str) -> Optional[str]:
    """Extract sections from a DEF 14A (ProxyStatement) object."""
    if section == "compensation":
        try:
            parts = []
            if hasattr(obj, 'peo_name') and obj.peo_name:
                parts.append(f"CEO/PEO: {obj.peo_name}")
            if hasattr(obj, 'peo_total_comp') and obj.peo_total_comp is not None:
                parts.append(f"PEO Total Compensation: ${obj.peo_total_comp:,.0f}")
            if hasattr(obj, 'neo_avg_total_comp') and obj.neo_avg_total_comp is not None:
                parts.append(f"NEO Average Total Compensation: ${obj.neo_avg_total_comp:,.0f}")
            if hasattr(obj, 'executive_compensation'):
                comp = obj.executive_compensation
                if comp is not None and not comp.empty:
                    parts.append(f"\n=== Executive Compensation Table ===\n{comp.to_string()}")
            return "\n".join(parts) if parts else None
        except Exception as e:
            logger.debug(f"Could not extract compensation: {e}")
        return None

    elif section == "pay_performance":
        try:
            parts = []
            if hasattr(obj, 'total_shareholder_return') and obj.total_shareholder_return is not None:
                parts.append(f"Total Shareholder Return: {obj.total_shareholder_return}")
            if hasattr(obj, 'company_selected_measure') and obj.company_selected_measure:
                parts.append(f"Company-Selected Measure: {obj.company_selected_measure}")
                if hasattr(obj, 'company_selected_measure_value') and obj.company_selected_measure_value is not None:
                    parts.append(f"  Value: {obj.company_selected_measure_value}")
            if hasattr(obj, 'pay_vs_performance'):
                pvp = obj.pay_vs_performance
                if pvp is not None and not pvp.empty:
                    parts.append(f"\n=== Pay vs Performance Table ===\n{pvp.to_string()}")
            return "\n".join(parts) if parts else None
        except Exception as e:
            logger.debug(f"Could not extract pay vs performance: {e}")
        return None

    elif section == "governance":
        try:
            parts = []
            if hasattr(obj, 'performance_measures'):
                measures = obj.performance_measures
                if measures:
                    parts.append(f"Performance Measures: {', '.join(measures)}")
            if hasattr(obj, 'insider_trading_policy_adopted'):
                policy = obj.insider_trading_policy_adopted
                if policy is not None:
                    parts.append(f"Insider Trading Policy Adopted: {policy}")
            return "\n".join(parts) if parts else None
        except Exception as e:
            logger.debug(f"Could not extract governance: {e}")
        return None

    return None


def _extract_schedule13_section(obj, section: str) -> Optional[str]:
    """Extract sections from a Schedule 13D/13G object."""
    if section == "ownership":
        try:
            parts = []
            if hasattr(obj, 'is_amendment'):
                parts.append(f"Amendment: {obj.is_amendment}")
            if hasattr(obj, 'total_shares') and obj.total_shares is not None:
                parts.append(f"Total Shares: {obj.total_shares:,}")
            if hasattr(obj, 'total_percent') and obj.total_percent is not None:
                parts.append(f"Ownership Percentage: {obj.total_percent:.1f}%")
            if hasattr(obj, 'is_passive_investor'):
                parts.append(f"Passive Investor: {obj.is_passive_investor}")
            return "\n".join(parts) if parts else None
        except Exception as e:
            logger.debug(f"Could not extract 13D/G ownership: {e}")
        return None

    elif section == "purpose":
        # Schedule 13D Item 4 is "Purpose of Transaction"; Schedule 13G has no such item
        items = getattr(obj, 'items', None)
        return getattr(items, 'item4_purpose_of_transaction', None)

    return None


def _extract_13f_section(obj, section: str, limit: int = DEFAULT_HOLDINGS_LIMIT) -> Optional[str]:
    """Extract sections from a 13F-HR (ThirteenF) object.

    ``limit`` is the most holdings rows to list; ``0`` lists every row.
    """
    if section == "holdings":
        try:
            # ``ThirteenF.holdings`` is a DataFrame: its truth value raises and
            # iterating it yields column names, so read its rows the way
            # ``_get_fund_holdings`` in ownership.py does.
            holdings = getattr(obj, 'holdings', None)
            if holdings is not None and not holdings.empty:
                total = len(holdings)
                # ``ThirteenF.holdings`` is sorted by Value descending, so the
                # first rows are the top holdings. DataFrame.head(0) is empty,
                # so 0 ("all") must become the row count.
                wanted = total if limit == 0 else min(limit, total)
                parts = []
                for h in _holding_rows(holdings, wanted):
                    line = f"  {h.get('company', 'Unknown')}"
                    if "shares" in h:
                        line += f" | {h['shares']:,} shares"
                    if "value" in h:
                        line += f" | ${h['value']:,}"
                    parts.append(line)
                # ``_holding_rows`` skips rows with no usable cell, so count what was listed.
                header = f"Top holdings ({len(parts)} of {total}):"
                return header + "\n" + "\n".join(parts)
        except Exception as e:
            logger.warning(f"Could not extract 13F holdings: {e}")
        return None

    elif section == "summary":
        try:
            parts = []
            if hasattr(obj, 'management_company_name') and obj.management_company_name:
                parts.append(f"Management Company: {obj.management_company_name}")
            if hasattr(obj, 'report_period') and obj.report_period:
                parts.append(f"Report Period: {obj.report_period}")
            if hasattr(obj, 'total_holdings') and obj.total_holdings is not None:
                parts.append(f"Total Holdings: {obj.total_holdings}")
            if hasattr(obj, 'total_value') and obj.total_value is not None:
                parts.append(f"Total Value: ${obj.total_value:,}")
            return "\n".join(parts) if parts else None
        except Exception as e:
            logger.debug(f"Could not extract 13F summary: {e}")
        return None

    return None
