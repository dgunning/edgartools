"""Segment and breakdown engine: a concept broken down by reportable segment, reconciled.

    from edgar.xbrl.segments import breakdown, segments
    bd = breakdown(xbrl, "Revenue", by="segment")
    seg = segments(xbrl)          # revenue, profit, assets and views in one object

The engine is a pure function of one filing's `XBRL` object. `Financials.breakdown()` is the
user-facing wrapper. Design: edgar/xbrl/design/segments-breakdown-design.md.
"""
from __future__ import annotations

import copy
import dataclasses
import re
from typing import Dict, List, Optional, Sequence, Tuple, Union

import pandas as pd

from edgar.exceptions import SegmentDataNotFoundError, ValidationError
from edgar.xbrl.core import element_catalog_key
from edgar.xbrl.segments.axes import (
    AXIS_ALIASES,
    SEGMENT_AXIS,
    axis_from_column,
    dim_column,
    local_name,
    resolve_axis,
)
from edgar.xbrl.segments.discovery import (
    REVENUE_FAMILY,
    element_id,
    resolve_concept,
    segment_role,
    segment_roles,
    suggest_views,
)
from edgar.xbrl.segments.hierarchy import _is_member, classify_tops, member_tree
from edgar.xbrl.segments.models import Breakdown, BreakdownRow, Reconciliation, _frozen
from edgar.xbrl.segments.periods import ReportingPeriod, document_context, reporting_periods
from edgar.xbrl.segments.profit import ProfitChoice, ProfitMeasure
from edgar.xbrl.segments.reconcile import Candidate, Tolerance, parent_candidates, search, top_candidates
from edgar.xbrl.segments.report import SegmentReport, segments
from edgar.xbrl.segments.values import PeriodFacts, describe_signature, value_members

__all__ = ["breakdown", "segments", "Breakdown", "BreakdownRow", "Reconciliation", "SegmentReport",
           "ProfitMeasure", "ProfitChoice", "SegmentDataNotFoundError"]

_LABEL_ROLES = ("http://www.xbrl.org/2003/role/terseLabel",
                "http://www.xbrl.org/2003/role/label",
                "http://www.xbrl.org/2003/role/verboseLabel")


