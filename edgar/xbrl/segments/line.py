"""Drill-down from a statement line: the line's own concept by segment (or geography or product),
for the line's periods.

Only the line's own concept is broken down, and it is checked against the number on the
statement: the consolidated fact, or, when the filing has none for a period (a line the
statement builds from member facts, such as DIS cost of sales from services and products), the
line's own value. A gap is shown as an unexplained row, never hidden. A related concept
from the line's standard family is never substituted: on 69 10-Ks, 69 of the 71 lines whose
own concept was not tagged by segment had a related concept that was a different amount (an
insurer's "Total revenues" versus its earned premiums). The error names those concepts and
their amounts instead, so the caller can choose one knowingly with `Financials.breakdown()`.
"""
from __future__ import annotations

import functools
from typing import List, Optional, Sequence, Union

import pandas as pd

from edgar.exceptions import SegmentDataNotFoundError, ValidationError
from edgar.xbrl.segments.axes import dim_column, resolve_axis

__all__ = ["line_breakdown"]

_MAX_RELATED = 3


def line_breakdown(xbrl, row, by: str = "segment",
                   period: Union[None, str, int, Sequence[Union[str, int]]] = None,
                   period_keys: Optional[Sequence[str]] = None):
    """Break a rendered statement row down by segment, geography, product or industry.

    Args:
        xbrl: the statement's XBRL object.
        row: the rendered statement row (`StatementLineItem` passes its own).
        by: 'segment', 'geography', 'product' or 'industry', or the QName of one of their axes.
        period: None for the statement's periods, in its column order (a 10-Q's quarters
            and year to date together); otherwise as `Financials.breakdown()`.
        period_keys: the statement's columns as period keys. Without them, every period
            the row has a value for, newest first.

    Raises:
        ValidationError: the row is a heading, or one member of an axis (a cross-cut).
        SegmentDataNotFoundError: the row's concept is not tagged on the axis; the reason
            names related concepts that are, with their amounts.
    """
    from edgar.xbrl.segments import breakdown

    meta = row.metadata or {}
    label = row.label
    if xbrl is None:
        raise SegmentDataNotFoundError(reason=f"the statement of '{label}' has no XBRL")
    concept = meta.get("concept") or ""
    if not concept or row.is_abstract or not meta.get("has_values"):
        raise ValidationError(f"'{label}' is a heading with no values to break down.",
                              parameter="line", invalid_value=label)
    members = meta.get("dimension_metadata") or []
    if members or row.is_dimension:
        names = ", ".join(f"{m.get('dimension')} = {m.get('member_label') or m.get('member')}" for m in members)
        raise ValidationError(
            f"'{label}' is one member of an axis ({names or 'a dimension'}); breaking a member down "
            f"by {by} is a cross-cut, which is not supported yet. Break down its total line instead.",
            parameter="line", invalid_value=label)
    qname = concept.replace("_", ":", 1)
    keys = list(period_keys) if period_keys else sorted(meta.get("period_types") or {},
                                                          key=_end_date, reverse=True)
    periods = period if period is not None else (keys or None)
    targets = {k: v for k, v in zip(keys, [c.value for c in (row.cells or [])], strict=False)
               if isinstance(v, (int, float)) and not isinstance(v, bool)} if period_keys else {}
    try:
        return breakdown(xbrl, qname, by=by, period=periods, targets=targets)
    except SegmentDataNotFoundError as e:
        hint = _related_hint(xbrl, qname, meta.get("standard_concept"), keys, by)
        if not hint:
            raise
        raise SegmentDataNotFoundError(filing=e.filing, views=e.views, suggestions=e.suggestions,
                                       reason=f"{e.reason}. {hint}") from None


def _related_hint(xbrl, qname: str, standard_concept: Optional[str], keys: List[str], by="segment") -> str:
    """Related concepts tagged on the `by` axis, each with its amount and the line's, or ''."""
    family = _family(standard_concept) if standard_concept else frozenset()
    if not family:
        return ""
    frame = xbrl.facts.query().with_dimensions().to_dataframe()
    axis, alias = resolve_axis(by)
    seg_col = dim_column(axis)
    if seg_col not in frame:
        return ""
    on_axis = frame[frame[seg_col].notna() & frame.numeric_value.notna()]
    related = sorted(c for c in set(on_axis.concept)
                     if c != qname and c.split(":", 1)[-1] in family)[:_MAX_RELATED]
    if not related:
        return ""
    key = keys[0] if keys else None
    line_value = _consolidated(frame, qname, key)
    parts = []
    for concept in related:
        amount = _consolidated(frame, concept, key)
        if amount is None or line_value is None:
            parts.append(concept)
        elif amount == line_value:
            parts.append(f"{concept} ({_fmt(amount)}, the same amount as this line)")
        else:
            parts.append(f"{concept} ({_fmt(amount)}; this line is {_fmt(line_value)})")
    return (f"Related concepts tagged by {alias}: {'; '.join(parts)}. They are not substituted, "
            f"because they usually measure something else; break one down with "
            f"Financials.breakdown('{related[0]}'{'' if alias == 'segment' else f', by={alias!r}'})")


@functools.lru_cache(maxsize=256)
def _family(standard_concept: str) -> frozenset:
    """Local names mapped to a standard concept (the mapping keys are bare local names)."""
    from edgar.xbrl.standardization.reverse_index import members_of
    try:
        members = members_of(standard_concept)
    except ValidationError:
        return frozenset()
    return frozenset(_local(m.mapping_key) for m in members)


def _local(mapping_key: str) -> str:
    """'Revenues', 'ifrs-full_Revenue' and 'ifrs:Assets' to their local names."""
    if mapping_key.startswith("ifrs"):
        return mapping_key.split(":", 1)[-1] if ":" in mapping_key else mapping_key.split("_", 1)[-1]
    return mapping_key


def _consolidated(frame: pd.DataFrame, concept: str, period_key: Optional[str]) -> Optional[float]:
    """The single consolidated (no-dimension) value of a concept for a period, else None."""
    facts = frame[(frame.concept == concept) & frame.numeric_value.notna()]
    dims = [c for c in facts.columns if c.startswith("dim_")]
    if dims:
        facts = facts[facts[dims].isna().all(axis=1)]
    if period_key:
        facts = facts[facts.period_key == period_key]
    values = set(facts.numeric_value.astype(float))
    return values.pop() if len(values) == 1 else None


def _end_date(period_key: str) -> str:
    return period_key.rsplit("_", 1)[-1]


def _fmt(value: float) -> str:
    return f"{value / 1e6:,.0f}M" if abs(value) >= 1e6 else f"{value:,.0f}"
