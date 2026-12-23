"""Revenue breakdowns from a single annual filing."""

from dataclasses import asdict

from edgar.ai.mcp.tools.base import ToolResponse, error, format_filing_summary, resolve_company, success, tool
from edgar.exceptions import SegmentDataNotFoundError, ValidationError
from edgar.financials import Financials
from edgar.xbrl.segments.axes import SUPPORTED_ALIASES


@tool(
    name="edgar_breakdown",
    read_only=True,
    description=(
        "Break down revenue in the latest 10-K by segment, geography, product or industry. "
        "Returns all years in that filing by default, with row roles and reconciliation "
        "to consolidated revenue for each year. Use the consolidated figure for totals "
        "to avoid double counting subtotals and their children."
    ),
    params={
        "identifier": {"type": "string", "description": "Company ticker, CIK or name"},
        "by": {
            "type": "string",
            "enum": list(SUPPORTED_ALIASES),
            "default": "segment",
            "description": "Revenue grouping. Available groupings depend on the filing.",
        },
        "period": {
            "type": "string",
            "description": "One fiscal year (e.g. FY2025). Omit for all years in the latest 10-K.",
        },
    },
    required=["identifier"],
)
async def edgar_breakdown(identifier: str, by: str = "segment", period: str | None = None) -> ToolResponse:
    """Use the same filing for the rows, the totals and the source citation."""
    if not isinstance(identifier, str) or not identifier.strip():
        return error("Provide a company ticker, CIK or name.", error_code="INVALID_ARGUMENTS")
    if by not in SUPPORTED_ALIASES:
        return error(f"Choose by from {', '.join(SUPPORTED_ALIASES)}.", error_code="INVALID_ARGUMENTS")
    if period is not None and (not isinstance(period, str) or not period.strip()):
        return error("Pass a fiscal year such as FY2025 or omit period.", error_code="INVALID_ARGUMENTS")

    company = resolve_company(identifier)
    # Most companies have a 10-K in recent submissions. Fetch older pages only
    # when needed, for example for an issuer that no longer files.
    filing = company.get_filings(form="10-K", amendments=False, trigger_full_load=False).latest()
    if filing is None:
        filing = company.get_filings(form="10-K", amendments=False).latest()
    if filing is None:
        return error(f"No 10-K found for {identifier}.", error_code="FILING_NOT_FOUND")

    financials = Financials.extract(filing)
    if financials is None:
        return error(f"10-K {filing.accession_number} has no XBRL data.", error_code="NO_XBRL_DATA")

    try:
        bd = financials.breakdown("Revenue", by=by, period=period)
    except SegmentDataNotFoundError as exc:
        return error(exc.message, suggestions=exc.suggestions, error_code="NO_BREAKDOWN_DATA")
    except ValidationError as exc:
        return error(exc.message, suggestions=exc.suggestions, error_code="INVALID_ARGUMENTS")

    # Keep the hierarchy and null amounts. Flattening through a DataFrame can turn
    # missing amounts into NaN, which is not a JSON number.
    return success({
        "filing": format_filing_summary(filing),
        "concept": bd.concept,
        "by": bd.by,
        "axis": bd.axis,
        "classification": bd.classification,
        "periods": list(bd.periods),
        "period_labels": dict(bd.period_labels),
        "rows": [
            {
                "label": row.label,
                "member": row.member,
                "parent": row.parent,
                "level": row.level,
                "role": row.role,
                "method": row.method,
                "amounts": dict(row.amounts),
            }
            for row in bd.rows
        ],
        "reconciliation": {key: asdict(rec) for key, rec in bd.reconciliation.items()},
        "warnings": list(bd.warnings),
    })