def breakdown(xbrl, concept: str = "Revenue", by="segment",
              period: Union[None, str, int, Sequence[Union[str, int]]] = None,
              *, filing: Optional[str] = None,
              targets: Optional[Dict[str, float]] = None) -> Breakdown:
    """Break a concept down along one axis for every reporting period of a filing.

    Args:
        xbrl: the filing's XBRL object.
        concept: a QName such as 'us-gaap:Revenues', 'Revenue' for the first revenue
            concept the filing tags on the axis, or a ProfitMeasure from `segments()`.
        by: 'segment', 'geography', 'product' or 'industry', or the QName of one of their
            axes, such as 'us-gaap:StatementBusinessSegmentsAxis'. For all but segment the rows are
            the members of one presentation table that add up (`Breakdown.classification`).
        period: None for every reporting period (the fiscal years of a 10-K, the quarters
            of a 10-Q); 'YTD' for a 10-Q's year-to-date periods; one period as a label
            ('FY2025'), a period key or an end date; or a list of periods, in the order to
            show them. Listed periods without segment facts are skipped with a warning.
        filing: how to name the filing in errors; defaults to the entity and period.
        targets: period key -> the amount to reconcile to when the filing has no consolidated
            fact for that period. A statement line built from member facts (DIS cost of sales:
            services plus products) passes its own values, so the breakdown is checked against
            the number on the statement instead of being left not checkable.

    Raises:
        ValidationError: unknown `by=` or `period=`.
        SegmentDataNotFoundError: the filing tags no facts for the concept on the axis.
    """
    doc = document_context(xbrl)
    filing_name = filing or doc.describe()
    frame = xbrl.facts.query().with_dimensions().to_dataframe()
    dim_cols = [c for c in frame.columns if c.startswith("dim_")]
    axis, alias = resolve_axis(by)
    seg_col = dim_column(axis)
    if frame.empty:
        raise SegmentDataNotFoundError(filing=filing_name, reason="the filing has no XBRL facts")
    ndims = frame[dim_cols].notna().sum(axis=1) if dim_cols else pd.Series(0, index=frame.index)

    concept = getattr(concept, "concept", concept)     # a ProfitMeasure from segments()
    qname, note = resolve_concept(frame, concept, seg_col, ndims, xbrl=xbrl, axis=axis)
    if qname is None:
        revenue = frame[frame.concept.isin(REVENUE_FAMILY)]
        views = sorted({axis_from_column(c) for c in dim_cols if revenue[c].notna().any()})
        raise SegmentDataNotFoundError(
            filing=filing_name, views=views, suggestions=suggest_views(xbrl, frame, concept, axis),
            reason=f"no revenue concept is tagged on the {alias} axis ({axis}) "
                   f"with a consolidated total")
    numeric = frame.numeric_value.notna()
    cf = frame[(frame.concept == qname) & numeric]
    if cf.empty:
        raise SegmentDataNotFoundError(filing=filing_name,
                                       reason=f"{qname} has no numeric facts in this filing")
    if seg_col not in cf or cf[seg_col].isna().all():
        views = sorted({axis_from_column(c) for c in dim_cols if cf[c].notna().any()})
        raise SegmentDataNotFoundError(
            filing=filing_name, views=views, suggestions=suggest_views(xbrl, frame, qname, axis),
            reason=f"{qname} is not tagged on the {alias} axis ({axis})")

    cf = cf.copy()
    cf["_ndims"] = ndims.loc[cf.index]
    cf = _one_unit(cf)
    consolidated = cf[cf._ndims == 0]
    seg_facts = cf[cf[seg_col].notna()].copy()
    seg_facts["_segment_member"] = seg_facts[seg_col]
    groups = reporting_periods(cf, consolidated, seg_facts, doc)
    selected, skipped = _select_periods(groups, period, filing_name, alias)

    labels = _Labels(xbrl, frame)
    used_dims = [c for c in dim_cols if cf[c].notna().any()]
    run, classification = _classified_run(xbrl, axis, qname, cf, seg_col, selected, used_dims,
                                          labels, note, targets or {})
    per_period, reconciliation, basis, warnings = run.per_period, run.reconciliation, run.basis, run.warnings
    if skipped:
        warnings = list(warnings) + [(None, f"No {alias} facts for {', '.join(skipped)}; not shown")]

    if not per_period:
        raise SegmentDataNotFoundError(filing=filing_name,
                                       reason=f"no reporting period has comparable values by "
                                              f"{alias} for {qname}")
    rows = _merge_rows(per_period)
    columns = tuple(p.column for p, _ in per_period)
    return Breakdown(
        concept=qname,
        concept_label=labels.concept(qname),
        axis=axis,
        by=alias,
        rows=tuple(rows),
        periods=columns,
        period_labels=_frozen({p.column: p.label for p, _ in per_period}),
        period_keys=_frozen({p.column: p.key for p, _ in per_period}),
        basis=_frozen(basis),
        reconciliation=_frozen(reconciliation),
        warnings=_group_warnings(warnings, [p.label for p, _ in per_period]),
        entity_name=doc.entity_name,
        document=filing_name,
        classification=classification,
    )


