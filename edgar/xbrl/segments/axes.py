"""Axis vocabulary for the breakdown engine: aliases, resolution and the standard members.

Every set here names XBRL QNames from the us-gaap and srt taxonomies. Nothing in this
package classifies a member by matching words in its name: a filer's "Corporate &
Investment Banking" segment is a segment, not a corporate reconciling item (design §5.1).
"""
from __future__ import annotations

import difflib
from typing import Iterable, Optional, Tuple

from edgar.exceptions import ValidationError

__all__ = [
    "SEGMENT_AXIS", "SUBSEGMENT_AXIS", "CONSOLIDATION_AXIS", "OPERATING_SEGMENTS",
    "STANDARD_RECONCILING_MEMBERS", "AXIS_ALIASES", "SUPPORTED_ALIASES",
    "dim_column", "axis_from_column", "resolve_axis", "local_name",
]

SEGMENT_AXIS = "us-gaap:StatementBusinessSegmentsAxis"
SUBSEGMENT_AXIS = "us-gaap:SubsegmentsAxis"
CONSOLIDATION_AXIS = "srt:ConsolidationItemsAxis"
OPERATING_SEGMENTS = "us-gaap:OperatingSegmentsMember"

# Members the taxonomies define for the gap between reportable segments and the
# consolidated total. Only these, and rows on the ConsolidationItems axis, may close a gap.
STANDARD_RECONCILING_MEMBERS = frozenset({
    "us-gaap:IntersegmentEliminationMember",
    "us-gaap:CorporateNonSegmentMember",
    "us-gaap:MaterialReconcilingItemsMember",
    "us-gaap:SegmentReconcilingItemsMember",
    "us-gaap:AllOtherSegmentsMember",
    "srt:ConsolidationEliminationsMember",
})

AXIS_ALIASES = {
    "segment": SEGMENT_AXIS,
    "subsegment": SUBSEGMENT_AXIS,
    "product": "srt:ProductOrServiceAxis",
    "geography": "srt:StatementGeographicalAxis",
    "customer": "srt:MajorCustomersAxis",
}

# Aliases the engine answers today. The others are reserved names for views that are
# planned but not built, and asking for one says so instead of guessing.
SUPPORTED_ALIASES = ("segment",)


def dim_column(axis: str) -> str:
    """The facts-frame column for an axis QName: 'us-gaap:XAxis' -> 'dim_us-gaap_XAxis'."""
    return "dim_" + axis.replace(":", "_", 1)


def axis_from_column(column: str) -> str:
    """Inverse of `dim_column`."""
    return column[4:].replace("_", ":", 1)


def local_name(qname: str) -> str:
    return qname.split(":", 1)[-1]


def resolve_axis(by, available_axes: Iterable[str] = ()) -> Tuple[str, str]:
    """Resolve `by=` to (axis QName, alias). Raises ValidationError for anything else.

    `available_axes` are the axis QNames present in the filing; they feed the close-match
    suggestions for a misspelt name.
    """
    if isinstance(by, (list, tuple, set)):
        raise ValidationError(
            "Two-axis cross-cuts (by=[...]) are not supported yet; pass one axis, by='segment'.",
            parameter="by", invalid_value=by, suggestions=["by='segment'"])
    if not isinstance(by, str) or not by.strip():
        raise ValidationError("by= must be an axis alias such as 'segment'.",
                              parameter="by", invalid_value=by, suggestions=["by='segment'"])
    name = by.strip()
    alias: Optional[str] = None
    if name.lower() in AXIS_ALIASES:
        alias = name.lower()
        axis = AXIS_ALIASES[alias]
    else:
        normalized = name.replace("_", ":", 1) if ":" not in name else name
        matches = {a for a in AXIS_ALIASES.values() if a.lower() == normalized.lower()}
        if matches:
            axis = matches.pop()
            alias = next(k for k, v in AXIS_ALIASES.items() if v == axis)
        else:
            candidates = list(AXIS_ALIASES) + sorted(set(available_axes))
            close = difflib.get_close_matches(name, candidates, n=3, cutoff=0.5)
            raise ValidationError(
                f"Unknown breakdown axis {by!r}. Use by='segment' or the axis QName "
                f"'{SEGMENT_AXIS}'.",
                parameter="by", invalid_value=by, suggestions=close or ["segment"])
    if alias not in SUPPORTED_ALIASES:
        raise ValidationError(
            f"by={alias!r} ({axis}) is not supported yet: this release breaks a concept down "
            f"by reportable segment only. Use by='segment'.",
            parameter="by", invalid_value=by, suggestions=["segment"])
    return axis, alias
