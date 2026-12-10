"""DataFrame and rich rendering for a Breakdown."""
from __future__ import annotations

from typing import List, Optional, Sequence, Union

import pandas as pd

from edgar.exceptions import ValidationError
from edgar.xbrl.segments.axes import row_noun
from edgar.xbrl.segments.models import FIXED_COLUMNS, ROLES

__all__ = ["to_dataframe", "render_rich", "validation_messages", "render_segment_report"]


def _roles(roles: Optional[Union[str, Sequence[str]]]) -> Optional[tuple]:
    if roles is None:
        return None
    wanted = (roles,) if isinstance(roles, str) else tuple(roles)
    unknown = [r for r in wanted if r not in ROLES]
    if unknown:
        raise ValidationError(f"Unknown row role(s) {unknown}; roles are {', '.join(ROLES)}.",
                              parameter="roles", invalid_value=roles, suggestions=list(ROLES))
    return wanted


def to_dataframe(bd, roles=None) -> pd.DataFrame:
    wanted = _roles(roles)
    records = []
    for r in bd.rows:
        if wanted is not None and r.role not in wanted:
            continue
        rec = {"label": r.label, "member": r.member, "parent": r.parent, "level": r.level,
               "role": r.role, "method": r.method, "concept": bd.concept}
        for p in bd.periods:
            rec[p] = r.amounts.get(p)
        records.append(rec)
    columns = list(FIXED_COLUMNS) + list(bd.periods)
    df = pd.DataFrame.from_records(records, columns=columns)
    for p in bd.periods:
        df[p] = pd.to_numeric(df[p], errors="coerce").astype("float64")
    df["level"] = df["level"].astype("int64")
    return df


def validation_messages(bd) -> List[str]:
    messages = []
    for col in bd.periods:
        rec = bd.reconciliation.get(col)
        if rec is None:
            continue
        name = bd.period_labels.get(col, col)
        messages.append(f"{name}: {rec.describe(_reconciling_labels(bd), row_noun(bd.by))}.")
        if rec.consolidated is None:
            continue
        leaves = sum(r.amounts.get(col) or 0.0 for r in bd.rows if r.role == "segment")
        excess = leaves - rec.consolidated
        if excess > rec.tolerance and bd.by == "segment":
            messages.append(
                f"{name}: reportable segments sum to {leaves:,.0f}, {excess:,.0f} more than the "
                f"consolidated {rec.consolidated:,.0f}. Segment amounts include intersegment "
                f"sales or sit under subtotals; the reconciling rows remove the difference, "
                f"so use total() or the level-0 rows rather than summing every segment.")
        elif excess > rec.tolerance:
            messages.append(
                f"{name}: the {row_noun(bd.by)} sum to {leaves:,.0f}, {excess:,.0f} more than the "
                f"consolidated {rec.consolidated:,.0f}, because some sit under subtotals; use "
                f"total() or the level-0 rows rather than summing every row.")
    for w in bd.warnings:
        messages.append(f"Note: {w}")
    return messages


def _reconciling_labels(bd):
    return {r.member: r.label for r in bd.rows if r.role == "reconciling" and r.member}


def _scale(bd):
    amounts = [abs(v) for r in bd.rows for v in r.amounts.values() if v is not None]
    biggest = max(amounts) if amounts else 0
    if biggest >= 1e9:
        return 1e6, "in millions"
    if biggest >= 1e6:
        return 1e3, "in thousands"
    return 1.0, None


def _fmt(value: Optional[float], scale: float) -> str:
    if value is None or pd.isna(value):
        return ""
    v = value / scale
    text = f"{abs(v):,.0f}" if scale > 1 or float(v).is_integer() else f"{abs(v):,.2f}"
    return f"({text})" if v < 0 else text


def render_rich(bd):
    from rich import box
    from rich.console import Group
    from rich.table import Table
    from rich.text import Text

    scale, scale_note = _scale(bd)
    title = f"{bd.entity_name + ' — ' if bd.entity_name else ''}{bd.concept_label} by {bd.by}"
    caption = (f"{bd.concept}" + (f" · {bd.classification}" if bd.classification else "")
               + (f" · {scale_note}" if scale_note else ""))
    table = Table(title=title, caption=caption, box=box.SIMPLE_HEAVY, show_lines=False)
    table.add_column("", no_wrap=True, min_width=24)
    for p in bd.periods:
        table.add_column(bd.period_labels.get(p, p), justify="right")
    styles = {"segment": "", "subtotal": "bold", "reconciling": "italic dim",
              "unexplained": "bold red"}
    for r in bd.rows:
        label = "  " * r.level + r.label
        if r.role == "reconciling":
            label += "  (reconciling)"
        elif r.role == "unexplained":
            label += "  (unexplained)"
        style = styles.get(r.role, "")
        table.add_row(Text(label, style=style),
                      *[Text(_fmt(r.amounts.get(p), scale), style=style) for p in bd.periods])
    totals = [bd.total(p) for p in bd.periods]
    table.add_row(Text(_total_label(bd), style="bold"),
                  *[Text(_fmt(t, scale), style="bold") for t in totals])

    lines = _status_lines(bd)
    return Group(table, *lines)