def _classified_run(xbrl, axis, qname, cf, seg_col, selected, used_dims, labels, note,
                    targets) -> Tuple["_Run", Optional[str]]:
    """Run every period on the members of one classification; (run, its table's title).

    The segment axis holds one classification, the reportable segments, with the hierarchy
    from the segment role. Other axes often hold several: MSFT's ProductOrServiceAxis carries
    product versus service on the income statement and ten product lines in a disclosure, each
    adding up to revenue, so summing every member double counts (section 5.3). Choosing
    members by value would classify by coincidence, so each presentation role that shows the
    axis and the concept is taken as one classification, made of the members it presents.
    The first whose members reconcile in the latest period, preferring the finest, is used,
    and the others that reconcile are named in a warning. When no table reconciles, every
    member tagged is used, as for the segment axis.
    """
    def run_on(tree, facts, role=None):
        members = dict.fromkeys(facts[seg_col].dropna())
        order = list(tree) + [m for m in members if m not in tree]
        shown = labels.in_table(role) if role is not None else labels
        return _consistent_run(selected, facts, used_dims, order, tree, shown, note, targets, axis=axis)

    if axis == SEGMENT_AXIS:
        return run_on(member_tree(segment_role(xbrl, axis, qname), axis), cf), None
    cid = element_id(qname)
    tried = []          # (title, member set, run)
    for role in segment_roles(xbrl, axis):
        tree = member_tree(role, axis) if cid in role.all_nodes else {}
        facts = cf[cf[seg_col].isna() | cf[seg_col].isin(list(tree))]
        if tree and facts[seg_col].notna().any():
            tried.append((_table_title(role), frozenset(tree), run_on(tree, facts, role)))
    tried.append((None, None, run_on({}, cf)))     # every member tagged on the axis

    # Every candidate is judged on the same column, the latest period asked for: a table
    # tagged only for earlier years (a classification since replaced) must not win and drop
    # the latest column. A table is preferred over every member only when it reconciles.
    latest = selected[0].column if selected else None

    def score(index):
        title, _members, run = tried[index]
        rows = next((r for p, r in run.per_period if p.column == latest), None)
        if rows is None:
            return (False, False, 0, -index)
        ok = run.reconciliation[latest].ok
        # A table when it reconciles; otherwise every member, as for the segment axis.
        return (ok, (title is not None) == ok, sum(1 for row in rows if row["role"] == "segment"), -index)

    best = max(range(len(tried)), key=score)
    title, members, run = tried[best]
    others = [t for i, (t, m, _r) in enumerate(tried)
              if i != best and t is not None and t != title and m != members and score(i)[0]]
    if title is not None and others:
        shown = "; ".join(dict.fromkeys(others[:_MAX_OTHER_TABLES]))
        run.warnings.append((None, f"other tables also break it down by {_ALIAS_OF_AXIS.get(axis, axis)} "
                                   f"and add up: {shown}"))
    return run, title


_MAX_OTHER_TABLES = 3
_ALIAS_OF_AXIS = {axis: alias for alias, axis in AXIS_ALIASES.items()}
_ROLE_PREFIX = re.compile(r"^\s*\d+\s*-\s*(?:Disclosure|Statement|Schedule|Document)\s*-\s*", re.I)
_ROLE_SUFFIX = re.compile(r"\s*\((?:Details?|Tables?|Narrative)\)\s*$", re.I)


def _table_title(role) -> str:
    """'9955576 - Disclosure - Segment Information - Disaggregation of Revenue (Details)' ->
    'Segment Information - Disaggregation of Revenue'."""
    title = (role.definition or "").strip()
    return _ROLE_SUFFIX.sub("", _ROLE_PREFIX.sub("", title)) or title


class _Run:
    """The rows, reconciliations and warnings of every selected period, and which members
    were shown with their parts (nested) or without them (flat)."""

    def __init__(self, note):
        self.per_period: List[Tuple[ReportingPeriod, list]] = []
        self.reconciliation: Dict[str, Reconciliation] = {}
        self.basis: Dict[str, str] = {}
        self.warnings: List[Tuple[Optional[str], str]] = [(None, note)] if note else []
        self.flat: set = set()
        self.nested: set = set()


def _consistent_run(selected, cf, used_dims, order, tree, labels, note, targets=None,
                    axis: str = SEGMENT_AXIS) -> _Run:
    """Run every period. A member shown with its parts in one period and flat in another
    would get one role for two shapes, so it is then shown flat in every period."""
    run = _run_periods(selected, cf, used_dims, order, tree, labels, note, targets, frozenset(), axis)
    if run.flat & run.nested:
        run = _run_periods(selected, cf, used_dims, order, tree, labels, note, targets,
                           frozenset(run.flat), axis)
    return run


