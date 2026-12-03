"""Reconcile segments to the consolidated fact (design §4 step 5, §5.5, §5.6).

Candidates are rows on the ConsolidationItems axis without a segment member, the standard
reconciling members on the segment axis and, when members were valued by summing a split,
the per-segment ConsolidationItems rows summed. Nothing else can close a gap: a segment whose
name contains "Corporate" is still a segment (WFC, §5.1).

The tolerance is half a rounding unit per term, the unit read from the facts' `decimals`.
A percentage would hide real gaps: 0.5% of a large filer's revenue is hundreds of millions.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Dict, List, Optional, Sequence, Tuple

from edgar.xbrl.segments.axes import CONSOLIDATION_AXIS, OPERATING_SEGMENTS, STANDARD_RECONCILING_MEMBERS
from edgar.xbrl.segments.values import MemberValues, PeriodFacts

__all__ = ["Candidate", "Tolerance", "top_candidates", "parent_candidates", "search",
           "MAX_CANDIDATES", "MAX_ROWS"]

MAX_CANDIDATES = 10
MAX_ROWS = 4


class Tolerance:
    """Rounding tolerance from the facts' `decimals`: half a unit per summed term."""

    def __init__(self, decimals: Sequence[int]):
        # decimals=-6 means rounded to millions; INF (exact) facts carry no rounding.
        self.unit = 10.0 ** (-min(decimals)) if decimals else 0.0

    def __call__(self, a: float, b: float, n_terms: int) -> bool:
        return abs(a - b) <= self.allowed(n_terms)

    def allowed(self, n_terms: int) -> float:
        # n summed terms plus the target's own rounding; a hair of float slack for exact data.
        return 0.5 * self.unit * (max(n_terms, 1) + 1) + 1e-6 * max(1.0, self.unit)


@dataclass(frozen=True)
class Candidate:
    key: str            # unique within a period: 'CI:<member>', 'SEG:<member>', 'SPLIT:<member>'
    member: str         # the QName shown in the `member` column
    value: float
    source: str         # 'consolidation item', 'segment axis', 'per-segment consolidation items'

    @property
    def standard(self) -> bool:
        return self.member in STANDARD_RECONCILING_MEMBERS


def _consolidation_member(sig, mv: MemberValues) -> Optional[str]:
    """The ConsolidationItems member of a signature whose other pairs are all acceptable."""
    ci = dict(sig).get(CONSOLIDATION_AXIS)
    if ci is None or ci == OPERATING_SEGMENTS:
        return None
    rest = frozenset(p for p in sig if p[0] != CONSOLIDATION_AXIS)
    return ci if mv.acceptable(rest) else None


def top_candidates(pf: PeriodFacts, mv: MemberValues, segment_axis_reconciling: Dict[str, float]
                   ) -> List[Candidate]:
    out: Dict[str, Candidate] = {}
    for f in pf.without_segment():
        ci = _consolidation_member(f.signature, mv)
        if ci is not None:
            out.setdefault(f"CI:{ci}", Candidate(f"CI:{ci}", ci, f.value, "consolidation item"))
    for m, v in segment_axis_reconciling.items():
        twin = out.get(f"CI:{m}")
        if twin is not None and twin.value == v:
            continue  # the same amount tagged on both axes
        out[f"SEG:{m}"] = Candidate(f"SEG:{m}", m, v, "segment axis")
    if mv.split_axis:
        # XOM: eliminations exist only per segment x geography; sum them per member.
        sums: Dict[str, float] = {}
        for f in pf.segment_facts():
            sig = dict(f.signature)
            ci = sig.get(CONSOLIDATION_AXIS)
            if ci is None or ci == OPERATING_SEGMENTS or f"CI:{ci}" in out:
                continue
            rest = frozenset(p for p in f.signature if p[0] not in (CONSOLIDATION_AXIS, mv.split_axis))
            if mv.split_axis in sig and mv.acceptable(rest):
                sums[ci] = sums.get(ci, 0.0) + f.value
        for ci, v in sums.items():
            out[f"SPLIT:{ci}"] = Candidate(f"SPLIT:{ci}", ci, v, "per-segment consolidation items")
    return [c for c in out.values() if c.value != 0]


def parent_candidates(pf: PeriodFacts, mv: MemberValues, parent: str) -> List[Candidate]:
    """ConsolidationItems rows scoped to one parent member (SO: eliminations inside a group)."""
    out: Dict[str, Candidate] = {}
    for f in pf.segment_facts():
        if f.segment != parent:
            continue
        ci = _consolidation_member(f.signature, mv)
        if ci is not None and f.value != 0:
            out.setdefault(f"CI:{parent}:{ci}", Candidate(f"CI:{parent}:{ci}", ci, f.value,
                                                          "consolidation item"))
    return list(out.values())


def search(base: float, n_base: int, target: float, candidates: List[Candidate],
           close: Tolerance) -> Tuple[Optional[List[Candidate]], float]:
    """Pick reconciling rows that close base -> target.

    When base already ties to target within tolerance, no rows are added. Otherwise searches
    subsets of at most MAX_ROWS of the first MAX_CANDIDATES candidates (standard members
    first) for the minimum residual, then the fewest rows. Returns (rows, residual); rows is
    None when no subset closes the gap within tolerance. The residual is always target less
    what was summed (base plus the rows), the sign of an 'unexplained' row.
    """
    if close(base, target, n_base):
        return [], target - base
    ordered = sorted(candidates, key=lambda c: (not c.standard, c.key))[:MAX_CANDIDATES]
    best: Tuple[float, int, Tuple[Candidate, ...]] = (abs(base - target), 0, ())
    for k in range(1, min(len(ordered), MAX_ROWS) + 1):
        for combo in combinations(ordered, k):
            r = abs(base + sum(c.value for c in combo) - target)
            if (r, k) < best[:2]:
                best = (r, k, combo)
    rows = list(best[2])
    if close(base + sum(c.value for c in rows), target, n_base + len(rows)):
        return rows, target - (base + sum(c.value for c in rows))
    return None, target - base