def _total_label(bd) -> str:
    """'Consolidated total' only when every period has a consolidated fact to check against."""
    has_fact = [bd.reconciliation[p].consolidated is not None
                for p in bd.periods if p in bd.reconciliation]
    if has_fact and all(has_fact):
        return "Consolidated total"
    if any(has_fact):
        return "Total (sum of rows where no consolidated fact)"
    return "Sum of rows (no consolidated fact)"


def _status_lines(bd) -> list:
    """One reconciliation line per period, then the warnings."""
    from rich.text import Text
    lines = []
    names = _reconciling_labels(bd)
    for p in bd.periods:
        rec = bd.reconciliation.get(p)
        if rec is not None:
            mark = "✓" if rec.ok else ("?" if rec.status == "not_checkable" else "✗")
            lines.append(Text(f"{mark} {bd.period_labels.get(p, p)}: {rec.describe(names, row_noun(bd.by))}",
                              style="green" if rec.ok else "yellow"))
    for w in bd.warnings:
        lines.append(Text(f"Note: {w}", style="dim"))
    return lines


# ---------------------------------------------------------------------------
# SegmentReport
# ---------------------------------------------------------------------------

def _try(getter):
    """(Breakdown, None) or (None, the reason it is not available)."""
    from edgar.exceptions import SegmentDataNotFoundError
    try:
        return getter(), None
    except SegmentDataNotFoundError as e:
        return None, e.reason or str(e)


def _latest_status(bd) -> str:
    if not bd.periods:
        return ""
    col = bd.periods[0]
    rec = bd.reconciliation.get(col)
    scale, note = _scale(bd)
    amount = f"{_fmt(bd.total(col), scale)}{' (' + note + ')' if note else ''}"
    status = rec.describe(_reconciling_labels(bd)) if rec is not None else ""
    what = "total" if rec is not None and rec.consolidated is not None else "sum of rows"
    return f"{bd.period_labels.get(col, col)} {what} {amount}; {status}"


def _segment_names(bd) -> str:
    names = [r.label for r in bd.rows if r.level == 0 and r.role in ("segment", "subtotal")]
    return ", ".join(names)


def render_segment_report(report):
    from rich import box
    from rich.console import Group
    from rich.table import Table
    from rich.text import Text

    revenue, revenue_err = _try(lambda: report.revenue)
    profit, profit_err = _try(lambda: report.profit)
    choice = report.profit_choice
    base = revenue or profit
    entity = base.entity_name if base is not None and base.entity_name else None

    table = Table(title=f"{entity + ' — ' if entity else ''}Segments", caption=report.filing,
                  box=box.SIMPLE_HEAVY, show_header=False)
    table.add_column("", style="bold", no_wrap=True)
    table.add_column("")
    table.add_row("Segments", _segment_names(base) if base is not None else Text("none valued", style="yellow"))
    if revenue is not None:
        table.add_row("Revenue", f"{revenue.concept_label} ({revenue.concept})\n{_latest_status(revenue)}")
    else:
        table.add_row("Revenue", Text(revenue_err or "", style="yellow"))
    if choice is None:
        table.add_row("Profit", Text(profit_err or "", style="yellow"))
    else:
        m = choice.measure
        detail = _latest_status(profit) if profit is not None else (profit_err or "")
        table.add_row("Profit", f"{m.label} ({m.concept}), {m.family}\n{detail}")
        table.add_row("Chosen", Text(f"by concept family ({len(choice.candidates)} candidate"
                                     f"{'s' if len(choice.candidates) != 1 else ''}); not marked in XBRL",
                                     style="dim"))
        if choice.alternatives:
            table.add_row("Alternatives", Text("\n".join(f"{a.label} ({a.concept}), {a.family}"
                                                         for a in choice.alternatives), style="yellow"))
    table.add_row("Assets", "tagged by segment (us-gaap:Assets)" if report.has_assets
                  else Text("not tagged by segment", style="dim"))
    table.add_row("Views", ", ".join(report.views) or "none")
    hint = Text("seg.revenue · seg.profit · seg.profit_measures · seg.assets · seg.breakdown(concept)",
                style="dim")
    return Group(table, hint)