def _run_periods(selected, cf, used_dims, order, tree, labels, note, targets, flat,
                 axis: str = SEGMENT_AXIS) -> _Run:
    run = _Run(note)
    for p in selected:
        pf = PeriodFacts(_period_rows(cf, p), used_dims, axis)
        cons = pf.consolidated()
        total = cons.value if cons is not None else None
        if total is None and (targets or {}).get(p.key) is not None:
            total = float(targets[p.key])
            run.warnings.append((p.label, "no consolidated fact; reconciled to the statement line's value"))
        tol = Tolerance(pf.decimals())
        mv = value_members(pf, order, total, tol)
        if not mv.amounts:
            run.warnings.append((p.label, f"no {_ALIAS_OF_AXIS.get(axis, axis)} member has a comparable value; "
                                          f"period left out"))
            continue
        rows, rec = _period_rows_and_reconciliation(pf, mv, tree, order, total, tol, p, labels,
                                                    run, flat)
        run.per_period.append((p, rows))
        run.reconciliation[p.column] = rec
        if mv.basis is not None:
            run.basis[p.column] = describe_signature(mv.basis)
        else:
            run.basis[p.column] = f"sum over {local_name(mv.split_axis)}" if mv.split_axis else "mixed"
        for n in mv.notes:
            run.warnings.append((p.label, n))
    return run


# ---------------------------------------------------------------------------
# periods
# ---------------------------------------------------------------------------

def _select_periods(groups, period, filing_name, alias="segment") -> Tuple[List[ReportingPeriod], List[str]]:
    """The periods to show, and the requested periods that carry no segment facts."""
    if isinstance(period, (list, tuple)):
        return _select_listed(groups, period, filing_name, alias)
    return _select_one(groups, period, filing_name, alias), []


def _select_listed(groups, periods, filing_name, alias="segment") -> Tuple[List[ReportingPeriod], List[str]]:
    """Listed periods in the order given. A 10-Q statement lists its quarter and its year to
    date, which end on the same day: the second one is named by its key, so columns stay unique."""
    if not periods:
        raise ValidationError("The period list is empty.", parameter="period", invalid_value=periods)
    ordered = groups["default"] + [p for p in groups["all"] if p not in groups["default"]]
    chosen: List[ReportingPeriod] = []
    skipped: List[str] = []
    for one in periods:
        is_ytd = isinstance(one, str) and one.strip().upper() == "YTD"
        matches = groups["ytd"] if is_ytd else [m for m in [_match_period(ordered, one)] if m]
        if not matches:
            skipped.append(str(one))
        chosen.extend(m for m in matches if m not in chosen)
    if not chosen:
        raise SegmentDataNotFoundError(
            filing=filing_name,
            reason=f"none of the periods {', '.join(map(str, periods))} carries {alias} facts")
    # Where two periods share an end date, the default one (the quarter of a 10-Q) keeps it
    # as its column whatever the order, and the other is named by its key.
    default_columns = {p.column for p in chosen if p in groups["default"]}
    unique = []
    for p in chosen:
        if p not in groups["default"] and p.column in default_columns:
            p = dataclasses.replace(p, column=p.key)
        unique.append(p)
    return unique, skipped


def _match_period(ordered: List[ReportingPeriod], period) -> Optional[ReportingPeriod]:
    text = _period_text(period)
    return next((p for p in ordered if text in (p.key.lower(), p.column, p.label.lower())), None)


