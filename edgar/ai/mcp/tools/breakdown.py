"""Revenue breakdowns from a single annual or quarterly filing."""

from dataclasses import asdict

from edgar.ai.mcp.tools.base import ToolResponse, error, format_filing_summary, resolve_company, success, tool
from edgar.exceptions import SegmentDataNotFoundError, ValidationError
from edgar.financials import Financials
from edgar.xbrl.segments.axes import SUPPORTED_ALIASES


@tool(
    name="edgar_breakdown",
    read_only=True,
    description=(
        "Break down revenue in the latest 10-K or 10-Q by segment, geography, product or industry. "
        "Returns row roles and reconciliation to consolidated revenue for each period. "
        "Use the consolidated figure for totals "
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
            "description": (
                "A fiscal year (FY2025) in a 10-K; a quarter (Q2 FY2026) or YTD in a 10-Q. Omit for all years in "
                "a 10-K, or the current quarter and the same quarter a year earlier in a 10-Q."
            ),
        },
        "form": {
            "type": "string",
            "enum": ["10-K", "10-Q"],
            "default": "10-K",
            "description": "Use the latest annual (10-K) or quarterly (10-Q) filing.",
        },
    },
    required=["identifier"],
)
async def edgar_breakdown(
    identifier: str, by: str = "segment", period: str | None = None, form: str = "10-K"
) -> ToolResponse:
    """Use the same filing for the rows, the totals and the source citation."""
    if not isinstance(identifier, str) or not identifier.strip():
        return error("Provide a company ticker, CIK or name.", error_code="INVALID_ARGUMENTS")
    if by not in SUPPORTED_ALIASES:
        return error(f"Choose by from {', '.join(SUPPORTED_ALIASES)}.", error_code="INVALID_ARGUMENTS")
    if form not in ("10-K", "10-Q"):
        return error("Choose 10-K or 10-Q for form.", error_code="INVALID_ARGUMENTS")
    if period is not None and (not isinstance(period, str) or not period.strip()):
        return error("Pass a fiscal year, quarter or YTD, or omit period.", error_code="INVALID_ARGUMENTS")
    if form == "10-K" and period is not None and period.strip().upper() == "YTD":
        return error(
            "YTD applies only to a 10-Q. Pass form='10-Q', or a fiscal year such as FY2025 for a 10-K.",
            error_code="INVALID_ARGUMENTS",
        )

    company = resolve_company(identifier)
    # Fetch older pages only if the requested form is absent from recent submissions.
    filing = company.get_filings(form=form, amendments=False, trigger_full_load=False).latest()
    if filing is None:
        filing = company.get_filings(form=form, amendments=False).latest()
    if filing is None:
        return error(f"No {form} found for {identifier}.", error_code="FILING_NOT_FOUND")

    financials = Financials.extract(filing)
    if financials is None:
        return error(f"{form} {filing.accession_number} has no XBRL data.", error_code="NO_XBRL_DATA")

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
