"""Concept resolution and the segment role (design §4 step 2).

"Revenue" resolves through a fixed family order: the first concept that has facts on the
segment axis and a consolidated (no-dimension) fact wins. The segment role is the
presentation role that presents the segment axis and the concept, a title containing
"segment" ranking first; its tree supplies the member hierarchy.
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

import pandas as pd

from edgar.exceptions import ValidationError
from edgar.xbrl.segments.axes import AXIS_ALIASES, SUPPORTED_ALIASES, dim_column

__all__ = ["REVENUE_FAMILY", "resolve_concept", "segment_role", "normalize_qname", "element_id",
           "suggest_views"]

REVENUE_FAMILY = (
    "us-gaap:Revenues",
    "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
    "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
    "us-gaap:RevenuesNetOfInterestExpense",
    "us-gaap:RegulatedAndUnregulatedOperatingRevenue",
    "us-gaap:PremiumsEarnedNet",
    "us-gaap:OperatingLeaseLeaseIncome",
    "us-gaap:PremiumsWrittenNet",
)
REVENUE_ALIASES = ("revenue", "revenues")

# Words that mark a concept as revenue-like, and those that mark it as not an amount.
# These classify CONCEPTS for the fallback search, never members.
_REVENUE_LIKE = re.compile(r"Revenue|Premium|Sales|LeaseIncome", re.I)
_NOT_AN_AMOUNT = re.compile(r"Percent|Ratio|PerShare|Number|Count", re.I)
_STRUCTURAL = re.compile(r"(Axis|Domain|Member|Table|LineItems|Abstract)$")


def normalize_qname(name: str) -> str:
    """'us-gaap_Revenues' or 'us-gaap:Revenues' -> 'us-gaap:Revenues'."""
    name = name.strip()
    if ":" in name:
        return name
    if "_" in name:
        return name.replace("_", ":", 1)
    return name


def element_id(qname: str) -> str:
    """Presentation-tree element id for a QName: 'us-gaap:Revenues' -> 'us-gaap_Revenues'."""
    return qname.replace(":", "_", 1)


def _qname(node_id: str) -> str:
    return node_id.replace("_", ":", 1)


def segment_roles(xbrl, axis: str) -> list:
    """Presentation trees that present the axis; titles containing 'segment' first."""
    axis_id = element_id(axis)
    roles = [t for t in xbrl.presentation_trees.values() if axis_id in t.all_nodes]
    roles.sort(key=lambda t: "segment" not in (t.definition or "").lower())
    return roles


def segment_role(xbrl, axis: str, concept: str):
    """The role whose tree gives the member hierarchy for this concept, or None."""
    roles = segment_roles(xbrl, axis)
    cid = element_id(concept)
    for t in roles:
        if cid in t.all_nodes:
            return t
    return roles[0] if roles else None


def _has_segment_and_consolidated(facts: pd.DataFrame, concept: str, segment_col: str,
                                  ndims: pd.Series) -> bool:
    rows = facts.concept == concept
    if not rows.any():
        return False
    return bool((rows & facts[segment_col].notna()).any() and (rows & (ndims == 0)).any())


def resolve_concept(facts: pd.DataFrame, concept: str, segment_col: str, ndims: pd.Series,
                    xbrl=None, axis: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """Resolve the user's concept to a QName present in the facts.

    Returns (qname, note). `note` says how an alias was resolved, for the result's warnings.
    qname is None when 'Revenue' matches no concept tagged by segment.
    A QName that is simply absent is returned unchanged; the caller raises
    SegmentDataNotFoundError with the filing's name, which is the more useful error.
    """
    if not isinstance(concept, str) or not concept.strip():
        raise ValidationError("concept must be a QName such as 'us-gaap:Revenues', or 'Revenue'.",
                              parameter="concept", invalid_value=concept,
                              suggestions=["Revenue", "us-gaap:Revenues"])
    name = concept.strip()
    if name.lower() in REVENUE_ALIASES:
        if segment_col in facts:
            for candidate in REVENUE_FAMILY:
                if _has_segment_and_consolidated(facts, candidate, segment_col, ndims):
                    return candidate, None
            for candidate in _revenue_like_in_roles(xbrl, axis):
                if _has_segment_and_consolidated(facts, candidate, segment_col, ndims):
                    return candidate, (f"'{name}' resolved to {candidate}: no standard revenue "
                                       f"concept is tagged by segment")
        return None, None  # the caller raises SegmentDataNotFoundError naming the filing
    qname = normalize_qname(name)
    if ":" not in qname:
        # A bare local name: accept it when exactly one concept in the filing has it.
        matches = sorted({c for c in facts.concept.unique() if c.split(":", 1)[-1] == qname})
        if len(matches) == 1:
            return matches[0], None
        raise ValidationError(
            f"Concept {name!r} is ambiguous or unknown; pass a QName such as 'us-gaap:{name}'.",
            parameter="concept", invalid_value=concept, suggestions=matches[:5] or ["Revenue"])
    return qname, None


def suggest_views(xbrl, facts: pd.DataFrame, concept: str, failed_axis: str,
                  call: Optional[str] = None) -> List[str]:
    """What to try when `concept` cannot be broken down by `failed_axis`, for an error.

    Names only views that `by=` answers for this filing. A filing tags facts on many axes a
    breakdown does not cover, and can tag revenue on one that is covered without a
    consolidated total to check it against (UNH by product); suggesting either would lead
    straight to another error.

    `call` names the method that takes `by=` when the failing call does not, so the
    suggestion reads as code to run: ``call="Financials.breakdown"`` gives
    "Financials.breakdown('Revenue', by='geography')".
    """
    if facts.empty:
        return []
    dims = [c for c in facts.columns if c.startswith("dim_")]
    ndims = facts[dims].notna().sum(axis=1) if dims else pd.Series(0, index=facts.index)
    found = []
    for alias in SUPPORTED_ALIASES:
        axis, column = AXIS_ALIASES[alias], dim_column(AXIS_ALIASES[alias])
        if axis == failed_axis or column not in facts:
            continue
        qname, _ = resolve_concept(facts, concept, column, ndims, xbrl=xbrl, axis=axis)
        rows = (facts.concept == qname) & facts.numeric_value.notna() & facts[column].notna()
        if qname is not None and rows.any():
            found.append(f"by={alias!r}")
    if not found:
        return []
    if call:
        return [f"{call}({concept!r}, {view})" for view in found]
    return [f"{concept} facts exist for {' and '.join(found)}"]


def _revenue_like_in_roles(xbrl, axis: Optional[str]) -> List[str]:
    if xbrl is None or axis is None:
        return []
    out: List[str] = []
    for t in segment_roles(xbrl, axis):
        for node_id in t.all_nodes:
            if _STRUCTURAL.search(node_id):
                continue
            q = _qname(node_id)
            local = q.split(":", 1)[-1]
            if _REVENUE_LIKE.search(local) and not _NOT_AN_AMOUNT.search(local) and q not in out:
                out.append(q)
    return out