def _select_one(groups, period, filing_name, alias="segment") -> List[ReportingPeriod]:
    if period is None:
        chosen = groups["default"]
    elif isinstance(period, str) and period.strip().upper() == "YTD":
        chosen = groups["ytd"]
        if not chosen:
            raise SegmentDataNotFoundError(filing=filing_name,
                                           reason=f"no year-to-date period carries {alias} facts")
    else:
        ordered = groups["default"] + [p for p in groups["all"] if p not in groups["default"]]
        chosen = [_match_period(ordered, period)]
        if chosen[0] is None:
            available = ", ".join(f"{p.label} ({p.key})" for p in ordered) or "none"
            raise ValidationError(f"Period {period!r} is not a reporting period of this filing with "
                                  f"{alias} facts. Available: {available}",
                                  parameter="period", invalid_value=period,
                                  suggestions=[p.label for p in ordered][:5])
    if not chosen:
        raise SegmentDataNotFoundError(filing=filing_name,
                                       reason=f"no reporting period carries both {alias} facts and "
                                              "a period on or before the document period end")
    return chosen


def _period_text(period) -> str:
    """A period argument as lower-case text; an int year such as 2025 means 'fy2025'."""
    if isinstance(period, int) and not isinstance(period, bool):
        return f"fy{period}"
    return str(period).strip().lower()


def _one_unit(cf: pd.DataFrame) -> pd.DataFrame:
    """Keep one unit, the consolidated facts' most common one (else the segment facts'), so a
    filing that tags a concept in two currencies never mixes them in a sum."""
    if "unit_ref" not in cf or cf.unit_ref.nunique(dropna=True) < 2:
        return cf
    consolidated = cf[cf._ndims == 0].unit_ref.dropna()
    unit = (consolidated if len(consolidated) else cf.unit_ref.dropna()).mode().iloc[0]
    return cf[cf.unit_ref == unit]


def _period_rows(cf: pd.DataFrame, p: ReportingPeriod) -> pd.DataFrame:
    if p.kind == "instant":
        return cf[cf.period_instant == p.end]
    return cf[(cf.period_start == p.start) & (cf.period_end == p.end)]


# ---------------------------------------------------------------------------
# rows and reconciliation for one period
# ---------------------------------------------------------------------------

class _Labels:
    """Member labels: the filing's label for each member, else the element catalog's."""

    def __init__(self, xbrl, frame: pd.DataFrame):
        self.xbrl = xbrl
        self.from_facts: Dict[str, str] = {}
        if "member" in frame and "dimension_member_label" in frame:
            pairs = frame[["member", "dimension_member_label"]].dropna().drop_duplicates("member")
            self.from_facts = {m: lbl for m, lbl in zip(pairs.member, pairs.dimension_member_label, strict=True)
                               if isinstance(lbl, str) and lbl and lbl != m}

    def _catalog(self, qname: str) -> Optional[str]:
        element = getattr(self.xbrl, "element_catalog", {}).get(element_catalog_key(qname))
        if element is None:
            return None
        for role in _LABEL_ROLES:
            text = element.labels.get(role)
            if text:
                return re.sub(r"\s*\[(Member|Domain)\]\s*$", "", text).strip()
        return None

    def member(self, qname: str) -> str:
        return self.from_facts.get(qname) or self._catalog(qname) or _humanize(qname)

    def in_table(self, role) -> "_Labels":
        """These labels, preferring the ones a presentation table shows for its members. A
        member has one label for the whole filing, whichever table last assigned it: JNJ's
        country:US reads "U.S. Plans", from its pension note, and WDAY's subscription member
        "Costs of subscription services", from its cost table."""
        out = copy.copy(self)
        out.from_facts = {**self.from_facts, **_table_labels(role)}
        return out

    def concept(self, qname: str) -> str:
        return self._catalog(qname) or _humanize(qname)


def _table_labels(role) -> Dict[str, str]:
    """{member QName: the label the table shows for it}, from each node's preferred label."""
    out: Dict[str, str] = {}
    for node_id, node in role.all_nodes.items():
        text = node.labels.get(node.preferred_label) if node.preferred_label else None
        if text and _is_member(node_id):
            out[node_id.replace("_", ":", 1)] = re.sub(r"\s*\[(Member|Domain)\]\s*$", "", text).strip()
    return out


def _humanize(qname: str) -> str:
    name = re.sub(r"(Member|Domain)$", "", local_name(qname))
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).strip()


