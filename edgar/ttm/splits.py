"""Stock split detection and adjustment utilities.

Provides functions for detecting stock splits from SEC filings and
retroactively adjusting per-share metrics and share counts.
"""
import math
from collections import defaultdict
from dataclasses import replace
from datetime import date
from statistics import median
from typing import Any, Dict, List, Optional

from edgar.entity.models import FinancialFact
from edgar.ttm.calculator import MAX_SPLIT_DURATION_DAYS, MAX_SPLIT_LAG_DAYS


def _split_fact_priority(f: FinancialFact) -> int:
    """Return priority score for a split fact (lower is better).

    Prefers 8-K instant facts (most accurate effective date) over
    other instant facts, and instant facts over short-duration facts.
    """
    is_instant = f.period_start is None
    is_8k = f.form_type and f.form_type.startswith('8-K')
    if is_instant and is_8k:
        return 0  # Best: 8-K instant fact — period_end is the event date
    if is_instant:
        return 1  # Good: instant fact from 10-Q/10-K
    return 2      # Acceptable: short-duration fact


def _restated_share_ratio(facts: List[FinancialFact], split_date: date) -> Optional[float]:
    """Return how much share counts were multiplied by when restated for a split.

    Compares the last value filed up to ``split_date`` with the first one filed
    after it, for each share count reported on both sides. None if there is none.
    """
    before: Dict[tuple, tuple] = {}  # share count -> (filing date, value)
    after: Dict[tuple, tuple] = {}
    for f in facts:
        if str(f.unit).lower() != 'shares' or not f.numeric_value or f.numeric_value < 0:
            continue
        if not f.filing_date or not f.period_end or f.period_end > split_date:
            continue
        key = (f.concept, f.period_start, f.period_end)
        filed = (f.filing_date, f.numeric_value)
        if f.filing_date <= split_date:
            before[key] = max(before.get(key, filed), filed)
        elif (f.filing_date - split_date).days <= MAX_SPLIT_LAG_DAYS:
            after[key] = min(after.get(key, filed), filed)
    ratios = [after[key][1] / before[key][1] for key in before.keys() & after.keys()]
    return median(ratios) if ratios else None


def _resolve_conflicting_ratios(split_facts: List[FinancialFact], facts: List[FinancialFact]) -> List[FinancialFact]:
    """Keep one ratio per split date when filings disagree about it.

    A split has one ratio, so a second one on the same date is a filer's tagging
    error (KLAC: 10000 in the 10-K, 10 in the next 10-Q). Keep the ratio closest
    to the restated share counts, or the latest filed when none were restated.
    """
    by_date: Dict[date, List[FinancialFact]] = defaultdict(list)
    for f in split_facts:
        by_date[f.period_end].append(f)

    kept = []
    for split_date, group in by_date.items():
        ratios = sorted({f.numeric_value for f in group if f.numeric_value})
        if len(ratios) > 1:
            restated = _restated_share_ratio(facts, split_date)
            if restated:
                target = math.log(restated)
                ratio = min(ratios, key=lambda r: abs(math.log(r) - target))
            else:
                ratio = max(group, key=lambda f: f.filing_date or date.min).numeric_value
            group = [f for f in group if f.numeric_value == ratio]
        kept.extend(group)
    return kept


