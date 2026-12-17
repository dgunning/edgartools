"""The segment note as one object: revenue, profit and assets by segment (design §2, front door A).

    seg = segments(xbrl)
    seg.revenue            # Breakdown of segment revenue
    seg.profit             # Breakdown of the primary segment profit measure
    seg.profit_measures    # every profit-like measure tagged by segment
    seg.assets             # Breakdown of segment total assets
    seg.views              # axes the filing tags revenue on: ['segment', 'geography', ...]
"""
from __future__ import annotations

import copy
import dataclasses
from typing import Dict, List, Optional, Tuple, Union

import pandas as pd

from edgar.exceptions import SegmentDataNotFoundError
from edgar.xbrl.segments.axes import AXIS_ALIASES, CONSOLIDATION_AXIS, SEGMENT_AXIS, axis_from_column, dim_column
from edgar.xbrl.segments.discovery import REVENUE_FAMILY, resolve_concept, suggest_views
from edgar.xbrl.segments.models import Breakdown
from edgar.xbrl.segments.profit import ProfitChoice, ProfitMeasure, choose_primary, profit_measures

__all__ = ["SegmentReport", "segments"]

ASSETS = "us-gaap:Assets"
_ALIAS_OF = {axis: alias for alias, axis in AXIS_ALIASES.items()}


def segments(xbrl, *, filing: Optional[str] = None) -> "SegmentReport":
    """The segment note of one filing.

    Raises:
        SegmentDataNotFoundError: the filing tags neither a revenue concept (with a
            consolidated total) nor a profit-like concept on the segment axis.
    """
    from edgar.xbrl.segments import _Labels
    from edgar.xbrl.segments.periods import document_context

    filing_name = filing or document_context(xbrl).describe()
    frame = xbrl.facts.query().with_dimensions().to_dataframe()
    seg_col = dim_column(SEGMENT_AXIS)
    revenue, revenue_on_axis = _revenue_concept(xbrl, frame)
    views = _views(frame, revenue)
    if frame.empty or seg_col not in frame or not frame[seg_col].notna().any():
        raise SegmentDataNotFoundError(filing=filing_name, views=views,
                                       suggestions=suggest_views(xbrl, frame, "Revenue", SEGMENT_AXIS, call="Financials.breakdown"),
                                       reason=f"no fact is tagged on the segment axis ({SEGMENT_AXIS})")
    labels = _Labels(xbrl, frame)
    measures = profit_measures(xbrl, frame, seg_col, SEGMENT_AXIS, labels.concept)
    if not revenue_on_axis and not measures:
        tagged = sorted(set(frame.loc[frame[seg_col].notna(), "concept"]))
        raise SegmentDataNotFoundError(
            filing=filing_name, views=views,
            suggestions=suggest_views(xbrl, frame, "Revenue", SEGMENT_AXIS, call="Financials.breakdown"),
            reason=f"no revenue or profit measure is tagged on the segment axis ({SEGMENT_AXIS}); "
                   f"it carries only {', '.join(tagged[:5])}{' ...' if len(tagged) > 5 else ''}")
    return SegmentReport(xbrl, filing_name, measures, views=views, has_assets=_on_axis(frame, ASSETS, seg_col))


def _on_axis(frame: pd.DataFrame, concept: str, seg_col: str) -> bool:
    return bool(((frame.concept == concept) & frame[seg_col].notna()).any())


def _revenue_concept(xbrl, frame: pd.DataFrame) -> Tuple[Optional[str], bool]:
    """(the concept `breakdown('Revenue')` resolves to, True), else (the first revenue-family
    concept the filing tags, False), which still names the views."""
    if frame.empty:
        return None, False
    dim_cols = [c for c in frame.columns if c.startswith("dim_")]
    ndims = frame[dim_cols].notna().sum(axis=1) if dim_cols else pd.Series(0, index=frame.index)
    qname, _ = resolve_concept(frame, "Revenue", dim_column(SEGMENT_AXIS), ndims, xbrl=xbrl, axis=SEGMENT_AXIS)
    if qname is not None:
        return qname, True
    present = set(frame.concept)
    return next((c for c in REVENUE_FAMILY if c in present), None), False


def _views(frame: pd.DataFrame, concept: Optional[str]) -> List[str]:
    """Axes the concept has facts on, as aliases where there is one ('segment', 'geography'),
    else as QNames; ConsolidationItems is how totals are tagged, not a view."""
    if concept is None or frame.empty:
        return []
    facts = frame[frame.concept == concept]
    axes = [axis_from_column(c) for c in facts.columns if c.startswith("dim_") and facts[c].notna().any()]
    axes = [a for a in axes if a != CONSOLIDATION_AXIS]
    named = [alias for alias, axis in AXIS_ALIASES.items() if axis in axes]
    return named + sorted(a for a in axes if a not in _ALIAS_OF)


