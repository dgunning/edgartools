from datetime import datetime
from typing import Any, Dict, List, Optional, Union

import pandas as pd

from edgar._liability_derivation import (
    LiabilityDerivation,
    LiabilityDerivationError,
    derive_from_balance_sheet,
)
from edgar.core import log
from edgar.richtools import repr_rich
from edgar.xbrl import XBRL, XBRLS, Statement
from edgar.xbrl.presentation import ViewType
from edgar.xbrl.statements import StitchedStatement

# Columns produced by RenderedStatement.to_dataframe() that are metadata, not
# period values.
# Every column a rendered statement emits that is NOT a reporting period.
# `standard_concept` appears whenever the statement was rendered with
# standard=True (edgartools-t3zh). Missing entries here are currently rescued by
# _order_period_columns, which pushes columns it cannot map to a period to the
# end -- but that is a fallback, not the rule, and a metadata column left out of
# this set is one positional pick away from being read as a value (GH #1244).
_NON_PERIOD_COLUMNS = frozenset(
    {'concept', 'label', 'standard_concept', 'level', 'abstract', 'dimension',
     'is_breakdown', 'unit', 'point_in_time'}
)

# Operating cash of continuing operations only. It is the total when nothing is
# discontinued, so get_operating_cash_flow() accepts it only then (GH #1452).
_CONTINUING_OPERATING_CASH = 'us-gaap_NetCashProvidedByUsedInOperatingActivitiesContinuingOperations'
# Local names of discontinued operating-cash rows: the us-gaap element
# CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations and extension
# elements built the same way.
_DISCONTINUED_OPERATING_CASH = r'Cash.*Operating.*DiscontinuedOperations'