def detect_splits(facts: List[FinancialFact]) -> List[Dict[str, Any]]:
    """Detect stock splits from facts.

    Identifies 'StockSplitConversionRatio' facts and filters for valid
    split events (rejecting filing lags and long-duration aggregations).

    When multiple facts report the same split, prefers 8-K instant facts
    whose period_end reflects the actual effective date, over 10-Q/10-K
    facts whose period_end is the reporting period end.

    When filings give different ratios for the same date, keeps the one that
    agrees with the restated share counts, or else the latest filed.
    """
    split_facts = [f for f in facts if 'StockSplitConversionRatio' in f.concept]

    valid_facts = []
    for f in split_facts:
        # Normalize: Ratio > 1 implies forward split (e.g. 10). Adjust by dividing older values.
        if f.numeric_value is not None and f.numeric_value > 0 and f.period_end:
            # Filter out "historical echo" facts (e.g. 2023 10-K reporting a 2020 split)
            if f.filing_date:
                lag = (f.filing_date - f.period_end).days
                if lag > MAX_SPLIT_LAG_DAYS:
                    continue

            # Accept Instant facts OR short-duration facts
            # Instant: period_start is None (true event date)
            # Short duration: Split event reported for the month (e.g., NVDA May 2024 = 30 days)
            # Reject long durations: Comparative quarters/years (90+ days)
            if f.period_start is not None:
                duration_days = (f.period_end - f.period_start).days
                if duration_days > MAX_SPLIT_DURATION_DAYS:
                    continue

            valid_facts.append(f)

    # Group by (year, ratio) to deduplicate and pick the best date
    candidates: Dict[tuple, List[FinancialFact]] = defaultdict(list)
    for f in _resolve_conflicting_ratios(valid_facts, facts):
        candidates[(f.period_end.year, f.numeric_value)].append(f)

    # For each split event, pick the fact with the best date. Among facts of the
    # same kind, take the LATEST date: a filer tags one split on its
    # announcement and its effective date (GOOGL: 2022-02-01 and 2022-07-15),
    # and per-share facts filed in between are still on the pre-split basis.
    # Taking the first listed dated GOOGL's split by the announcement, so those
    # facts were never adjusted (GH #1696).
    splits = []
    for (_year, ratio), fact_group in candidates.items():
        best = min(fact_group, key=lambda f: (_split_fact_priority(f), -f.period_end.toordinal()))
        splits.append({
            'date': best.period_end,
            'ratio': ratio
        })
    splits.sort(key=lambda s: s['date'])
    return splits

def apply_split_adjustments(facts: List[FinancialFact], splits: List[Dict[str, Any]]) -> List[FinancialFact]:
    """Apply retrospective split adjustments to per-share and share-count facts.

    Adjusts:
    - Per-share metrics (EPS, Dividend/Share): Divided by cumulative ratio
    - Share counts (Shares Outstanding): Multiplied by cumulative ratio
    """
    adjusted_facts = []
    for f in facts:
        if not f.unit or f.numeric_value is None:
            adjusted_facts.append(f)
            continue

        unit_lower = str(f.unit).lower()
        concept_lower = f.concept.lower()

        # Identify adjustables
        # The entity-facts parser normalises SEC "USD/shares" to "USD per share",
        # so per-share must be recognised from the unit, not just the concept name.
        is_per_share = ('/share' in unit_lower or 'per share' in unit_lower
                        or 'earningspershare' in concept_lower)
        is_shares = 'shares' in unit_lower and not is_per_share

        if not (is_per_share or is_shares):
            adjusted_facts.append(f)
            continue

        # Calculate cumulative ratio
        # Apply all splits that occurred AFTER this fact's period_end
        cum_ratio = 1.0
        for s in splits:
            if s['date'] > f.period_end:
                # Check if finding is NOT restated (filing date < split)
                if not f.filing_date or f.filing_date <= s['date']:
                    cum_ratio *= s['ratio']

        if cum_ratio == 1.0:
            adjusted_facts.append(f)
            continue

        # Guard against invalid split ratios
        if cum_ratio <= 0:
            from edgar.core import log
            log.warning(f"Invalid cumulative split ratio {cum_ratio} for {f.concept}, skipping adjustment")
            adjusted_facts.append(f)
            continue

        # Apply adjustment
        if is_per_share:
            new_val = f.numeric_value / cum_ratio
        else: # is_shares
            new_val = f.numeric_value * cum_ratio

        # Clone and replace
        # Note: We depend on FinancialFact being a dataclass or having replace method
        try:
            new_f = replace(f,
                            value=new_val,
                            numeric_value=new_val,
                            calculation_context=f"split_adj_ratio_{cum_ratio:.2f}")
            adjusted_facts.append(new_f)
        except TypeError:
            # Fallback if replace doesn't work (non-dataclass object)
            adjusted_facts.append(f)

    return adjusted_facts
