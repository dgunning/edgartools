"""Member hierarchy (design §4 step 4).

Parent/child comes only from the segment role's presentation tree (UNH: TotalOptum above
OptumHealth, OptumInsight and OptumRx) and from facts that carry both the segment axis and
SubsegmentsAxis (JNJ). Nesting is never inferred from values or names (§5.4): a top-level
member that merely equals the sum of others is a subtotal and is left out, not made a parent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
from typing import Callable, Dict, List, Optional

from edgar.xbrl.segments.axes import SEGMENT_AXIS, STANDARD_RECONCILING_MEMBERS
from edgar.xbrl.segments.discovery import element_id
from edgar.xbrl.segments.values import MemberValues

__all__ = ["member_tree", "TopLevel", "classify_tops"]

# Bounds for the value-based subtotal test; the search is combinatorial.
_MAX_SUBTOTAL_PARTS = 6
_MAX_SUBTOTAL_CANDIDATES = 12


def _qname(node_id: str) -> str:
    return node_id.replace("_", ":", 1)


# Members of the ISO country and US state taxonomies are named by code ('country_US', 'stpr_CA'),
# not '...Member'; geography axes use them for most of their members. The segment axis keeps
# its original rule, so its trees are unchanged.
_CODE_PREFIXES = ("country_", "stpr_", "currency_")


def _is_member(node_id: str, codes: bool = True) -> bool:
    return node_id.endswith("Member") or (codes and node_id.startswith(_CODE_PREFIXES))


def member_tree(role, axis: str = SEGMENT_AXIS) -> Dict[str, Optional[str]]:
    """{member QName: parent member QName or None} under `axis`, in presentation order.

    Domain nodes are passed through: their member children become top level.
    """
    tree: Dict[str, Optional[str]] = {}
    if role is None:
        return tree
    axis_id = element_id(axis)
    codes = axis != SEGMENT_AXIS
    if axis_id not in role.all_nodes:
        return tree

    def walk(node_id: str, parent: Optional[str], depth: int) -> None:
        if depth > 50:
            return
        node = role.all_nodes.get(node_id)
        if node is None:
            return
        for child in node.children:
            if _is_member(child, codes):
                q = _qname(child)
                tree.setdefault(q, parent)
                walk(child, q, depth + 1)
            else:
                walk(child, parent, depth + 1)

    walk(axis_id, None, 0)
    return tree


@dataclass
class TopLevel:
    """The classified top level of one period."""
    segments: List[str] = field(default_factory=list)           # top-level reportable rows
    children: Dict[str, List[str]] = field(default_factory=dict)  # tree children with values
    reconciling: Dict[str, float] = field(default_factory=dict)  # standard members on the axis
    aliases: Dict[str, str] = field(default_factory=dict)        # alias -> the member it repeats
    subtotals: Dict[str, List[str]] = field(default_factory=dict)  # dropped value subtotal -> parts
    split_only: List[str] = field(default_factory=list)          # dropped: only a split sum


def classify_tops(tree: Dict[str, Optional[str]], mv: MemberValues, order: List[str],
                  close: Callable[[float, float, int], bool],
                  total: Optional[float] = None) -> TopLevel:
    """Classify the valued members of one period: segments, children, reconciling members,
    and the tops left out (aliases, value subtotals, split-only aggregates).

    An alias or subtotal is found by value alone, so with a consolidated `total` it is left
    out only when that does not move the segment sum away from the total; otherwise it is a
    real segment whose amount happens to match.
    """
    vals = mv.amounts
    out = TopLevel()

    def valued_parent(m: str) -> Optional[str]:
        p = tree.get(m)
        while p is not None and p not in vals:
            p = tree.get(p)
        return p

    # Members under a standard reconciling member (detail of "all other") are not rows.
    valued = [m for m in order if m in vals]
    parents = {m: valued_parent(m) for m in valued}
    for m in valued:
        p = parents[m]
        if p is not None and p not in STANDARD_RECONCILING_MEMBERS:
            out.children.setdefault(p, []).append(m)
    tops = [m for m in valued if parents[m] is None]
    has_kids = {m for m in tops if out.children.get(m) or mv.subsegments.get(m)}

    for m in tops:
        if m in STANDARD_RECONCILING_MEMBERS:
            out.reconciling[m] = vals[m]
    plain = [m for m in tops if m not in out.reconciling]

    # A member valued only by summing a split, beside directly tagged segments, is an
    # aggregate of some other cut (SO: ReportableSegment summed over legal entities).
    direct = [m for m in plain if m not in mv.split_valued]
    if direct:
        out.split_only = [m for m in plain if m in mv.split_valued]
        plain = direct

    kept = _drop_aliases(plain, has_kids, vals, out.aliases)
    out.segments = _drop_subtotals(kept, has_kids, vals, close, out.subtotals)
    if total is not None:
        _restore_coincidences(out, plain, vals, total)
    return out


def _restore_coincidences(out: TopLevel, plain: List[str], vals: Dict[str, float],
                          total: float) -> None:
    """Put back a dropped alias or subtotal when adding it brings the segment sum closer to
    the consolidated total: its amount matched another's by coincidence."""
    segment_sum = sum(vals[m] for m in out.segments)
    restored = []
    for m in plain:
        if m not in out.aliases and m not in out.subtotals:
            continue
        if abs(segment_sum + vals[m] - total) < abs(segment_sum - total):
            segment_sum += vals[m]
            restored.append(m)
            out.aliases.pop(m, None)
            out.subtotals.pop(m, None)
    if restored:
        keep = set(out.segments) | set(restored)
        out.segments = [m for m in plain if m in keep]


def _drop_aliases(plain: List[str], has_kids: set, vals: Dict[str, float],
                  aliases: Dict[str, str]) -> List[str]:
    """Drop a childless top with the same non-zero value as a parent or an earlier top,
    recording it in `aliases`; return the tops kept."""
    kept: List[str] = []
    for m in plain:
        if m not in has_kids and vals[m] != 0:
            twin = next((o for o in plain if o != m and vals[o] == vals[m]
                         and (o in has_kids or (o in kept))), None)
            if twin is not None:
                aliases[m] = twin
                continue
        kept.append(m)
    return kept


def _drop_subtotals(kept: List[str], has_kids: set, vals: Dict[str, float],
                    close: Callable[[float, float, int], bool],
                    subtotals: Dict[str, List[str]]) -> List[str]:
    """Drop a childless top equal to the sum of two or more other tops, recording it in
    `subtotals`; return the remaining tops."""
    final: List[str] = []
    for m in kept:
        if m in has_kids:
            final.append(m)
            continue
        others = [o for o in kept if o != m and o not in subtotals][:_MAX_SUBTOTAL_CANDIDATES]
        parts = _sum_of(others, vals, vals[m], close)
        if parts:
            subtotals[m] = parts
        else:
            final.append(m)
    return final


def _sum_of(others: List[str], vals: Dict[str, float], target: float,
            close: Callable[[float, float, int], bool]) -> Optional[List[str]]:
    if target == 0:
        return None
    for k in range(2, min(len(others), _MAX_SUBTOTAL_PARTS) + 1):
        for combo in combinations(others, k):
            if close(sum(vals[o] for o in combo), target, k):
                return list(combo)
    return None