def _row(key, label, member, parent, level, role, method, value):
    return dict(key=key, label=label, member=member, parent=parent, level=level, role=role,
                method=method, value=value)


def _method(mv, m: str) -> str:
    method = mv.methods.get(m, "")
    if method == "basis":
        return describe_signature(mv.basis) if mv.basis is not None else "basis"
    return method


def _period_rows_and_reconciliation(pf, mv, tree, order, total, tol, p, labels, run, flat=frozenset()):
    tops = classify_tops(tree, mv, order, tol, total)

    def warn(message: str) -> None:
        run.warnings.append((p.label, message))

    _warn_dropped(tops, mv, labels, warn)
    base = sum(mv.amounts[m] for m in tops.segments)
    candidates = top_candidates(pf, mv, tops.reconciling)
    status, residual, used = _reconcile_top(base, len(tops.segments), total, candidates, tol)

    emitter = _RowEmitter(pf, mv, tops, labels, tol, warn,
                          remaining=[c for c in candidates if c not in used], run=run, flat=flat)
    for m in tops.segments:
        emitter.emit(m, None, 0)
    rows = emitter.rows
    for c in used:
        rows.append(_row(("rec", c.member, None, c.source), labels.member(c.member), c.member, None,
                         0, "reconciling", c.source, c.value))
    if status == "unexplained":
        rows.append(_row(("unexplained",), "Unexplained difference", None, None, 0, "unexplained",
                         "consolidated total less segments", residual))
    rec = Reconciliation(period=p.column, status=status, consolidated=total, segment_sum=base,
                         rows_used=tuple(c.member for c in used),
                         residual=residual, tolerance=tol.allowed(len(tops.segments) + len(used)))
    return rows, rec


def _warn_dropped(tops, mv, labels, warn) -> None:
    """Say which members were left out of the rows, or valued differently, and why."""
    for alias_, twin in tops.aliases.items():
        a, b = labels.member(alias_), labels.member(twin)
        if a == b:
            a, b = f"{a} ({alias_})", f"{b} ({twin})"
        warn(f"{a} repeats the amount of {b} and is left out")
    for sub, parts in tops.subtotals.items():
        warn(f"{labels.member(sub)} equals the sum of "
             f"{', '.join(labels.member(x) for x in parts)} and is left out as a subtotal")
    for m in tops.split_only:
        warn(f"{labels.member(m)} is only a {_method(mv, m)} beside directly tagged segments "
             f"and is left out")
    for m in tops.segments:
        if mv.methods.get(m, "").startswith("mixed basis") and not (
                tops.children.get(m) or mv.subsegments.get(m)):
            warn(f"{labels.member(m)} is valued on a different basis "
                 f"({mv.methods[m][len('mixed basis: '):]}) than the other segments")
    unvalued = [m for m in mv.unvalued if m not in tops.aliases]
    if unvalued:
        warn(f"no comparable value for {', '.join(labels.member(m) for m in unvalued)}")


def _reconcile_top(base, n_segments, total, candidates, tol):
    """(status, residual, reconciling rows used) for the top level against the total."""
    if total is None:
        return "not_checkable", None, []
    found, residual = search(base, n_segments, total, candidates, tol)
    if found is None:
        return "unexplained", residual, []
    return ("tie_with_reconciling" if found else "tie"), residual, found


