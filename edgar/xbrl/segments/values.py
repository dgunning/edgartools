"""Value each segment member for one period (design §4 step 3).

A fact's *signature* is the set of (axis, member) pairs it carries besides the segment axis.
The same segment amount is often tagged several times: plain, with
ConsolidationItems=OperatingSegments, with intersegment sales split out, by customer type.
The engine picks one *basis*, the acceptable signature shared by the most members, so a
period never mixes external revenue with revenue including intersegment sales (CAT, §5.2).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, FrozenSet, List, Optional, Tuple

import pandas as pd

from edgar.xbrl.segments.axes import CONSOLIDATION_AXIS, OPERATING_SEGMENTS, SEGMENT_AXIS, SUBSEGMENT_AXIS, axis_from_column, local_name

__all__ = ["Fact", "PeriodFacts", "MemberValues", "value_members", "describe_signature"]

Signature = FrozenSet[Tuple[str, str]]


@dataclass(frozen=True)
class Fact:
    pairs: Signature          # every (axis, member) on the fact, the target axis included
    value: float
    decimals: Optional[int]   # None for INF or unparseable
    axis: str = SEGMENT_AXIS  # the axis being broken down by (segment, geography, product ...)

    @property
    def segment(self) -> Optional[str]:
        """The fact's member on the target axis (a segment, a region, a product line)."""
        return dict(self.pairs).get(self.axis)

    @property
    def signature(self) -> Signature:
        """The pairs other than the target axis."""
        return frozenset(p for p in self.pairs if p[0] != self.axis)


class PeriodFacts:
    """The concept's numeric facts for one period, indexed by signature."""

    def __init__(self, frame: pd.DataFrame, dim_columns: List[str], axis: str = SEGMENT_AXIS):
        self.axis = axis
        axes = [(c, axis_from_column(c)) for c in dim_columns]
        # Duplicate facts for one context (a precise amount and a rounded restatement, such as
        # CSX's 14,092M at decimals -6 beside 14.1B at -8) carry one value: the most precise.
        by_pairs: Dict[Signature, Fact] = {}
        # to_dict, not itertuples: axis columns such as 'dim_us-gaap_X' are not identifiers.
        for values in frame[["numeric_value", "decimals", *dim_columns]].to_dict("records"):
            pairs = frozenset((axis, values[col]) for col, axis in axes
                              if isinstance(values.get(col), str) and values[col])
            fact = Fact(pairs, float(values["numeric_value"]), _decimals(values.get("decimals")), axis)
            held = by_pairs.get(pairs)
            if held is None or _precision(fact) > _precision(held):
                by_pairs[pairs] = fact
        self.facts: List[Fact] = list(by_pairs.values())

    def consolidated(self) -> Optional[Fact]:
        return next((f for f in self.facts if not f.pairs), None)

    def segment_facts(self) -> List[Fact]:
        return [f for f in self.facts if f.segment is not None]

    def without_segment(self) -> List[Fact]:
        return [f for f in self.facts if f.segment is None and f.pairs]

    def decimals(self) -> List[int]:
        """Decimals of the facts a reconciliation can sum: the consolidated fact, the segment
        facts and the consolidation items. Facts on other axes alone (a product or
        geography table, an acquired business) are never summed, so a coarsely rounded one
        must not loosen the tolerance. With a consolidated fact, nothing rounded more coarsely
        than it counts either: a segment-by-product narrative amount (ABT's COVID-19 testing
        at 1.6B, decimals -8) sits on the segment axis but is not part of the sum."""
        cons = self.consolidated()
        floor = cons.decimals if cons is not None and cons.decimals is not None else None
        return [f.decimals for f in self.facts if f.decimals is not None and _summable(f)
                and (floor is None or f.decimals >= floor)]


def _summable(f: Fact) -> bool:
    return f.segment is not None or all(a == CONSOLIDATION_AXIS for a, _ in f.pairs)


