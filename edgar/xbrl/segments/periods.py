"""Reporting periods for a breakdown (design §8).

A period is a reporting period when it ends on or before the document period end and the
consolidated statement has a fact for it. Durations are grouped by length relative to each
other (annual, year-to-date, quarter), never by fixed day windows, because 52/53-week
calendars make a quarter anywhere from 83 to 98 days.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

__all__ = ["ReportingPeriod", "reporting_periods", "document_context"]

# Two durations belong to the same group when the longer is at most this much longer
# than the shorter. A quarter (~91 days) and a half-year (~182) are 2x apart; a 52-week
# and a 53-week year differ by 2%. Any ratio between those works; this one is the middle.
_SAME_GROUP_RATIO = 1.25


@dataclass(frozen=True)
class ReportingPeriod:
    key: str                  # 'duration_2025-01-01_2025-12-31' or 'instant_2025-12-31'
    column: str               # the DataFrame column: the end date, '2025-12-31'
    label: str                # 'FY2025', 'Q3 FY2026', 'YTD FY2026' or the end date
    start: Optional[str]
    end: str
    kind: str                 # 'annual', 'quarter', 'ytd', 'duration' or 'instant'


@dataclass(frozen=True)
class DocumentContext:
    end: Optional[date]
    fiscal_year: Optional[int]
    fiscal_period: Optional[str]      # 'FY', 'Q1'..'Q4'
    document_type: Optional[str]
    entity_name: Optional[str]

    @property
    def is_annual(self) -> bool:
        if self.fiscal_period:
            return self.fiscal_period == "FY"
        # No DocumentFiscalPeriodFocus: fall back on the form, so a 10-Q stays quarterly.
        return "10-Q" not in (self.document_type or "").upper()

    def describe(self) -> str:
        parts = [self.entity_name or "this filing"]
        if self.document_type:
            parts.append(self.document_type)
        if self.end:
            parts.append(f"for the period ended {self.end.isoformat()}")
        return " ".join(parts)


def _as_date(value) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return pd.Timestamp(str(value)).date()
    except (ValueError, TypeError):
        return None


def document_context(xbrl) -> DocumentContext:
    info = getattr(xbrl, "entity_info", None) or {}
    end = _as_date(info.get("document_period_end_date")) or _as_date(info.get("reporting_end_date"))
    try:
        fiscal_year = int(info.get("fiscal_year")) if info.get("fiscal_year") else None
    except (TypeError, ValueError):
        fiscal_year = None
    return DocumentContext(end=end, fiscal_year=fiscal_year,
                           fiscal_period=(info.get("fiscal_period") or None),
                           document_type=info.get("document_type"),
                           entity_name=info.get("entity_name") or getattr(xbrl, "entity_name", None))


def _group_durations(days: Sequence[int]) -> List[List[int]]:
    groups: List[List[int]] = []
    for d in sorted(set(days)):
        if groups and d <= groups[-1][0] * _SAME_GROUP_RATIO:
            groups[-1].append(d)
        else:
            groups.append([d])
    return groups


def _fiscal_year(doc: DocumentContext, end: date) -> Optional[int]:
    if doc.fiscal_year is None or doc.end is None:
        return None
    return doc.fiscal_year - round((doc.end - end).days / 365.25)


def _label(doc: DocumentContext, kind: str, end: date, column: str) -> str:
    fy = _fiscal_year(doc, end)
    if fy is None:
        return column
    if kind == "annual":
        return f"FY{fy}"
    if kind == "quarter" and doc.fiscal_period and doc.fiscal_period.startswith("Q"):
        return f"{doc.fiscal_period} FY{fy}"
    if kind == "ytd":
        return f"YTD FY{fy}"
    return column


def reporting_periods(concept_facts: pd.DataFrame, consolidated: pd.DataFrame,
                      segment_facts: pd.DataFrame, doc: DocumentContext) -> Dict[str, List[ReportingPeriod]]:
    """Every reporting period for a concept, grouped by kind.

    Returns {'default': [...], 'ytd': [...], 'all': [...]}, newest first. 'default' is the
    annual group for a 10-K and the quarter group for a 10-Q; 'ytd' is the year-to-date
    group of a 10-Q: the longest group with a period ending on the document period end. A Q1
    10-Q's year to date is its quarter. Column names are unique: a period whose end date is
    already a column of the same kind (two annual durations ending on the same day) is named by
    its key; a 10-Q's quarter and year to date share an end date but never a selection.

    The period set comes from the consolidated (no-dimension) facts, which also supply the
    reconciliation target. A concept with no consolidated fact falls back to the periods for
    which at least half of the segment members have a value.
    """
    result: Dict[str, List[ReportingPeriod]] = {"default": [], "ytd": [], "all": []}
    frame = _candidate_periods(consolidated, segment_facts)
    if frame is None:
        return result
    durations, instants = _period_dates(frame, segment_facts, doc)
    columns: Dict[str, set] = {}   # column names used per selection

    def name(bucket: str, key: str, end: str, label: str) -> Tuple[str, str]:
        used = columns.setdefault(bucket, set())
        if end in used:
            return key, key
        used.add(end)
        return end, label

    if durations:
        kinds, default_kind, ytd_kind = _duration_kinds(
            _group_durations([(e - s).days for s, e in durations]), durations, doc)
        for s, e in sorted(set(durations), key=lambda p: (p[1], p[0]), reverse=True):
            kind = kinds[(e - s).days]
            key = f"duration_{s.isoformat()}_{e.isoformat()}"
            column, label = name(kind, key, e.isoformat(), _label(doc, kind, e, e.isoformat()))
            period = ReportingPeriod(key=key, column=column, label=label, start=s.isoformat(),
                                     end=e.isoformat(), kind=kind)
            result["all"].append(period)
            if kind == default_kind:
                result["default"].append(period)
            elif ytd_kind and kind == ytd_kind:
                result["ytd"].append(period)
        if not doc.is_annual and not result["ytd"] and doc.fiscal_period == "Q1":
            result["ytd"] = list(result["default"])
    for e in sorted(set(instants), reverse=True):
        key = f"instant_{e.isoformat()}"
        column, label = name("annual" if doc.is_annual else "quarter", key, e.isoformat(), e.isoformat())
        period = ReportingPeriod(key=key, column=column, label=label,
                                 start=None, end=e.isoformat(), kind="instant")
        result["all"].append(period)
        result["default"].append(period)
    return result


def _candidate_periods(consolidated: pd.DataFrame,
                       segment_facts: pd.DataFrame) -> Optional[pd.DataFrame]:
    """Distinct periods of the consolidated facts, or, without any, the periods for which at
    least half of the segment members have a value. None when there are none."""
    source = consolidated if len(consolidated) else segment_facts
    if source.empty:
        return None
    frame = source[["period_type", "period_start", "period_end", "period_instant"]].drop_duplicates()
    if len(consolidated):
        return frame
    # A duration has no instant and an instant no start. The keys are compared as tuples,
    # and NaN only equals itself as the same object: under pandas 2 the groupby index and
    # an object column hold different NaN objects, so no period matched. Blanks compare.
    keys = ["period_start", "period_end", "period_instant"]
    blank_keys = segment_facts[keys].fillna("")
    counts = segment_facts["_segment_member"].groupby(
        [blank_keys[k] for k in keys]).nunique()
    if counts.empty:
        return None
    threshold = max(1, counts.max() / 2)
    keep = set(counts[counts >= threshold].index)
    blank = frame[keys].fillna("")
    return frame[[key in keep for key in
                  zip(blank.period_start, blank.period_end, blank.period_instant, strict=True)]]


def _str_or_empty(value) -> str:
    return value if isinstance(value, str) else ""


def _period_dates(frame: pd.DataFrame, segment_facts: pd.DataFrame, doc: DocumentContext):
    """(durations as (start, end), instants) that carry segment facts and end by the document
    period end."""
    # Only periods that also carry segment facts can have a column.
    seg_keys = set(zip(segment_facts.period_start.fillna(""), segment_facts.period_end.fillna(""),
                       segment_facts.period_instant.fillna(""), strict=True))
    durations, instants = [], []
    for row in frame.itertuples(index=False):
        if (_str_or_empty(row.period_start), _str_or_empty(row.period_end),
                _str_or_empty(row.period_instant)) not in seg_keys:
            continue
        if row.period_type == "instant" or _str_or_empty(row.period_instant):
            end = _as_date(row.period_instant)
            if end and (doc.end is None or end <= doc.end):
                instants.append(end)
        else:
            start, end = _as_date(row.period_start), _as_date(row.period_end)
            if start and end and (doc.end is None or end <= doc.end):
                durations.append((start, end))
    return durations, instants


def _duration_kinds(groups, durations, doc: DocumentContext):
    """(kind per duration in days, the default kind, the year-to-date kind or None).

    Groups are ordered shortest first. A 10-K's longest group is annual. A 10-Q's shortest is
    the quarter, and its year to date is the longest other group with a period ending on the
    document period end, so a recast prior fiscal year is never taken for it.
    """
    last = len(groups) - 1
    if doc.is_annual:
        kinds = {d: ("annual" if gi == last else "duration") for gi, g in enumerate(groups) for d in g}
        return kinds, "annual", None
    ends_on_doc = {(e - s).days for s, e in durations if doc.end is not None and e == doc.end}
    ytd_group = next((gi for gi in range(last, 0, -1)
                      if doc.end is None or ends_on_doc.intersection(groups[gi])), None)
    kinds = {}
    for gi, g in enumerate(groups):
        kind = "quarter" if gi == 0 else ("ytd" if gi == ytd_group else "duration")
        kinds.update({d: kind for d in g})
    return kinds, "quarter", "ytd"