class SegmentReport:
    """Revenue, profit and assets by reportable segment for one filing.

    Every breakdown is computed on first use and kept. `profit` is the filer's primary segment
    profit measure as far as XBRL shows it: nothing in XBRL marks the measure the chief
    operating decision maker uses, so `profit_choice` records the rule that picked it and the
    alternatives, and the profit breakdown's warnings repeat them.
    """

    def __init__(self, xbrl, filing: str, measures: Tuple[ProfitMeasure, ...], views: List[str],
                 has_assets: bool):
        self._xbrl = xbrl
        self.filing = filing
        self._measures = measures
        self._choice = choose_primary(measures)
        self._views = list(views)
        self._has_assets = has_assets
        # A breakdown, or the SegmentDataNotFoundError it raised. A copy is raised each time,
        # so the cached exception never accumulates traceback frames.
        self._cache: Dict[str, Union[Breakdown, SegmentDataNotFoundError]] = {}

    # -- breakdowns -------------------------------------------------------------
    def breakdown(self, concept: Union[str, ProfitMeasure], period: Optional[str] = None) -> Breakdown:
        """Any concept by segment, e.g. one of `profit_measures` or 'us-gaap:Revenues'."""
        from edgar.xbrl.segments import breakdown as _breakdown
        qname = concept.concept if isinstance(concept, ProfitMeasure) else concept
        key = f"{qname}|{period}"
        if key not in self._cache:
            try:
                self._cache[key] = _breakdown(self._xbrl, qname, by="segment", period=period, filing=self.filing)
            except SegmentDataNotFoundError as e:
                self._cache[key] = e.with_traceback(None)
        result = self._cache[key]
        if isinstance(result, SegmentDataNotFoundError):
            raise copy.copy(result)
        return result

    @property
    def revenue(self) -> Breakdown:
        """Segment revenue, the same as `Financials.breakdown('Revenue')`."""
        return self.breakdown("Revenue")

    @property
    def profit(self) -> Breakdown:
        """The primary segment profit measure by segment, reconciled where the filing allows.

        Raises SegmentDataNotFoundError when no profit-like concept is tagged by segment, or
        when the chosen measure cannot be broken down; another measure is then still
        available through `breakdown(m)` for m in `profit_measures`.
        """
        if self._choice is None:
            raise SegmentDataNotFoundError(
                filing=self.filing,
                reason="no profit-like concept (operating income, net income, pre-tax income, "
                       "a company-specific measure) is tagged on the segment axis for the latest period")
        if "profit" not in self._cache:
            bd = self.breakdown(self._choice.measure.concept)
            note = f"Profit measure: {self._choice.describe()}"
            self._cache["profit"] = dataclasses.replace(bd, warnings=(note,) + tuple(bd.warnings))
        return self._cache["profit"]

    @property
    def profit_choice(self) -> Optional[ProfitChoice]:
        """How `profit` was chosen: the measure, the rule, every candidate and the alternatives."""
        return self._choice

    @property
    def profit_measures(self) -> Tuple[ProfitMeasure, ...]:
        """Every profit-like concept tagged by segment, in the filer's presentation order.
        `breakdown(measure)` gives any of them by segment."""
        return self._measures

    @property
    def assets(self) -> Breakdown:
        """Total assets (us-gaap:Assets) by segment at each balance-sheet date.

        Raises SegmentDataNotFoundError when the filing does not tag total assets by segment;
        many filers do not, because their chief operating decision maker does not review them.
        """
        if not self._has_assets:
            raise SegmentDataNotFoundError(
                filing=self.filing, views=self._views,
                suggestions=[],     # the views are revenue's; none of them gives assets
                reason=f"the filing does not tag total assets ({ASSETS}) on the segment axis")
        return self.breakdown(ASSETS)

    @property
    def has_assets(self) -> bool:
        """Whether the filing tags total assets by segment."""
        return self._has_assets

    @property
    def views(self) -> List[str]:
        """Axes the filing tags its revenue concept on: aliases where known ('segment',
        'geography', 'product', 'industry', 'customer'), else axis QNames.
        `Financials.breakdown()` answers the first four."""
        return list(self._views)

    # -- display ----------------------------------------------------------------
    def __rich__(self):
        from edgar.xbrl.segments.render import render_segment_report
        return render_segment_report(self)

    def __repr__(self) -> str:
        from edgar.richtools import repr_rich
        return repr_rich(self.__rich__())

    def __str__(self) -> str:
        profit = self._choice.measure.concept if self._choice else "none"
        return f"SegmentReport({self.filing}: profit {profit}, views {', '.join(self._views) or 'none'})"
