"""Result objects of the breakdown engine (design §2, §6)."""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping, Optional, Sequence, Tuple, Union

import pandas as pd

from edgar.exceptions import ValidationError

__all__ = ["ROLES", "STATUSES", "BreakdownRow", "Reconciliation", "BreakdownNode",
           "BreakdownValidation", "Breakdown"]

ROLES = ("segment", "subtotal", "reconciling", "unexplained")
STATUSES = ("tie", "tie_with_reconciling", "unexplained", "not_checkable")

# The DataFrame columns ahead of the period columns. A contract: append, never reorder.
FIXED_COLUMNS = ("label", "member", "parent", "level", "role", "method", "concept")


def _frozen(mapping) -> Mapping:
    return MappingProxyType(dict(mapping))


@dataclass(frozen=True)
class BreakdownRow:
    """One row: a segment, a subtotal above segments, a reconciling item or the unexplained gap.

    `member` is the XBRL member QName (None for the unexplained row); `parent` is the parent
    row's member, None at the top level. `amounts` maps period column to amount, None when the
    row has no amount for that period.
    """
    label: str
    member: Optional[str]
    parent: Optional[str]
    level: int
    role: str
    method: str
    amounts: Mapping[str, Optional[float]] = field(default_factory=dict)

    def value(self, period: Optional[str] = None) -> Optional[float]:
        if period is None:
            return next(iter(self.amounts.values()), None)
        return self.amounts.get(period)


@dataclass(frozen=True)
class Reconciliation:
    """How one period's rows reach the consolidated amount.

    status: 'tie' (segments alone equal it), 'tie_with_reconciling' (segments plus
    `rows_used`), 'unexplained' (a residual remains and is shown as a row) or
    'not_checkable' (the concept has no consolidated fact for the period).
    `residual` is the consolidated amount less the segments and rows used, the amount of the
    'Unexplained difference' row when there is one.
    """
    period: str
    status: str
    consolidated: Optional[float]
    segment_sum: float
    rows_used: Tuple[str, ...]
    residual: Optional[float]
    tolerance: float

    @property
    def ok(self) -> bool:
        return self.status in ("tie", "tie_with_reconciling")

    def describe(self, labels: Optional[Mapping[str, str]] = None, noun: str = "segments") -> str:
        if self.status == "tie":
            return f"{noun} tie to the consolidated total"
        if self.status == "tie_with_reconciling":
            names = [(labels or {}).get(m, m) for m in self.rows_used]
            return f"{noun} tie with reconciling rows ({', '.join(names)})"
        if self.status == "unexplained":
            return f"{self.residual:+,.0f} unexplained (shown as a row)"
        return "no consolidated fact to check against"


@dataclass(frozen=True)
class BreakdownNode:
    row: BreakdownRow
    children: Tuple["BreakdownNode", ...] = ()


@dataclass(frozen=True)
class BreakdownValidation:
    """The result of `Breakdown.validate()`: never raised, always returned."""
    ok: bool
    reconciliation: Mapping[str, Reconciliation]
    messages: Tuple[str, ...]

    def __str__(self) -> str:
        return "\n".join(self.messages)

    def __rich__(self):
        from rich.text import Text
        return Text("\n".join(self.messages), style=None if self.ok else "yellow")


PeriodArg = Optional[Union[str, int]]


@dataclass(frozen=True, eq=False)
class Breakdown:
    """A concept broken down along one axis for every reporting period of one filing.

    `rows` holds every row, segments, subtotals, reconciling and unexplained alike. A row's
    role is 'segment' for a member of the axis being broken down, whichever axis that is (a
    reportable segment, a geographic area, a product line).
    The level-0 rows of a period add up to the consolidated total; `total()` returns it.
    `classification` names the filing's table whose members are the rows, for an axis that
    carries several classifications (product, geography); None for the segment axis.
    """
    concept: str
    concept_label: str
    axis: str
    by: str
    rows: Tuple[BreakdownRow, ...]
    periods: Tuple[str, ...]
    period_labels: Mapping[str, str]
    period_keys: Mapping[str, str]
    basis: Mapping[str, str]
    reconciliation: Mapping[str, Reconciliation]
    warnings: Tuple[str, ...]
    entity_name: Optional[str] = None
    document: Optional[str] = None
    classification: Optional[str] = None

    # -- periods --------------------------------------------------------------
    def _column(self, period: PeriodArg) -> str:
        if period is None:
            if not self.periods:
                raise ValidationError("This breakdown has no periods.", parameter="period")
            return self.periods[0]
        text = (f"FY{period}" if isinstance(period, int) and not isinstance(period, bool)
                else str(period).strip())
        for col in self.periods:
            if text.lower() in (col.lower(), self.period_keys.get(col, "").lower(),
                                self.period_labels.get(col, "").lower()):
                return col
        raise ValidationError(
            f"Period {period!r} is not in this breakdown. Available: "
            + ", ".join(f"{self.period_labels.get(c, c)} ({c})" for c in self.periods),
            parameter="period", invalid_value=period,
            suggestions=[self.period_labels.get(c, c) for c in self.periods])

    # -- totals ---------------------------------------------------------------
    def total(self, period: PeriodArg = None) -> float:
        """The consolidated amount for a period (the latest by default).

        This is the filed consolidated fact, which the level-0 rows add up to. A concept with
        no consolidated fact (status 'not_checkable') returns the sum of the level-0 rows.
        """
        col = self._column(period)
        rec = self.reconciliation.get(col)
        if rec is not None and rec.consolidated is not None:
            return rec.consolidated
        return float(sum(r.amounts.get(col) or 0.0 for r in self.rows if r.level == 0))

    # -- views ----------------------------------------------------------------
    def to_dataframe(self, roles: Optional[Union[str, Sequence[str]]] = None) -> pd.DataFrame:
        """Every row by default. Columns: label, member, parent, level, role, method, concept,
        then one column per period (`Breakdown.periods`).

        Summing every row double counts subtotals and their segments; use `total()` for the
        consolidated amount, or `roles="segment"` for a mix of reportable segments.
        """
        from edgar.xbrl.segments.render import to_dataframe
        return to_dataframe(self, roles)

    @property
    def tree(self) -> Tuple[BreakdownNode, ...]:
        """The rows as a tree: top-level nodes, each holding its children."""
        def build(parent: Optional[str], level: int) -> Tuple[BreakdownNode, ...]:
            nodes = []
            for r in self.rows:
                if r.level == level and r.parent == parent:
                    kids = build(r.member, level + 1) if r.member and r.role == "subtotal" else ()
                    nodes.append(BreakdownNode(r, kids))
            return tuple(nodes)
        return build(None, 0)

    def validate(self) -> BreakdownValidation:
        """Explain each period's reconciliation. Never raises for a period that does not tie."""
        from edgar.xbrl.segments.render import validation_messages
        messages = validation_messages(self)
        ok = all(r.ok for r in self.reconciliation.values())
        return BreakdownValidation(ok=ok, reconciliation=self.reconciliation, messages=tuple(messages))

    def __len__(self) -> int:
        return len(self.rows)

    def __rich__(self):
        from edgar.xbrl.segments.render import render_rich
        return render_rich(self)

    def __repr__(self) -> str:
        from edgar.richtools import repr_rich
        return repr_rich(self.__rich__())

    def __str__(self) -> str:
        return (f"Breakdown({self.concept} by {self.by}: {len(self.rows)} rows, "
                f"periods {', '.join(self.period_labels.get(p, p) for p in self.periods)})")