def _parse_iso_date(value):
    try:
        return datetime.strptime(str(value), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


def _duration_bucket(days: int) -> str:
    """Bucket a duration (in days) into a reporting-period class so that a
    period_offset walk stays within one series (quarter-to-quarter, or
    year-to-year) instead of interleaving 3-month and YTD columns."""
    if days <= 130:
        return 'q'   # ~3 months
    if days <= 220:
        return 'h'   # ~6 months (YTD at Q2)
    if days <= 310:
        return 't'   # ~9 months (YTD at Q3)
    return 'y'       # annual


def _period_column_name(period) -> str:
    """The column name ``RenderedStatement.to_dataframe()`` gives a period."""
    if period.end_date:
        return f"{period.end_date} ({period.quarter})" if period.quarter else period.end_date
    return period.label


def _dates_descriptor(start, end, is_duration: bool = False) -> Optional[Dict[str, Optional[str]]]:
    """A metric period descriptor from filed dates, or None when they don't state one.

    A duration needs both dates; an instant has an end date and no start. A
    period flagged as a duration without a start date is not stated, so None.
    """
    end_date = _parse_iso_date(end) if end else None
    if end_date is None:
        return None
    if not start:
        if is_duration:
            return None
        return {'period_type': 'instant', 'start_date': None, 'end_date': end_date.isoformat()}
    start_date = _parse_iso_date(start)
    if start_date is None:
        return None
    return {'period_type': 'duration', 'start_date': start_date.isoformat(), 'end_date': end_date.isoformat()}


def _column_period_descriptor(rendered, column: str) -> Optional[Dict[str, Optional[str]]]:
    """The period behind one rendered statement column (GH #1656).

    Resolved from the ``PeriodData`` of the same rendered statement whose
    column name is ``column``. None when no period, or more than one distinct
    period, maps to that name: the column's dates are then not known.
    """
    stated = {(p.start_date or None, p.end_date or None, bool(p.is_duration))
              for p in (getattr(rendered, 'periods', None) or [])
              if _period_column_name(p) == column}
    if len(stated) != 1:
        return None
    return _dates_descriptor(*stated.pop())


def _common_period(descriptors: List[Optional[Dict[str, Optional[str]]]]) -> Optional[Dict[str, Optional[str]]]:
    """The one period every descriptor states, or None.

    None when there are none, when any is unknown, or when they differ in any
    date, so an equal end date alone never makes two durations comparable.
    """
    if not descriptors or any(d is None for d in descriptors):
        return None
    first = descriptors[0]
    return dict(first) if all(d == first for d in descriptors) else None


def _select_period_column(rendered, df, period_offset: int):
    """The value column ``period_offset`` selects in a rendered frame, with its period.

    Returns ``(column, descriptor)``, or ``(None, None)`` when the frame has
    too few period columns. The column is chosen exactly as before GH #1656;
    the descriptor only describes it.
    """
    period_columns = _order_period_columns(
        rendered, [col for col in df.columns if col not in _NON_PERIOD_COLUMNS])
    if len(period_columns) <= period_offset:
        return None, None
    column = period_columns[period_offset]
    return column, _column_period_descriptor(rendered, column)


def _order_period_columns(rendered, df_period_columns: List[str]) -> List[str]:
    """Order a rendered statement's period columns most-relevant-first.

    Fixes GH #885: ``RenderedStatement.to_dataframe()`` column order is not
    sorted by recency, so selecting ``period_columns[period_offset]``
    positionally could return a prior-year or wrong-duration value (e.g.
    ``get_revenue()`` returning the comparative FY2024 Q2 figure on a FY2025 Q2
    10-Q). We rebuild the order from each period's metadata: the current
    reporting period first (the shortest duration at the latest end date — the
    reporting quarter for a 10-Q, the year for a 10-K), then the rest of that
    same-duration series backwards in time, then other durations, then instant
    periods — all by end date descending. Columns whose period metadata can't be
    resolved keep their original relative order at the end, so the result is
    never worse than the previous positional behavior.
    """
    periods = getattr(rendered, 'periods', None) or []
    valid = set(df_period_columns)

    entries = []
    for period in periods:
        name = _period_column_name(period)
        if name not in valid:
            continue
        end = _parse_iso_date(period.end_date)
        start = _parse_iso_date(period.start_date)
        days = (end - start).days if (end and start) else None
        entries.append({
            'name': name,
            'end': end,
            'is_duration': bool(period.is_duration or start is not None),
            'days': days,
            'bucket': _duration_bucket(days) if days is not None else None,
        })

    # If period metadata is missing/unusable, preserve the original order.
    if not entries or all(e['end'] is None for e in entries):
        return list(df_period_columns)

    durations = [e for e in entries if e['is_duration'] and e['end'] is not None]
    instants = [e for e in entries if not e['is_duration'] and e['end'] is not None]

    ordered = []
    if durations:
        current_end = max(e['end'] for e in durations)
        at_current_end = [e for e in durations if e['end'] == current_end]
        # The current reporting metric is the shortest duration at the latest
        # end date (3-month for a 10-Q quarter; the only/annual duration for a
        # 10-K; the YTD-only duration when a filer reports no 3-month column).
        current = min(at_current_end, key=lambda e: e['days'] if e['days'] is not None else 10 ** 9)
        target_bucket = current['bucket']
        same_bucket = sorted([e for e in durations if e['bucket'] == target_bucket],
                             key=lambda e: e['end'], reverse=True)
        other_durations = sorted([e for e in durations if e['bucket'] != target_bucket],
                                 key=lambda e: e['end'], reverse=True)
        ordered.extend(same_bucket)
        ordered.extend(other_durations)
    ordered.extend(sorted(instants, key=lambda e: e['end'], reverse=True))

    # Emit ordered names, de-duplicated, then append any df columns we couldn't
    # map (unknown period metadata) so nothing is silently dropped.
    seen = set()
    result = []
    for entry in ordered:
        if entry['name'] not in seen:
            seen.add(entry['name'])
            result.append(entry['name'])
    for name in df_period_columns:
        if name not in seen:
            seen.add(name)
            result.append(name)
    return result


class Financials:
    def __init__(self, xb: Optional[XBRL], *, accession: Optional[str] = None):
        self.xb: XBRL = xb
        self._accession = accession
        # Set to a dict only for the duration of one get_financial_metrics() call;
        # None the rest of the time. See _render_statement_frame().
        self._statement_frame_memo: Optional[Dict[str, Any]] = None
        # A list only while get_financial_metrics(include_periods=True) traces one
        # getter; each lookup that returns a value appends the period it read.
        self._period_trace: Optional[List[Optional[Dict[str, Optional[str]]]]] = None

    @classmethod
    def extract(cls, filing) -> Optional["Financials"]:
        """Build the financials for a filing, or None when it carries no XBRL.

        No XBRL is a property of the filing — filings from before SEC's
        2009-2011 phase-in have none, and a 6-K or 8-K need not carry
        statements — so None is the answer, as it is from `filing.xbrl()`.

        In 5.x this case returned a `Financials` wrapping `xb=None` instead,
        whose every statement accessor answered None (edgartools-07lk.10). The
        object was truthy, so the documented `if financials is not None:` guard
        passed and the caller then got None from `income_statement()` with
        nothing explaining it. The 5.x warning said 6.0 would raise
        `XBRLFilingWithNoXbrlData`; 6.0 returns None instead, which makes that
        guard correct.
        """
        xb = XBRL.from_filing(filing)
        if xb is None:
            return None
        return Financials(xb, accession=getattr(filing, "accession_no", None))

    def balance_sheet(self, *, view: ViewType = None):
        """
        Get the balance sheet.

        Args:
            view: StatementView controlling dimensional data display.
                  STANDARD: Face presentation matching SEC Viewer (display default)
                  DETAILED: All dimensional data included (to_dataframe default)
                  SUMMARY: Non-dimensional totals only

        Returns:
            A Statement object for the balance sheet, or None if not available
        """
        if self.xb is None:
            return None
        return self.xb.statements.balance_sheet(view=view)

    def income_statement(self, *, view: ViewType = None):
        """
        Get the income statement.

        Args:
            view: StatementView controlling dimensional data display.
                  STANDARD: Face presentation matching SEC Viewer (display default)
                  DETAILED: All dimensional data included (to_dataframe default)
                  SUMMARY: Non-dimensional totals only

        Returns:
            A Statement object for the income statement, or None if not available
        """
        if self.xb is None:
            return None
        return self.xb.statements.income_statement(view=view)

    def cash_flow_statement(self, *, view: ViewType = None):
        """
        Get the cash flow statement.

        Args:
            view: StatementView controlling dimensional data display.
                  STANDARD: Face presentation matching SEC Viewer (display default)
                  DETAILED: All dimensional data included (to_dataframe default)
                  SUMMARY: Non-dimensional totals only

        Returns:
            A Statement object for the cash flow statement, or None if not available
        """
        if self.xb is None:
            return None
        return self.xb.statements.cash_flow_statement(view=view)

    def statement_of_equity(self, *, view: ViewType = None):
        """
        Get the statement of equity.

        Args:
            view: StatementView controlling dimensional data display.
                  STANDARD: Face presentation matching SEC Viewer (display default)
                  DETAILED: All dimensional data included (to_dataframe default)
                  SUMMARY: Non-dimensional totals only

        Returns:
            A Statement object for the statement of equity, or None if not available
        """
        if self.xb is None:
            return None
        return self.xb.statements.statement_of_equity(view=view)

    def comprehensive_income(self, *, view: ViewType = None):
        """
        Get the comprehensive income statement.

        Args:
            view: StatementView controlling dimensional data display.
                  STANDARD: Face presentation matching SEC Viewer (display default)
                  DETAILED: All dimensional data included (to_dataframe default)
                  SUMMARY: Non-dimensional totals only

        Returns:
            A Statement object for the comprehensive income statement, or None if not available
        """
        if self.xb is None:
            return None
        return self.xb.statements.comprehensive_income(view=view)

    def cover(self):
        """
        Get the cover page.

        Returns:
            A Statement object for the cover page, or None if not available
        """
        if self.xb is None:
            return None
        return self.xb.statements.cover_page()

    def breakdown(self, concept: str = "Revenue", by: str = "segment", period: Optional[str] = None):
        """Break a concept down by segment, geography, product or industry, reconciled to the total.

        Args:
            concept: 'Revenue' (the first revenue concept the filing tags on the axis) or a
                QName such as 'us-gaap:Revenues'.
            by: 'segment' (reportable segments), 'geography' (srt:StatementGeographicalAxis),
                'product' (srt:ProductOrServiceAxis) or 'industry' (industry groups, on
                us-gaap:EquitySecuritiesByIndustryAxis), or the QName of one of those axes. Few
                filings tag industry; some report industries as their segments. A filing often
                tags several geographic or product classifications on one axis (MSFT: product
                versus service, and ten product lines); the rows are the members of one table
                that add up, named by `Breakdown.classification`.
            period: None for every reporting period (fiscal years of a 10-K, quarters of a
                10-Q), 'YTD' for a 10-Q's year-to-date, one period such as 'FY2025', or a
                list of periods in the order to show them.

        Returns:
            Breakdown: rows for segments, subtotals, reconciling items and any unexplained
            gap, one column per period. Its level-0 rows add up to `total()`.

        Raises:
            SegmentDataNotFoundError: the filing tags no facts for the concept on the axis.
            ValidationError: an unknown `by=` or `period=`.

        Example (Microsoft FY2026 10-K, 0001193125-26-323660):
            bd = fin.breakdown("Revenue", by="product")
            lines = len(bd.to_dataframe(roles="segment"))  # 10 product and service lines
            table = bd.classification   # 'Revenue Classified by Significant Product and Service Offerings'
            us = fin.breakdown("Revenue", by="geography").to_dataframe(roles="segment").iloc[0]
            us_revenue = us["2026-06-30"]                  # 170,794,000,000 (United States)

        Example (UnitedHealth FY2025 10-K, 0000731766-26-000062):
            bd = fin.breakdown("Revenue", by="segment")
            consolidated = bd.total("FY2025")             # 447,567,000,000
            rows = bd.to_dataframe()                       # every row, segments to reconciling
            segments = bd.to_dataframe(roles="segment")    # reportable segments only
            status = bd.reconciliation["2025-12-31"].status   # 'tie_with_reconciling'

        Example (Accenture FY2026 10-K, 0001467373-26-000049):
            bd = fin.breakdown("Revenue", by="industry")
            groups = bd.to_dataframe(roles="segment")     # five industry groups
            largest = groups.loc[groups["2026-08-31"].idxmax(), "label"]   # 'Products'
        """
        from edgar.xbrl.segments import breakdown as _breakdown
        return _breakdown(self._segment_xbrl(), concept, by=by, period=period, filing=self._segment_filing_name())

    def segments(self):
        """The segment note as one object: revenue, profit and assets by reportable segment.

        `profit` is the filer's primary segment profit measure as far as XBRL shows it. XBRL
        does not mark the measure the chief operating decision maker uses, so it is chosen by
        concept family (a company-specific or underwriting measure, then operating income, net
        income, income after tax, pre-tax income, gross profit) and `profit_choice` says how,
        naming the alternatives. Profit often does not tie to a consolidated fact; its
        reconciliation then reads 'unexplained' or 'not_checkable' rather than a forced tie.

        Returns:
            SegmentReport with `revenue`, `profit`, `profit_measures`, `assets` and `views`;
            `breakdown(concept)` gives any concept, such as another profit measure, by segment.

        Raises:
            SegmentDataNotFoundError: the filing tags no facts on the segment axis.

        Example (UnitedHealth FY2025 10-K, 0000731766-26-000062):
            seg = fin.segments()
            profit = seg.profit                          # us-gaap:OperatingIncomeLoss by segment
            earnings = profit.total("FY2025")            # 18,964,000,000
            status = profit.reconciliation["2025-12-31"].status   # 'tie'
            measures = [m.concept for m in seg.profit_measures]
            pretax = seg.breakdown(seg.profit_measures[1])  # earnings before income taxes
            views = seg.views                            # ['segment', 'customer', 'srt:ConsolidatedEntitiesAxis']
        """
        from edgar.xbrl.segments import segments as _segments
        return _segments(self._segment_xbrl(), filing=self._segment_filing_name())

    def _segment_xbrl(self):
        from edgar.exceptions import SegmentDataNotFoundError
        if self.xb is None:
            raise SegmentDataNotFoundError(filing=self._accession, reason="the filing has no XBRL")
        return self.xb

    def _segment_filing_name(self) -> Optional[str]:
        if not self._accession:
            return None
        from edgar.xbrl.segments.periods import document_context
        return f"{document_context(self.xb).describe()} ({self._accession})"

    # Standardized Financial Data Accessor Methods
    # These methods provide easy access to common financial metrics
    # using standardized labels across different companies

    def _render_statement_frame(self, statement_type: str):
        """Render one statement and convert it, reusing the pair within a metrics call.

        Both lookup helpers need exactly this ``(rendered, df)`` pair and every
        scalar getter goes through one of them, so a single
        ``get_financial_metrics()`` re-rendered the same three statements 14 times
        (18 for JPMorgan, 15 for Coca-Cola) over only THREE distinct
        configurations.

        The memo is scoped to one call: ``get_financial_metrics()`` installs it on
        entry and discards it on exit. A statement's rendering depends on the view
        and the periods in force, so a cache outliving the call would answer a
        later question with an earlier call's configuration. Frames are handed out
        as copies, because both callers filter and reshape what they receive.

        Returns:
            ``(rendered, df)``, or ``(None, None)`` when there is no such statement.
        """
        memo = self._statement_frame_memo
        if memo is not None and statement_type in memo:
            rendered, df = memo[statement_type]
            return rendered, (None if df is None else df.copy())

        if statement_type == 'income':
            statement = self.income_statement()
        elif statement_type == 'balance':
            statement = self.balance_sheet()
        elif statement_type == 'cashflow':
            statement = self.cash_flow_statement()
        else:
            return None, None

        if statement is None:
            return None, None

        rendered = statement.render(standard=True)
        # presentation=False: these helpers look up a filed magnitude, not a
        # displayed figure. get_free_cash_flow() subtracts capital expenditures,
        # so a presented (negative) outflow here would add it instead
        # (edgartools-5ztr).
        df = rendered.to_dataframe(presentation=False)

        if memo is not None:
            memo[statement_type] = (rendered, df)
            return rendered, (None if df is None else df.copy())
        return rendered, df

    def _note_source_period(self, descriptor: Optional[Dict[str, Optional[str]]]) -> None:
        """Record the period a lookup's returned value came from, when tracing (GH #1656)."""
        if self._period_trace is not None:
            self._period_trace.append(descriptor)

    def _get_standardized_concept_by_xbrl(self, statement_type: str,
                                          standard_concept_names: List[str],
                                          period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Robust helper method to extract concept values by XBRL concept names.

        This method uses the standardization system's concept mappings to search
        by XBRL concept names (e.g., 'us-gaap_RevenueFromContractWithCustomer...')
        rather than display labels, making it more reliable across companies.

        Args:
            statement_type: Type of statement ('income', 'balance', 'cashflow')
            standard_concept_names: List of standardized concept names to try in order
                                   (e.g., ['Contract Revenue', 'Revenue'])
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            The concept value if found, None otherwise
        """
        if self.xb is None:
            return None

        try:
            # Load the standardization mappings
            from edgar.xbrl.standardization import get_default_store
            standardizer = get_default_store()

            rendered, df = self._render_statement_frame(statement_type)
            if df is None:
                return None

            if df.empty or 'concept' not in df.columns:
                return None

            # Filter out abstract rows - they never have values
            if 'abstract' in df.columns:
                df = df[~df['abstract']].copy()

            # Get period columns, ordered most-recent-first by period metadata
            # (positional df order is not recency-sorted — GH #885).
            period_col, period = _select_period_column(rendered, df, period_offset)
            if period_col is None:
                return None

            def _strip_ns(name: str) -> str:
                # Normalize a concept name to its bare local-name for exact comparison.
                # Strips the standard taxonomy namespaces edgartools maps against
                # (us-gaap, dei, ifrs-full). Company-specific prefixes are left
                # intact on both sides of the comparison and still match exactly.
                return (str(name)
                        .replace('us-gaap_', '')
                        .replace('us-gaap:', '')
                        .replace('dei_', '')
                        .replace('dei:', '')
                        .replace('ifrs-full_', '')
                        .replace('ifrs-full:', ''))

            concept_local = df['concept'].astype(str).map(_strip_ns).str.lower()

            # Try each standard concept name in order
            for std_concept_name in standard_concept_names:
                # Get all XBRL concepts that map to this standard concept.
                # The standardizer stores these as a set, so we sort to make
                # iteration order deterministic across runs (otherwise a filer
                # whose statement contains multiple mapped concepts can return
                # different values depending on Python hash randomization).
                # A name that is already an XBRL concept (``us-gaap_...``, ``ifrs-full_...``) is
                # searched as itself, for concepts the mappings do not carry.
                if std_concept_name.startswith(('us-gaap_', 'us-gaap:', 'ifrs-full_', 'ifrs-full:')):
                    xbrl_concepts = [std_concept_name]
                else:
                    xbrl_concepts = sorted(standardizer.mappings.get(std_concept_name, []))

                # Search for any of these concepts in the dataframe
                for xbrl_concept in xbrl_concepts:
                    # Exact local-name match (case-insensitive). Substring matching
                    # is unsafe here: e.g. 'NetIncome' substring-matches the
                    # NetIncomeLossAttributableToNoncontrollingInterest row and
                    # produces wrong values (Issue #814).
                    target = _strip_ns(xbrl_concept).lower()
                    matches = df[concept_local == target]

                    if not matches.empty:
                        # Try each match until we find one with a valid value
                        for idx in range(len(matches)):
                            value = matches.iloc[idx][period_col]

                            # Skip empty/NA values
                            if pd.isna(value) or value == '':
                                continue

                            # Convert to numeric
                            try:
                                number = float(value) if '.' in str(value) else int(value)
                            except (ValueError, TypeError):
                                continue
                            self._note_source_period(period)
                            return number

            return None

        except Exception as e:
            log.debug(f"Error getting standardized concept by XBRL: {e}")
            return None

    def _is_bank_income_statement(self) -> bool:
        """True when the income statement is laid out as a bank's.

        Banks split revenue into net interest income and noninterest income;
        a us-gaap:NoninterestIncome row on the face statement is the marker.
        """
        try:
            _, df = self._render_statement_frame('income')
        except Exception as e:
            log.debug(f"Error rendering the income statement: {e}")
            return False
        if df is None or df.empty or 'concept' not in df.columns:
            return False
        concepts = df['concept'].astype(str).str.replace('us-gaap:', 'us-gaap_', regex=False)
        return bool((concepts == 'us-gaap_NoninterestIncome').any())

    def _filed_total_for_statement_period(self, concept: str,
                                          period_offset: int = 0) -> Optional[Union[int, float]]:
        """The non-dimensional value of ``concept`` for the income statement's period.

        The period is the one ``period_offset`` selects among the statement's
        columns, so this answers for the same period as the face-statement
        lookups. Segment values of the concept are dimensioned and excluded.
        None when the filing has no such fact, or more than one distinct value.
        """
        if self.xb is None:
            return None
        try:
            rendered, df = self._render_statement_frame('income')
            if df is None or df.empty:
                return None
            column, _ = _select_period_column(rendered, df, period_offset)
            if column is None:
                return None
            period = next((p for p in rendered.periods if _period_column_name(p) == column), None)
            if period is None or not period.start_date or not period.end_date:
                return None
            facts = self.xb.facts.query().by_concept(concept, exact=True).to_dataframe()
            if facts is None or facts.empty:
                return None
            rows = facts[(~facts['is_dimensioned'].astype(bool))
                         & (facts['period_start'].astype(str) == str(period.start_date))
                         & (facts['period_end'].astype(str) == str(period.end_date))]
            values = rows['numeric_value'].dropna().unique()
            if len(values) != 1:
                return None
            value = values[0]
            number = int(value) if float(value).is_integer() else float(value)
            # The facts were filtered to exactly these dates, so they are the
            # value's period even when the column name is shared (GH #1656).
            self._note_source_period(_dates_descriptor(period.start_date, period.end_date, True))
            return number
        except Exception as e:
            log.debug(f"Error reading the filed {concept} fact: {e}")
            return None

    def _get_standardized_concept_value(self, statement_type: str, concept_patterns: list,
                                      period_offset: int = 0,
                                      exclude_concepts: Optional[str] = None,
                                      exclude_labels: Optional[str] = None) -> Optional[Union[int, float]]:
        """
        Helper method to extract standardized concept values from financial statements.

        Args:
            statement_type: Type of statement ('income', 'balance', 'cashflow')
            concept_patterns: List of label patterns to search for (case-insensitive)
            period_offset: Which period to get (0=most recent, 1=previous, etc.)
            exclude_concepts: Regex (case-insensitive); rows whose concept matches
                it are never returned, whatever their label
            exclude_labels: Regex (case-insensitive); rows whose label matches
                it are never returned

        Returns:
            The concept value if found, None otherwise
        """
        if self.xb is None:
            return None

        try:
            rendered, df = self._render_statement_frame(statement_type)
            if df is None:
                return None

            if df.empty:
                return None

            # Filter out abstract rows - they never have values
            if 'abstract' in df.columns:
                df = df[~df['abstract']].copy()

            if exclude_concepts and 'concept' in df.columns:
                df = df[~df['concept'].astype(str).str.contains(exclude_concepts, case=False, na=False)]

            if exclude_labels and 'label' in df.columns:
                df = df[~df['label'].astype(str).str.contains(exclude_labels, case=False, na=False)]

            # Find the concept using pattern matching
            for pattern in concept_patterns:
                matches = df[df['label'].str.contains(pattern, case=False, na=False)]
                if not matches.empty:
                    # Get available period columns, ordered most-recent-first by
                    # period metadata (positional df order is not recency-sorted
                    # — GH #885).
                    period_col, period = _select_period_column(rendered, df, period_offset)

                    if period_col is not None:
                        # Try each match until we find one with a valid value
                        for idx in range(len(matches)):
                            value = matches.iloc[idx][period_col]

                            # Skip empty/NA values
                            if pd.isna(value) or value == '':
                                continue

                            # Convert to numeric
                            try:
                                number = float(value) if '.' in str(value) else int(value)
                            except (ValueError, TypeError):
                                continue
                            self._note_source_period(period)
                            return number

            return None

        except Exception as e:
            log.debug(f"Error getting standardized concept value: {e}")
            return None

    def get_revenue(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get revenue from the income statement using standardized XBRL concepts.

        This method uses a robust concept-based search that works across different
        companies regardless of how they label their revenue in presentations.

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Revenue value if found, None otherwise

        Example:
            >>> company = Company('AAPL')
            >>> financials = company.get_financials()
            >>> revenue = financials.get_revenue()  # Most recent revenue
            >>> prev_revenue = financials.get_revenue(1)  # Previous period revenue
        """
        # The lookups below read the income statement up to three times; render
        # it once for this call, and discard the memo on exit as
        # get_financial_metrics() does, unless that call already installed one.
        if self._statement_frame_memo is not None:
            return self._get_revenue(period_offset)
        self._statement_frame_memo = {}
        try:
            return self._get_revenue(period_offset)
        finally:
            self._statement_frame_memo = None

    def _get_revenue(self, period_offset: int) -> Optional[Union[int, float]]:
        """The body of get_revenue(), run with a per-call memo installed."""
        # First try concept-based search using standardization mappings.
        #
        # The filed TOTAL comes first. A contract-revenue fact can be one
        # component of us-gaap:Revenues rather than the top line: Cato reports
        # both in the same face statement, and its calculation linkbase defines
        # Revenues = RevenueFromContractWithCustomerIncludingAssessedTax +
        # IncomeOther, so asking for the more specific concept first returned
        # retail sales as total revenue and understated FY2023 by $7.7M
        # (gh #1294). Statement.REVENUE_CONCEPTS already ordered it this way,
        # and this list disagreeing with it is why the same object's
        # get_revenue() and analyze_trends() reported different revenue.
        #
        # A filer whose only top line is contract revenue is unaffected:
        # 'Revenue' matches nothing and the search falls through. Measured over
        # the fixture corpus, both concepts resolve in no filing at different
        # values, and 7 filings (Apple, Microsoft, Amazon, Tesla) resolve only
        # the contract concept and are unchanged.
        #
        # Banks report their top line as total revenue net of interest expense
        # (us-gaap:RevenuesNetOfInterestExpense), which the 'Revenue' mapping
        # does not carry. It has to be searched before contract revenue: on a
        # bank's face statement, contract revenue is one fee line. Without it,
        # Wells Fargo's FY2025 revenue came back as its $16.1B "Fee income"
        # instead of $83.7B, and JPMorgan's fell through to the label patterns
        # below, which took "Noninterest revenue" ($87.0B of $182.4B)
        # (edgartools-u9yc9).
        #
        # Utilities tag their operating revenue total
        # us-gaap:RegulatedAndUnregulatedOperatingRevenue, which no revenue
        # mapping carries and whose captions ("Operating revenues") match no
        # label pattern, so NextEra's Q2 2026 10-Q returned None for $7,534M
        # and MGE Energy's returned its $29.6M "Gas revenue" component for a
        # $161.2M total (gh #1665). It is a total, so it goes before contract
        # revenue, which a utility can report as one of its components.
        #
        # A BDC's top line is total investment income
        # (us-gaap:GrossInvestmentIncomeOperating: interest, dividends and fees
        # before expenses). The 'Revenue' list above comes from
        # concept_mappings.json, not gaap_mappings.json, so it does not carry
        # it, and Main Street's FY2025 10-K returned None for $566.4M
        # (edgartools-k7mi8.6). An insurer files Revenues, which comes first.
        result = self._get_standardized_concept_by_xbrl(
            'income',
            ['Revenue', 'us-gaap_GrossInvestmentIncomeOperating',
             'us-gaap_RevenuesNetOfInterestExpense',
             'us-gaap_RegulatedAndUnregulatedOperatingRevenue'],
            period_offset
        )

        if result is not None:
            return result

        # On a bank's statement every "... revenue" label is a component
        # (card revenue, noninterest revenue, ...), so the label patterns below
        # can only return part of the top line: U.S. Bancorp presents no total
        # at all, and the patterns returned its $1.7B card revenue. Such a bank
        # can still file the total off the face statement, as a
        # non-dimensional us-gaap:Revenues fact (U.S. Bancorp $28,656M and
        # Capital One $53,434M for FY2025), so read that, or report nothing
        # (edgartools-hmj0j). Summing the face rows is not a substitute: U.S.
        # Bancorp's net interest income plus noninterest income is $28,540M.
        #
        # This runs before the contract-revenue search, not after it: on a
        # bank's face statement contract revenue is a fee line inside
        # noninterest income, so Auburn National's FY2023 10-K returned its
        # $603K "Service charge on deposit accounts" as total revenue and never
        # reached this check (gh #1666).
        if self._is_bank_income_statement():
            return self._filed_total_for_statement_period('us-gaap:Revenues', period_offset)

        result = self._get_standardized_concept_by_xbrl('income', ['Contract Revenue'], period_offset)
        if result is not None:
            return result

        # Fallback to label-based search for edge cases
        patterns = [
            r'Revenue$',           # Exact match for "Revenue"
            r'^Revenue',           # Starts with "Revenue"
            r'Contract Revenue',   # Common standardized label
            r'Sales Revenue',      # Alternative form
            r'Total Revenue',      # Comprehensive revenue
            r'Net Revenue'         # Net form
        ]
        return self._get_standardized_concept_value('income', patterns, period_offset)

    def get_net_income(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get net income from the income statement using standardized XBRL concepts.

        Concept-based lookup runs first so the canonical
        ``us-gaap:NetIncomeLoss`` is preferred over rows that happen to be
        labeled "Net income ..." (e.g. noncontrolling-interest lines).

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Net income attributable to the parent if found, None otherwise.
            Where the statement files only consolidated profit (us-gaap or
            IFRS ProfitLoss) and a noncontrolling-interest row, the parent
            amount is ProfitLoss less that row; with no such row, ProfitLoss.

        Example:
            >>> company = Company('AAPL')
            >>> financials = company.get_financials()
            >>> net_income = financials.get_net_income()
        """
        # First try concept-based search using standardization mappings.
        # 'Net Income' covers us-gaap_NetIncome / us-gaap_NetIncomeLoss (the
        # parent-attributable line for US GAAP filers reporting NCI); IFRS
        # files the same line as ProfitLossAttributableToOwnersOfParent.
        result = self._get_standardized_concept_by_xbrl(
            'income',
            ['Net Income', 'ifrs-full_ProfitLossAttributableToOwnersOfParent'],
            period_offset
        )
        if result is not None:
            return result

        # 'Profit or Loss' (us-gaap_ProfitLoss, ifrs-full_ProfitLoss) is
        # consolidated profit, INCLUDING the noncontrolling interest's share.
        # Returned as is, it overstated parent net income by that share (gh
        # #1688): Caterpillar's FY2025 10-K files ProfitLoss $8,882M and NCI
        # $(2)M, so its parent amount is $8,884M; Interactive Brokers' Q2 2026
        # 10-Q returned $1,338M for $312M; Toyota's 20-F returned ifrs
        # ProfitLoss over the owners-of-parent line above. ProfitLoss less the
        # NCI rows is NetIncomeLoss by definition (ASC 810-10-50-1A), the line
        # the first lookup prefers; preferred dividends are not taken out.
        result = self._get_standardized_concept_by_xbrl('income', ['Profit or Loss'], period_offset)
        if result is not None:
            return result - self._noncontrolling_interest_share(period_offset)

        # Fallback to label-based search for filers whose concept isn't in
        # the standardization map. Includes 'Net Loss' variants (filer reporting
        # a loss labels the row "Net loss attributable to ...") and 'Profit/Loss'
        # for IFRS labels like "Profit (loss) for the year". Every pattern
        # excludes the noncontrolling-interest row, and the continuing and
        # discontinued operations rows: "Net income (loss) from continuing
        # operations" sits above the bottom line and differs from it by
        # discontinued operations, net of tax (gh #1663).
        not_net_income = r'^(?!.*(?:non-?\s?controlling|minority|continuing|discontinued))'
        patterns = [not_net_income + pattern for pattern in (
            r'.*Net Income$',
            r'Net Income',
            r'Net Loss',
            r'.*Net Income.*Common',
            r'.*Net Income.*Shareholders',
            r'.*Net Loss.*Common',
            r'.*Net Loss.*Shareholders',
            r'.*Net Earnings',
            r'.*Profit.*Loss',
        )]
        return self._get_standardized_concept_value('income', patterns, period_offset)

    # Each tier is one partition of the NCI share in net income, so the rows
    # within a tier sum to it. Tiers are never combined: a redeemability split
    # and an operations split each add up to the whole share.
    _NCI_TOTAL = ('us-gaap_NetIncomeLossAttributableToNoncontrollingInterest',
                  'ifrs-full_ProfitLossAttributableToNoncontrollingInterests')
    _NCI_REIT_REDEEMABLE = ('us-gaap_NoncontrollingInterestInNetIncomeLossOperatingPartnershipsRedeemable',
                            'us-gaap_NoncontrollingInterestInNetIncomeLossOtherNoncontrollingInterestsRedeemable',
                            'us-gaap_NoncontrollingInterestInNetIncomeLossPreferredUnitHoldersRedeemable')
    _NCI_BY_OPERATIONS = ('us-gaap_IncomeLossFromContinuingOperationsAttributableToNoncontrollingEntity',
                          'us-gaap_IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToNoncontrollingInterest')

    def _noncontrolling_interest_share(self, period_offset: int = 0) -> Union[int, float]:
        """The income statement's profit attributable to noncontrolling interests, 0 if none.

        Tried in order, first tier present wins:
        1. a total row (us-gaap or IFRS);
        2. the redeemability split: nonredeemable plus redeemable, where the
           redeemable part is its total row or, failing that, the REIT
           holder rows (operating partnership, other partnerships, preferred
           units) that compose it (Sempra files $141M and $4M);
        3. the operations split: continuing plus discontinued operations.
        """
        def value(concept):
            return self._get_standardized_concept_by_xbrl('income', [concept], period_offset)

        def tier_sum(concepts):
            values = [v for v in (value(c) for c in concepts) if v is not None]
            return sum(values) if values else None

        total = self._get_standardized_concept_by_xbrl('income', list(self._NCI_TOTAL), period_offset)
        if total is not None:
            return total

        nonredeemable = value('us-gaap_NetIncomeLossAttributableToNonredeemableNoncontrollingInterest')
        redeemable = value('us-gaap_NetIncomeLossAttributableToRedeemableNoncontrollingInterest')
        if redeemable is None:
            redeemable = tier_sum(self._NCI_REIT_REDEEMABLE)
        if nonredeemable is not None or redeemable is not None:
            return (nonredeemable or 0) + (redeemable or 0)

        return tier_sum(self._NCI_BY_OPERATIONS) or 0

    def get_operating_income(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get operating income from the income statement using standardized XBRL concepts.

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Operating income value if found, None otherwise

        Example:
            >>> company = Company('AAPL')
            >>> financials = company.get_financials()
            >>> operating_income = financials.get_operating_income()
        """
        # First try concept-based search using standardization mappings
        result = self._get_standardized_concept_by_xbrl(
            'income',
            ['Operating Income'],
            period_offset
        )
        if result is not None:
            return result

        # Label fallback for an operating subtotal on an unmapped concept. Both
        # ends are anchored. r'Income.*Operations' matched "Income from
        # continuing operations before income taxes", so IBM's FY2024 10-K,
        # which presents no operating subtotal, returned its $5.797B pretax
        # income (gh #1664); and an unanchored r'Operating Income$' matched
        # banks' "Other operating income" and "Non-operating income". Pretax
        # and continuing-operations income are different measures; a filing
        # without an operating subtotal returns None, as banks already do.
        # The amount is one or more of income/loss/profit/earnings in any sign
        # ordering ("Income (loss)", "(Loss) income", "income/(loss)") with an
        # optional ", net"; nothing else may follow it, so "... before income
        # taxes" never matches.
        amount = r'(?:\(?(?:Income|Loss|Profit|Earnings)\)?[\s/]*)+'
        net = r'(?:,?\s*net)?\s*$'
        patterns = [
            r'^Operating\s+' + amount + net,
            r'^' + amount + r'From Operations' + net,
        ]
        return self._get_standardized_concept_value('income', patterns, period_offset)

    def get_total_assets(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get total assets from the balance sheet using standardized labels.

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Total assets value if found, None otherwise

        Example:
            >>> company = Company('AAPL')
            >>> financials = company.get_financials()
            >>> total_assets = financials.get_total_assets()
        """
        # Identify the concept, not the filer's prose, as get_total_liabilities
        # does. The label path alone returned the current-assets subtotal
        # (gh #1667): when the us-gaap:Assets row is labeled "Assets" or
        # "Total consolidated assets", neither "Total Assets" pattern matches and
        # the old r'Assets$' fallback hit "Total current assets", the first
        # such row. NovaGold's 10-Q for 2026-08-31 returned $349.8M against a
        # filed total of $573.3M.
        value = self._get_standardized_concept_by_xbrl(
            'balance', ['Total Assets'], period_offset)
        if value is not None:
            return value

        # Label fallback for a filer whose total is present but unmapped,
        # anchored at both ends so that no subtotal ("Total current assets",
        # "Total other assets") can match.
        patterns = [
            r'^Total Assets$',
            r'^Assets$',
        ]
        return self._get_standardized_concept_value('balance', patterns, period_offset)

    def derive_total_liabilities(self, period_offset: int = 0) -> LiabilityDerivation:
        """
        Reconstruct a missing US GAAP liabilities total from the filed balance sheet.
        Sum independent liability components and reconcile against assets less
        consolidated equity and any separately presented temporary equity.
        Raise LiabilityDerivationError with a reason if the filing already
        reports the total or the two calculations cannot be reconciled.
        """
        if type(period_offset) is not int or period_offset < 0:
            raise LiabilityDerivationError("invalid-period-offset", str(period_offset))
        role, rendered, frame = self._derivation_balance_sheet()
        _, period = _select_period_column(rendered, frame, period_offset)
        if not period or period["period_type"] != "instant":
            raise LiabilityDerivationError("missing-period", str(period_offset))
        end = period["end_date"]
        # Reuse this exact frame for both filed-total lookup paths. Restore any
        # enclosing metrics-call memo even when the derivation is refused.
        previous_memo = self._statement_frame_memo
        self._statement_frame_memo = {"balance": (rendered, frame)}
        try:
            if self.get_total_liabilities(period_offset) is not None:
                raise LiabilityDerivationError("already-reported", end)
        finally:
            self._statement_frame_memo = previous_memo
        return derive_from_balance_sheet(self.xb, role, end, self._accession)

    def _derivation_balance_sheet(self):
        """Select one role and use it for rendering and calculation inputs."""
        try:
            statement = self.balance_sheet()
            if statement is None:
                raise LiabilityDerivationError("missing-balance-sheet", "No filed balance sheet")
            role = statement.role_or_type
            if role not in self.xb.calculation_trees and not role.startswith("http"):
                _, role, _ = self.xb.find_statement(role)
            if not role:
                raise LiabilityDerivationError("missing-balance-sheet", "No balance-sheet role")
            # Pin the selected role instead of resolving the canonical type again.
            rendered = self.xb.render_statement(role, standard=True)
            if rendered is None:
                raise LiabilityDerivationError("missing-balance-sheet", role)
            return role, rendered, rendered.to_dataframe(presentation=False)
        except LiabilityDerivationError:
            raise
        except Exception as error:
            raise LiabilityDerivationError("render-failed", str(error)) from error

    def get_total_liabilities(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get total liabilities from the balance sheet using standardized labels.

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Total liabilities value if found, None otherwise. A filing that
            reports no liabilities total returns None rather than a substitute.
        """
        # Identify the concept, not the filer's prose. The label path alone
        # returned liabilities AND equity as liabilities (gh #1279): its
        # r'Liabilities$' pattern matches "TOTAL LIABILITIES AND SHAREHOLDERS'
        # EQUITY", which is what a balance sheet carries when it reports no
        # standalone us-gaap:Liabilities total. NIKE's FY2026 10-K returned
        # $38.410B — its total assets — so debt_to_assets came back as exactly
        # 1.0 against an actual 0.613. AMZN, WMT, T, DIS, KO and ORCL did the
        # same; JPMorgan did not, because it files the standalone total.
        value = self._get_standardized_concept_by_xbrl(
            'balance', ['Total Liabilities'], period_offset)
        if value is not None:
            return value

        # Label fallback for a filer whose total is present but unmapped. Both
        # patterns are anchored at BOTH ends: '^Total Liabilities' alone still
        # matches the combined caption, so anchoring only the start would
        # reintroduce the same defect one pattern later.
        patterns = [
            r'^Total Liabilities$',
            r'^Liabilities$',
        ]
        return self._get_standardized_concept_value('balance', patterns, period_offset)

    def get_stockholders_equity(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get stockholders' equity from the balance sheet using standardized labels.

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Stockholders' equity attributable to the parent if found; equity
            including noncontrolling interest when that is the only total
            filed; None otherwise. A deficit is negative.
        """
        # Identify the concept, not the filer's prose, as get_total_liabilities
        # does. The label path alone returned the liabilities-and-equity total
        # (gh #1659): r'Total.*Stockholders.*Equity' matches "Total liabilities
        # and stockholders' equity (deficit)", so American Airlines' FY2025
        # 10-K returned $61.774B -- its total assets -- for a $3.727B deficit.
        # NovaGold labels its us-gaap:StockholdersEquity row "Equity,
        # Attributable to Parent", which no pattern matched, so it got None.
        # The parent-attributable total comes first; the NCI-inclusive total is
        # the answer only when the filing has no parent total (#1442).
        # IFRS (IAS 1.54(q)-(r)) splits equity the same way: Shell's FY2025
        # 20-F files EquityAttributableToOwnersOfParent $174.392B beside
        # Equity (total, with NCI) $175.319B.
        value = self._get_standardized_concept_by_xbrl(
            'balance',
            ["Total Stockholders' Equity",
             'ifrs-full_EquityAttributableToOwnersOfParent',
             'us-gaap_StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest',
             'ifrs-full_Equity'],
            period_offset)
        if value is not None:
            return value

        # Label fallback for a filer whose total is present but unmapped.
        # Anchored at the start and excluding any caption that also names
        # liabilities, so the combined total can never match.
        patterns = [
            r'^Total (?!.*Liabilit)(?!.*Noncontrolling).*(?:Stockholders|Shareholders).*(?:Equity|Deficit)',
            r'^(?:Stockholders|Shareholders)\W*\s(?:Equity|Deficit)$',
            r'^Total (?!.*Liabilit).*Equity$',
            r'^Equity$',
        ]
        return self._get_standardized_concept_value('balance', patterns, period_offset)

    def get_operating_cash_flow(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get operating cash flow from the cash flow statement using standardized XBRL concepts.

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Operating cash flow value if found, None otherwise
        """
        # Concept first, as get_revenue and get_capital_expenditures already do.
        # The label patterns below are written against the STANDARDIZED
        # vocabulary, so a filer whose own wording differs never reaches any of
        # them: Apple writes "Cash generated by operating activities" and matched
        # none of the five, so this returned None for Apple entirely (GH #1083).
        # Which of those five a filer happens to hit is an accident of house
        # style; the XBRL concept is the same for all of them.
        # IFRS files the same total as CashFlowsFromUsedInOperatingActivities,
        # which the mapping does not carry; Shell ("Cash flow from operating
        # activities") and BP matched no label pattern and got None (gh #1785).
        #
        # The 'Net Cash from Operating Activities' mapping also carries the
        # continuing-operations element, which is the total only when there is
        # no discontinued operating cash to add to it. On SEC's CY2025 frames 95
        # filers report the continuing element without a total, and 88 of them
        # also report discontinued operating cash (GH #1452). So a reported
        # total wins, and the continuing figure answers only when the statement
        # has no discontinued operating cash for the same period.
        # The family is searched as explicit concepts, in the mapping's sorted
        # order, so that the continuing element can be held back.
        from edgar.xbrl.standardization import get_default_store
        totals = [concept for concept in
                  sorted(get_default_store().mappings.get('Net Cash from Operating Activities', []))
                  if concept != _CONTINUING_OPERATING_CASH]
        result = self._get_standardized_concept_by_xbrl(
            'cashflow',
            totals + ['ifrs-full_CashFlowsFromUsedInOperatingActivities'],
            period_offset
        )

        if result is not None:
            return result

        if not self._reports_discontinued_operating_cash(period_offset):
            result = self._get_standardized_concept_by_xbrl(
                'cashflow', [_CONTINUING_OPERATING_CASH], period_offset)
            if result is not None:
                return result

        # Fallback to label-based search, for statements where the concept is
        # absent or unmapped — a custom extension tag, or an IFRS filer outside
        # the mapping set. Continuing- and discontinued-operations rows are not
        # the total: the standardized label of the continuing element is "Net
        # Cash from Operating Activities", and a discontinued row such as "Net
        # cash used in operating activities of discontinued operations" matches
        # the last pattern, so both are excluded by concept and by label.
        patterns = [
            r'^Net Cash from Operating',          # Most specific - matches "Net Cash from Operating Activities"
            r'^Net Cash Provided by Operating',   # Alternative phrasing
            r'Net Cash.*Operating Activities$',   # Anchored to end
            r'Operating.*Cash.*Flow',
            r'Net Cash.*Operations$',             # Avoid matching "adjustments to reconcile..."
        ]
        return self._get_standardized_concept_value(
            'cashflow', patterns, period_offset,
            exclude_concepts=r'ContinuingOperations|DiscontinuedOperations',
            exclude_labels=r'continuing operations|discontinued operations')

    def _reports_discontinued_operating_cash(self, period_offset: int = 0) -> bool:
        """True when the cash flow statement has discontinued operating cash for the period.

        The period is the column ``period_offset`` selects, the one the
        operating-cash lookups answer for. A row that is present but empty for
        that column does not count, and neither does a reported zero: with
        nothing discontinued, continuing operations are the whole (GH #1452).
        """
        if self.xb is None:
            return False
        try:
            rendered, df = self._render_statement_frame('cashflow')
            if df is None or df.empty or 'concept' not in df.columns:
                return False
            column, _ = _select_period_column(rendered, df, period_offset)
            if column is None:
                return False
            local = df['concept'].astype(str).str.split(r'[_:]', n=1).str[-1]
            rows = df[local.str.contains(_DISCONTINUED_OPERATING_CASH, case=False, regex=True, na=False)]
            values = pd.to_numeric(rows[column], errors='coerce')
            return bool((values.notna() & (values != 0)).any())
        except Exception as e:
            log.debug(f"Error reading discontinued operating cash: {e}")
            return False

    def get_free_cash_flow(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Calculate free cash flow (Operating Cash Flow - Capital Expenditures).

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Free cash flow if both components found, None otherwise
        """
        operating_cf = self.get_operating_cash_flow(period_offset)
        capex = self.get_capital_expenditures(period_offset)

        if operating_cf is not None and capex is not None:
            # CapEx is usually negative, so we subtract it (making FCF = OCF - |CapEx|)
            return operating_cf - abs(capex)
        return None

    def get_capital_expenditures(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get capital expenditures from the cash flow statement using standardized XBRL concepts.

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        The basis is the investing-activities line for cash paid to acquire
        property, plant and equipment (with intangibles where the filer reports
        them as one line, as IFRS allows). It is not a broader "cash capital
        expenditure" subtotal that adds investments in joint ventures or
        securities (Shell's), and never a noncash accrual.

        Returns:
            Capital expenditures as a filed magnitude if found, None otherwise
        """
        # First try concept-based search using standardization mappings, then
        # the IFRS purchase lines the mapping does not carry: TSMC's 20-F
        # captions its row just "Property, plant and equipment" under
        # "Acquisitions of", which no label pattern can safely match (gh #1785).
        result = self._get_standardized_concept_by_xbrl(
            'cashflow',
            ['Payments for Property, Plant and Equipment',
             'ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities',
             'ifrs-full_PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwill'
             'InvestmentPropertyAndOtherNoncurrentAssets',
             # Shell's "Capital expenditure" line
             'ifrs-full_PurchaseOfOtherLongtermAssetsClassifiedAsInvestingActivities'],
            period_offset
        )

        if result is not None:
            return result

        # Label fallback for a cash capex row on an unmapped concept. It must
        # never return the supplemental noncash disclosure on the same
        # statement: the unanchored r'Capital Expenditures' matched "Capital
        # expenditures in accounts payable" (us-gaap
        # CapitalExpendituresIncurredButNotYetPaid), which the display layer
        # can also label plain "Capital Expenditures" (gh #1660). Thor's FY2026
        # 10-K returned $6.3M for $152.4M of purchases, and Essential
        # Utilities' free cash flow came out +$440M instead of -$73M. Noncash
        # concepts are excluded by name, accrual captions by label, and the
        # patterns are anchored at the start.
        not_noncash = r'^(?!.*(?:accounts payable|accrued|unpaid|not yet paid|non-?cash|incurred))'
        patterns = [not_noncash + pattern for pattern in (
            r'Capital Expenditures?(?:,? net\b.*)?$',   # "..., net of grants"
            r'(?:Purchases?|Additions?|Acquisitions?|Payments?|Expenditures?) (?:of|to|for|on) '
            r'(?:property|fixed assets|capital expenditures?)',   # MSFT: "Additions to property and equipment"
            r'Property,? plant,? and equipment additions',
            r'Capex',
        )]
        return self._get_standardized_concept_value(
            'cashflow', patterns, period_offset,
            exclude_concepts=r'IncurredButNotYetPaid|NonCash')

    def get_current_assets(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get current assets from the balance sheet using standardized labels.

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Current assets value if found, None otherwise. An unclassified
            balance sheet has no current total and returns None.
        """
        # Identify the concept, not the filer's prose, as get_total_assets
        # does. The label path alone returned a company subtotal placed above
        # the real total (gh #1661): r'Total Current Assets' matched "Total
        # current assets before funds held for clients", so ADP's FY2026 10-K
        # returned $8.603B against a filed us-gaap:AssetsCurrent of $52.561B.
        value = self._get_standardized_concept_by_xbrl(
            'balance', ['Total Current Assets'], period_offset)
        if value is not None:
            return value

        # Label fallback for a filer whose total is present but unmapped,
        # anchored at both ends so no subtotal or component matches.
        patterns = [
            r'^Total Current Assets$',
            r'^Current Assets,? Total$',
            r'^Assets,? Current,? Total$',
        ]
        return self._get_standardized_concept_value('balance', patterns, period_offset)

    def get_current_liabilities(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get current liabilities from the balance sheet using standardized labels.

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Current liabilities value if found, None otherwise. An unclassified
            balance sheet has no current total and returns None.
        """
        # Concept first, for the reason given in get_current_assets (gh #1661):
        # ADP's "Total current liabilities before client funds obligations"
        # ($5.609B) sat above its filed us-gaap:LiabilitiesCurrent ($50.025B).
        value = self._get_standardized_concept_by_xbrl(
            'balance', ['Total Current Liabilities'], period_offset)
        if value is not None:
            return value

        patterns = [
            r'^Total Current Liabilities$',
            r'^Current Liabilities,? Total$',
            r'^Liabilities,? Current,? Total$',
        ]
        return self._get_standardized_concept_value('balance', patterns, period_offset)

    def _get_concept_value(self, statement_type: str, concept_patterns: List[str], period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Helper method to extract values by XBRL concept name (not label).

        This is more reliable than label-based search for concepts like shares outstanding
        where the display label varies by company but the XBRL concept is standardized.

        Args:
            statement_type: Type of statement ('income', 'balance', 'cashflow')
            concept_patterns: List of concept name patterns to search for (case-insensitive regex)
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            The concept value if found, None otherwise
        """
        if self.xb is None:
            return None

        try:
            rendered, df = self._render_statement_frame(statement_type)
            if df is None:
                return None

            if df.empty or 'concept' not in df.columns:
                return None

            # Drop abstract rows, as the two sibling helpers already do. An
            # abstract row is a heading: it never carries a value, and it sorts
            # ABOVE the row it introduces. A filing that presents
            # WeightedAverageNumberOfSharesOutstandingBasicAbstract over
            # WeightedAverageNumberOfSharesOutstandingBasic — Auburn National's
            # 10-K does — otherwise matched the heading first and reported no
            # shares at all (gh #1291).
            if 'abstract' in df.columns:
                df = df[~df['abstract']].copy()

            # Get available period columns, ordered most-recent-first by period
            # metadata (positional df order is not recency-sorted — GH #885).
            # Invariant across patterns, so it is resolved once.
            period_col, period = _select_period_column(rendered, df, period_offset)
            if period_col is None:
                return None

            # Find the concept using pattern matching on concept column
            for pattern in concept_patterns:
                matches = df[df['concept'].str.contains(pattern, case=False, na=False)]
                if matches.empty:
                    continue

                # Try each matching ROW before moving to the next pattern.
                # Reading only matches.iloc[0] and then falling through to the
                # next pattern skipped the populated rows behind an empty first
                # match, which is the other half of gh #1291 and how the two
                # siblings already behave.
                for idx in range(len(matches)):
                    value = matches.iloc[idx][period_col]

                    # Skip empty/NA values
                    if pd.isna(value) or value == '':
                        continue

                    # Convert to numeric
                    try:
                        number = float(value) if '.' in str(value) else int(value)
                    except (ValueError, TypeError):
                        continue
                    self._note_source_period(period)
                    return number

            return None

        except Exception as e:
            log.debug(f"Error getting concept value: {e}")
            return None

    def get_shares_outstanding_basic(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get weighted average basic shares outstanding from the income statement.

        This returns the weighted average number of basic shares outstanding used
        in computing basic earnings per share (EPS).

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Basic shares outstanding if found, None otherwise

        Example:
            >>> company = Company('AAPL')
            >>> financials = company.get_financials()
            >>> shares = financials.get_shares_outstanding_basic()
            >>> print(f"Basic shares: {shares:,.0f}")

            >>> # Get previous period
            >>> prev_shares = financials.get_shares_outstanding_basic(period_offset=1)

            >>> # Also works with quarterly financials
            >>> quarterly = company.get_quarterly_financials()
            >>> q_shares = quarterly.get_shares_outstanding_basic()
        """
        # Search by XBRL concept name - more reliable than label matching.
        # Only weighted-average (duration) counts qualify. An ending or opening
        # CommonStockSharesOutstanding count is not the EPS denominator, so it is
        # no longer used as a fallback (GH #1672).
        concept_patterns = [
            r'WeightedAverageNumberOfSharesOutstandingBasic',
            # A filer whose basic and diluted counts are the same (a loss year, or
            # no dilutive securities) tags one row with the combined element, whose
            # us-gaap name has a singular "Share" that no plural pattern matches
            # (gh #1668: 10x Genomics' FY2019 10-K got None for 39,091,366; GH #1672).
            r'WeightedAverageNumberOfShareOutstandingBasicAndDiluted',
        ]
        return self._get_concept_value('income', concept_patterns, period_offset)

    def get_shares_outstanding_diluted(self, period_offset: int = 0) -> Optional[Union[int, float]]:
        """
        Get weighted average diluted shares outstanding from the income statement.

        This returns the weighted average number of diluted shares outstanding used
        in computing diluted earnings per share (EPS). Diluted shares include the
        effect of stock options, convertible securities, and other dilutive instruments.

        Args:
            period_offset: Which period to get (0=most recent, 1=previous, etc.)

        Returns:
            Diluted shares outstanding if found, None otherwise

        Example:
            >>> company = Company('AAPL')
            >>> financials = company.get_financials()
            >>> diluted_shares = financials.get_shares_outstanding_diluted()
            >>> print(f"Diluted shares: {diluted_shares:,.0f}")

            >>> # Compare basic vs diluted
            >>> basic = financials.get_shares_outstanding_basic()
            >>> diluted = financials.get_shares_outstanding_diluted()
            >>> dilution = (diluted - basic) / basic * 100 if basic else None
            >>> print(f"Dilution effect: {dilution:.2f}%")
        """
        # Search by XBRL concept name - more reliable than label matching
        concept_patterns = [
            r'WeightedAverageNumberOfDilutedSharesOutstanding',
            r'WeightedAverageNumberOfSharesOutstandingDiluted',  # Alternative naming
            # One count serving as both denominators (gh #1668, GH #1672); see the basic getter.
            r'WeightedAverageNumberOfShareOutstandingBasicAndDiluted',
        ]
        return self._get_concept_value('income', concept_patterns, period_offset)

    def get_financial_metrics(self, *, include_periods: bool = False) -> Dict[str, Any]:
        """
        Get a dictionary of common financial metrics using standardized labels.

        Each statement's value comes from its own current column, so the metrics
        need not share one period. On a 10-Q, quarterly filing access does not
        make every metric quarterly: income figures usually cover the three
        months while the cash flow statement covers the year to date, and
        balance sheet figures are at the quarter-end date. Pass
        ``include_periods=True`` to see the dates of each value before you
        combine two of them.

        Args:
            include_periods: Keyword-only. When True, the result carries one
                more key, ``periods``, mapping every metric key to the period its
                value came from, or None. A descriptor is
                ``{"period_type": "duration" | "instant", "start_date":
                "YYYY-MM-DD" (None for an instant), "end_date": "YYYY-MM-DD"}``.
                A metric with no value has a None period; a value whose period
                cannot be stated with certainty keeps its value with a None
                period. ``free_cash_flow`` carries a period only when operating
                cash flow and capital expenditures share the exact same start
                and end; the two ratios only when their inputs share the same
                instant. The metric values are the same either way.

        Returns:
            Dictionary of the 15 metrics below (numbers, or None when not
            available), plus ``periods`` when requested. Two keys are ratios
            computed from the others:

            - ``current_ratio``: ``current_assets / current_liabilities``.
            - ``debt_to_assets``: ``total_liabilities / total_assets``, a
              fraction (0.82 means 82%). The numerator is all liabilities
              (``us-gaap:Liabilities``), including payables, deferred revenue,
              lease and tax liabilities, not only borrowings. For a
              borrowings-only ratio, divide the filing's debt concepts by
              ``total_assets``.

        Example:
            >>> company = Company('AAPL')
            >>> financials = company.get_financials()
            >>> metrics = financials.get_financial_metrics()
            >>> print(f"Revenue: ${metrics.get('revenue', 'N/A'):,}")

            >>> # Compare two values only when their periods match exactly
            >>> metrics = financials.get_financial_metrics(include_periods=True)
            >>> metrics['periods']['operating_cash_flow']   # dates of the latest 10-K's year
            {'period_type': 'duration', 'start_date': 'YYYY-MM-DD', 'end_date': 'YYYY-MM-DD'}
        """
        # Every getter below funnels into _render_statement_frame(), which without
        # this memo re-rendered and re-converted the same three statements once per
        # getter. Installed here and discarded in the finally, so no rendering
        # outlives the call that produced it.
        self._statement_frame_memo = {}
        try:
            return self._collect_financial_metrics(include_periods)
        finally:
            self._statement_frame_memo = None
            self._period_trace = None

    def _traced_metric(self, getter) -> tuple:
        """Call one metric getter and return ``(value, period)`` (GH #1656).

        The period is the one every lookup that contributed to the value read
        from, or None when the value is None or those periods differ or are
        unknown. Free cash flow traces both operating cash flow and capex, so it
        gets a period only when the two share it exactly.
        """
        self._period_trace = []
        try:
            value = getter()
            trace = self._period_trace
        finally:
            self._period_trace = None
        return value, (None if value is None else _common_period(trace))

    def _collect_financial_metrics(self, include_periods: bool = False) -> Dict[str, Any]:
        """The body of get_financial_metrics(), run with the per-call memo installed."""
        getters = (
            # Income Statement Metrics
            ('revenue', self.get_revenue),
            ('operating_income', self.get_operating_income),
            ('net_income', self.get_net_income),
            # Balance Sheet Metrics
            ('total_assets', self.get_total_assets),
            ('total_liabilities', self.get_total_liabilities),
            ('stockholders_equity', self.get_stockholders_equity),
            ('current_assets', self.get_current_assets),
            ('current_liabilities', self.get_current_liabilities),
            # Cash Flow Metrics
            ('operating_cash_flow', self.get_operating_cash_flow),
            ('capital_expenditures', self.get_capital_expenditures),
            ('free_cash_flow', self.get_free_cash_flow),
            # Share Metrics
            ('shares_outstanding_basic', self.get_shares_outstanding_basic),
            ('shares_outstanding_diluted', self.get_shares_outstanding_diluted),
        )
        metrics = {}
        periods = {}
        for key, getter in getters:
            if include_periods:
                metrics[key], periods[key] = self._traced_metric(getter)
            else:
                metrics[key] = getter()

        # Calculate basic ratios if we have the data
        for key, numerator, denominator in (('current_ratio', 'current_assets', 'current_liabilities'),
                                            ('debt_to_assets', 'total_liabilities', 'total_assets')):
            metrics[key] = None
            if metrics[numerator] and metrics[denominator]:
                try:
                    metrics[key] = metrics[numerator] / metrics[denominator]
                except (TypeError, ZeroDivisionError):
                    metrics[key] = None
            if include_periods:
                period = _common_period([periods[numerator], periods[denominator]])
                instant = period is not None and period['period_type'] == 'instant'
                periods[key] = period if (metrics[key] is not None and instant) else None

        if include_periods:
            metrics['periods'] = periods
        return metrics

    def __str__(self):
        """Concise string representation for LLMs and logging."""
        if self.xb is None:
            return "Financials(No data)"

        info = self.xb.entity_info
        name = info.get('entity_name', 'Unknown')
        ticker = info.get('ticker', '')
        doc_type = info.get('document_type', '')
        fiscal_year = info.get('fiscal_year', '')
        fiscal_period = info.get('fiscal_period', '')

        # Build period string (e.g., "FY2025" or "Q3 2025")
        period_str = f"{fiscal_period}{fiscal_year}" if fiscal_period and fiscal_year else ""

        # Fact count
        fact_count = len(self.xb.facts) if self.xb.facts else 0

        parts = [name]
        if ticker:
            parts.append(f"[{ticker}]")
        if doc_type:
            parts.append(doc_type)
        if period_str:
            parts.append(period_str)
        parts.append(f"• {fact_count:,} facts")

        return f"Financials({' '.join(parts)})"

    def get_currency_symbol(self) -> str:
        """
        Get the reporting currency symbol for this filing.

        Detects the most common monetary unit from the XBRL units dict.
        Returns '$' as default if currency cannot be determined.
        """
        if self.xb is None:
            return "$"
        try:
            from collections import Counter
            from edgar.xbrl.core import get_currency_symbol as _get_sym
            # Count currency measures across all unit definitions
            currencies = Counter()
            for unit_info in self.xb.units.values():
                if unit_info.get('type') == 'simple':
                    measure = unit_info.get('measure', '')
                    if measure.startswith('iso4217:'):
                        currencies[measure] += 1
            if currencies:
                most_common = currencies.most_common(1)[0][0]
                return _get_sym(most_common)
        except Exception:
            pass
        return "$"

    def to_context(self) -> str:
        """
        Return context string for LLMs with available actions.

        This guides AI agents on what they can do with this Financials object,
        focusing on the high-level Financials API rather than raw XBRL access.
        """
        if self.xb is None:
            return "Financials: No data available"

        info = self.xb.entity_info
        name = info.get('entity_name', 'Unknown')
        ticker = info.get('ticker', '')
        doc_type = info.get('document_type', '')
        fiscal_year = info.get('fiscal_year', '')
        fiscal_period = info.get('fiscal_period', '')

        ticker_part = f" [{ticker}]" if ticker else ""
        period_str = f"{fiscal_period}{fiscal_year}" if fiscal_period and fiscal_year else ""

        lines = [
            f"Financials: {name}{ticker_part} {doc_type} {period_str}".strip(),
            "",
            "AVAILABLE STATEMENTS:",
            "  financials.income_statement()",
            "  financials.balance_sheet()",
            "  financials.cash_flow_statement()",
            "  financials.statement_of_equity()",
            "  financials.comprehensive_income()",
            "",
            "QUICK METRICS (returns value or None):",
            "  financials.get_revenue()",
            "  financials.get_operating_income()",
            "  financials.get_net_income()",
            "  financials.get_total_assets()",
            "  financials.get_stockholders_equity()",
            "  financials.get_operating_cash_flow()",
            "  financials.get_free_cash_flow()",
            "",
            "ALL METRICS:",
            "  financials.get_financial_metrics()  # Dict with 14 metrics + ratios",
        ]

        return "\n".join(lines)

    def __rich__(self):
        if self.xb is None:
            return "No XBRL data available"
        return self.xb.__rich__()

    def __repr__(self):
        return repr_rich(self.__rich__())


class MultiFinancials:
    """
    Merges the financial statements from multiple periods into a single financials.
    """

    def __init__(self, xbs: XBRLS):
        self.xbs = xbs

    @classmethod
    def extract(cls, filings) -> "MultiFinancials":
        return cls(XBRLS.from_filings(filings))

    def balance_sheet(self, view: ViewType = None) -> Optional[StitchedStatement]:
        return self.xbs.statements.balance_sheet(view=view)

    def income_statement(self, view: ViewType = None, *,
                         include_quarterly: bool = False) -> Optional[StitchedStatement]:
        """The stitched income statement.

        Args:
            view: StatementView controlling dimensional filtering.
            include_quarterly: If True, also show the discrete quarter each 10-Q
                reports next to its year-to-date column (GH #780, #1783). Quarters
                are taken as filed, never derived. Default False: YTD/annual only.
        """
        return self.xbs.statements.income_statement(view=view, include_quarterly=include_quarterly)

    def cash_flow_statement(self, view: ViewType = None, *,
                            include_quarterly: bool = False) -> Optional[StitchedStatement]:
        """The stitched cash flow statement. ``include_quarterly`` as on ``income_statement``."""
        return self.xbs.statements.cash_flow_statement(view=view, include_quarterly=include_quarterly)

    def __rich__(self):
        return self.xbs.__rich__()

    def __repr__(self):
        return repr_rich(self.__rich__())