class _RowEmitter:
    """Emits a segment's row and, when its parts add up to it, the rows beneath it."""

    def __init__(self, pf, mv, tops, labels, tol, warn, remaining: List[Candidate], run, flat):
        self.pf, self.mv, self.tops, self.labels, self.tol, self.warn = pf, mv, tops, labels, tol, warn
        self.remaining = remaining   # top-level candidates not used there; a parent may claim them
        self.run = run               # records which members were shown nested or flat
        self.flat = flat             # members to show flat: their parts fail in some period
        self.rows: list = []

    def emit(self, m: str, parent: Optional[str], level: int) -> None:
        vals = self.mv.amounts
        kids = self.tops.children.get(m) or []
        subs = self.mv.subsegments.get(m, {}) if not kids else {}
        child_vals = {k: vals[k] for k in kids} if kids else dict(subs)
        accepted, nested = self._parts_add_up(m, child_vals)
        role = "subtotal" if accepted else "segment"
        self.rows.append(_row(("seg", m, parent), self.labels.member(m), m, parent, level, role,
                              _method(self.mv, m), vals[m]))
        if not accepted:
            return
        for k in kids:
            self.emit(k, m, level + 1)
        for k, v in subs.items():
            self.rows.append(_row(("seg", k, m), self.labels.member(k), k, m, level + 1, "segment",
                                  "subsegment axis", v))
        for c in nested:
            self.rows.append(_row(("rec", c.member, m, c.source), self.labels.member(c.member),
                                  c.member, m, level + 1, "reconciling", c.source, c.value))

    def _parts_add_up(self, m: str, child_vals: Dict[str, float]) -> Tuple[bool, List[Candidate]]:
        """Whether m's parts add up to it, and the reconciling rows needed to make them."""
        if not child_vals:
            return False, []
        if m in self.flat:
            self.warn(f"the parts of {self.labels.member(m)} do not add up to it in every period; "
                      f"shown without its parts")
            return False, []
        target = self.mv.amounts[m]
        base = sum(child_vals.values())
        if self.tol(base, target, len(child_vals)):
            self.run.nested.add(m)
            return True, []
        pool = parent_candidates(self.pf, self.mv, m) + list(self.remaining)
        found, _gap = search(base, len(child_vals), target, pool, self.tol)
        if found is None:
            self.warn(f"the parts of {self.labels.member(m)} do not add up to it; "
                      f"shown without its parts")
            self.run.flat.add(m)
            return False, []
        for c in found:
            if c in self.remaining:
                self.remaining.remove(c)
        self.run.nested.add(m)
        return True, found


def _group_warnings(warnings, period_labels) -> Tuple[str, ...]:
    """One line per message, naming the periods it applies to unless it applies to all."""
    grouped: Dict[str, List[str]] = {}
    for label, message in warnings:
        periods = grouped.setdefault(message, [])
        if label is not None and label not in periods:
            periods.append(label)
    out = []
    for message, periods in grouped.items():
        if not periods or set(period_labels) <= set(periods):
            out.append(message)
        else:
            out.append(f"{', '.join(periods)}: {message}")
    return tuple(out)


def _merge_rows(per_period) -> List[BreakdownRow]:
    """One row per key across periods, keeping tree order: each parent followed by its parts."""
    first: Dict[tuple, dict] = {}
    values: Dict[tuple, Dict[str, float]] = {}
    sequence: List[tuple] = []
    for p, rows in per_period:
        for r in rows:
            k = r["key"]
            if k not in first:
                first[k] = r
                sequence.append(k)
            values.setdefault(k, {})[p.column] = r["value"]

    def rank(k):  # segments and subtotals, then reconciling rows, then the unexplained row
        return {"seg": 0, "rec": 1, "unexplained": 2}[k[0]]

    by_parent: Dict[Optional[str], List[tuple]] = {}
    for k in sequence:
        by_parent.setdefault(first[k]["parent"], []).append(k)
    ordered: List[tuple] = []
    seen = set()

    def walk(parent: Optional[str], depth: int) -> None:
        for k in sorted(by_parent.get(parent, []), key=rank):
            if k in seen:
                continue
            seen.add(k)
            ordered.append(k)
            if first[k]["role"] == "subtotal" and depth < 20:
                walk(first[k]["member"], depth + 1)

    walk(None, 0)
    ordered += [k for k in sequence if k not in seen]
    columns = [p.column for p, _ in per_period]
    out = []
    for k in ordered:
        r = first[k]
        out.append(BreakdownRow(label=r["label"], member=r["member"], parent=r["parent"],
                                level=r["level"], role=r["role"], method=r["method"],
                                amounts=_frozen({c: values[k].get(c) for c in columns})))
    return out