def _precision(f: Fact) -> float:
    """Higher is more precise; INF decimals (None) is exact."""
    return float("inf") if f.decimals is None else f.decimals


def _decimals(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def describe_signature(sig: Signature) -> str:
    if not sig:
        return "as tagged, no other axes"
    return ", ".join(f"{local_name(a).replace('Axis', '')}={local_name(m).replace('Member', '')}"
                     for a, m in sorted(sig))


@dataclass
class MemberValues:
    amounts: Dict[str, float] = field(default_factory=dict)
    methods: Dict[str, str] = field(default_factory=dict)
    basis: Optional[Signature] = None
    qualifiers: Dict[str, str] = field(default_factory=dict)
    split_axis: Optional[str] = None
    split_valued: List[str] = field(default_factory=list)   # members valued by summing a split
    subsegments: Dict[str, Dict[str, float]] = field(default_factory=dict)
    unvalued: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def acceptable(self, sig: Signature) -> bool:
        return all((a == CONSOLIDATION_AXIS and m == OPERATING_SEGMENTS)
                   or self.qualifiers.get(a) == m for a, m in sig)


def _qualifier_axes(seg_facts: List[Fact]) -> Dict[str, str]:
    """Axes that carry one member across the segment facts (PGR: UnderwritingOperations).

    Such an axis qualifies every amount the same way, so it does not change which amounts
    are comparable. It must appear on the facts of at least two members, and on at least
    half of the members, so a single footnote-style fact cannot become a qualifier.
    """
    members_with_any = {f.segment for f in seg_facts}
    by_axis: Dict[str, set] = {}
    carriers: Dict[str, set] = {}
    for f in seg_facts:
        for a, m in f.signature:
            if a in (CONSOLIDATION_AXIS, SUBSEGMENT_AXIS):
                continue
            by_axis.setdefault(a, set()).add(m)
            carriers.setdefault(a, set()).add(f.segment)
    need = max(2, (len(members_with_any) + 1) // 2)
    return {a: next(iter(ms)) for a, ms in by_axis.items()
            if len(ms) == 1 and len(carriers[a]) >= need}


def value_members(pf: PeriodFacts, members: List[str], total: Optional[float],
                  close: Callable[[float, float, int], bool]) -> MemberValues:
    """Value every member on the target axis (`pf.axis`) for one period.

    `members` is the presentation order (tree members first, then members seen in facts).
    `close(a, b, n_terms)` is the decimals-based tolerance test.
    """
    out = MemberValues()
    seg_facts = pf.segment_facts()
    out.qualifiers = _qualifier_axes(seg_facts)

    by_member: Dict[str, Dict[Signature, float]] = {m: {} for m in members}
    for f in seg_facts:
        by_member.setdefault(f.segment, {}).setdefault(f.signature, f.value)

    if pf.axis == SEGMENT_AXIS:     # SubsegmentsAxis nests under reportable segments only
        _collect_subsegments(by_member, out)
    _value_on_basis(by_member, out)
    _value_by_splits(pf, by_member, out, total, close)
    out.unvalued = [m for m, sigs in by_member.items() if sigs and m not in out.amounts]
    return out


def _collect_subsegments(by_member: Dict[str, Dict[Signature, float]], out: MemberValues) -> None:
    """Subsegment children (JNJ): facts on segment + SubsegmentsAxis, otherwise acceptable."""
    for m, sigs in by_member.items():
        for sig, v in sigs.items():
            sub = dict(sig).get(SUBSEGMENT_AXIS)
            if sub is None:
                continue
            rest = frozenset(p for p in sig if p[0] != SUBSEGMENT_AXIS)
            if out.acceptable(rest):
                out.subsegments.setdefault(m, {}).setdefault(sub, v)


def _value_on_basis(by_member: Dict[str, Dict[Signature, float]], out: MemberValues) -> None:
    """Value members on the basis (the acceptable signature shared by the most members), or
    else on their shortest acceptable signature, recorded as a mixed basis."""
    counts: Dict[Signature, int] = {}
    for sigs in by_member.values():
        for sig in sigs:
            if out.acceptable(sig):
                counts[sig] = counts.get(sig, 0) + 1
    if counts:
        out.basis = min(counts, key=lambda s: (-counts[s],
                                               0 if (CONSOLIDATION_AXIS, OPERATING_SEGMENTS) in s else 1,
                                               len(s), sorted(s)))
    for m, sigs in by_member.items():
        if out.basis is not None and out.basis in sigs:
            out.amounts[m] = sigs[out.basis]
            out.methods[m] = "basis"
            continue
        alternatives = sorted((s for s in sigs if out.acceptable(s)), key=lambda s: (len(s), sorted(s)))
        if alternatives:
            out.amounts[m] = sigs[alternatives[0]]
            out.methods[m] = f"mixed basis: {describe_signature(alternatives[0])}"


def _split_parts(sigs: Dict[Signature, float], out: MemberValues) -> Optional[Tuple[str, Dict[str, float]]]:
    """The extra axis, and its parts, that best splits a member with no acceptable signature:
    signatures that differ from an acceptable one by exactly one member of one axis."""
    groups: Dict[Tuple[str, Signature], Dict[str, float]] = {}
    for sig, v in sigs.items():
        extra = [p for p in sig if not out.acceptable(frozenset([p]))]
        if len(extra) != 1 or extra[0][0] in (CONSOLIDATION_AXIS, SUBSEGMENT_AXIS):
            continue
        shape = frozenset(p for p in sig if p != extra[0])
        groups.setdefault((extra[0][0], shape), {}).setdefault(extra[0][1], v)
    if not groups:
        return None
    (axis, _shape), parts = max(groups.items(), key=lambda kv: (len(kv[1]), -len(kv[0][1])))
    return axis, parts


def _value_by_splits(pf: PeriodFacts, by_member: Dict[str, Dict[Signature, float]], out: MemberValues,
                     total: Optional[float], close: Callable[[float, float, int], bool]) -> None:
    """Members with no acceptable signature: sum over one extra axis whose members split it."""
    rejected_axes = set()
    for m, sigs in by_member.items():
        if m in out.amounts or not sigs:
            continue
        found = _split_parts(sigs, out)
        if found is None:
            continue
        axis, parts = found
        if len(parts) < 2 or axis in rejected_axes:
            continue
        if not _is_split(pf, axis, out, total, close):
            rejected_axes.add(axis)
            out.notes.append(f"{local_name(axis)} is not a split of the total (its members overlap), "
                             f"so it was not summed")
            continue
        # Every part is summed: two parts with equal amounts (two countries at 150M) are
        # two amounts, and a part that repeats another would make the split overrun.
        out.amounts[m] = sum(parts.values())
        out.methods[m] = f"sum over {local_name(axis)} ({len(parts)} parts)"
        out.split_axis = axis
        out.split_valued.append(m)


def _is_split(pf: PeriodFacts, axis: str, mv: MemberValues, total: Optional[float],
              close: Callable[[float, float, int], bool]) -> bool:
    """False when the filing shows the axis overlapping: its consolidated parts overrun the total.

    MSFT tags two classifications on ProductOrServiceAxis that each add up to the total, so its
    parts sum to twice revenue (§5.3). With no consolidated parts to check, the axis is taken
    as a split and the reconciliation to the consolidated total is the check.
    """
    if total is None:
        return True
    parts = {}
    for f in pf.without_segment():
        extra = [p for p in f.signature if not mv.acceptable(frozenset([p]))]
        if len(extra) == 1 and extra[0][0] == axis:
            parts.setdefault(extra[0][1], f.value)
    if len(parts) < 2:
        return True
    return close(sum(parts.values()), total, len(parts))
