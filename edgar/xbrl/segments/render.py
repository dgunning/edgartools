"""DataFrame and rich rendering for a Breakdown."""
from __future__ import annotations

from typing import List, Optional, Sequence, Union

import pandas as pd

from edgar.exceptions import ValidationError
from edgar.xbrl.segments.models import FIXED_COLUMNS, ROLES

__all__ = ["to_dataframe", "render_rich", "validation_messages"]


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
        messages.append(f"{name}: {rec.describe(_reconciling_labels(bd))}.")
        if rec.consolidated is None:
            continue
        leaves = sum(r.amounts.get(col) or 0.0 for r in bd.rows if r.role == "segment")
        excess = leaves - rec.consolidated
        if excess > rec.tolerance:
            messages.append(
                f"{name}: reportable segments sum to {leaves:,.0f}, {excess:,.0f} more than the "
                f"consolidated {rec.consolidated:,.0f}. Segment amounts include intersegment "
                f"sales or sit under subtotals; the reconciling rows remove the difference, "
                f"so use total() or the level-0 rows rather than summing every segment.")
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
    caption = f"{bd.concept}" + (f" · {scale_note}" if scale_note else "")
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
    table.add_row(Text("Consolidated total", style="bold"),
                  *[Text(_fmt(t, scale), style="bold") for t in totals])

    lines = []
    names = _reconciling_labels(bd)
    for p in bd.periods:
        rec = bd.reconciliation.get(p)
        if rec is not None:
            mark = "✓" if rec.ok else ("?" if rec.status == "not_checkable" else "✗")
            lines.append(Text(f"{mark} {bd.period_labels.get(p, p)}: {rec.describe(names)}",
                              style="green" if rec.ok else "yellow"))
    for w in bd.warnings:
        lines.append(Text(f"Note: {w}", style="dim"))
    return Group(table, *lines)
