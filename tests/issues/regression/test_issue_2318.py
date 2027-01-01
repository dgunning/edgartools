"""Regression test for GitHub Issue #2318.

``detect_splits`` keyed splits by (year, ratio), so two filings giving different
ratios for one split produced two splits, and ``apply_split_adjustments``
multiplied them. KLA's 10-for-1 split of 2026-06-11 is tagged 10000 in the 10-K
and 10 in the next 10-Q, a combined 100,000. One ratio per date is now kept: the
one that agrees with the restated share counts, or else the latest filed.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2318
"""
from datetime import date

import pytest

from edgar.entity.models import FinancialFact
from edgar.ttm import apply_split_adjustments, detect_splits

pytestmark = pytest.mark.regression


def _fact(concept, value, end, form, filed, unit="shares", start=None):
    return FinancialFact(concept=f"us-gaap:{concept}", taxonomy="us-gaap", label=concept, value=value,
                         numeric_value=float(value), unit=unit, period_start=start, period_end=end,
                         period_type="duration" if start else "instant", fiscal_year=end.year,
                         fiscal_period="FY", filing_date=filed, form_type=form)


def _ratio(value, end, form, filed):
    return _fact("StockholdersEquityNoteStockSplitConversionRatio1", value, end, form, filed, unit="pure")


# KLA Corp: 10-K 0000319201-25-000024, 10-K 0000319201-26-000027, 10-Q 0000319201-26-000034
KLAC_SPLIT = date(2026, 6, 11)
KLAC_RATIOS = [_ratio(10000, KLAC_SPLIT, "10-K", date(2026, 8, 6)),
               _ratio(10, KLAC_SPLIT, "10-Q", date(2026, 10, 29))]
KLAC_SHARES = [_fact("CommonStockSharesOutstanding", 132_023_000, date(2025, 6, 30), "10-K", date(2025, 8, 8)),
               _fact("CommonStockSharesOutstanding", 1_320_227_000, date(2025, 6, 30), "10-K", date(2026, 8, 6))]
KLAC_EPS = _fact("EarningsPerShareDiluted", 30.37, date(2025, 6, 30), "10-K", date(2025, 8, 8),
                 unit="USD per share", start=date(2024, 7, 1))


def test_kla_split_is_detected_once_and_applied_once():
    facts = KLAC_RATIOS + KLAC_SHARES + [KLAC_EPS]
    splits = detect_splits(facts)
    assert splits == [{"date": KLAC_SPLIT, "ratio": 10.0}]

    old_shares, restated_shares, eps = apply_split_adjustments(KLAC_SHARES + [KLAC_EPS], splits)
    # Before the fix: 13,202,300,000,000 shares and EPS of 0.0003037.
    assert old_shares.numeric_value == 1_320_230_000
    assert restated_shares.numeric_value == 1_320_227_000
    assert eps.numeric_value == pytest.approx(3.037)  # the 2026 10-K restates it as 3.04


def test_restated_share_counts_outrank_the_latest_filing():
    # McEwen Mining's 1-for-10 reverse split: the wrong ratio (1) is in the first and the
    # last filing. 10-K 0001558370-22-002910, 10-Q 0001558370-22-013067,
    # 10-Q 0001558370-22-016453, 10-K 0001558370-23-003621.
    split, year_end = date(2022, 7, 27), date(2021, 12, 31)
    facts = [_ratio(1, split, "10-Q", date(2022, 8, 10)),
             _ratio(0.1, split, "10-Q", date(2022, 11, 4)),
             _ratio(1, split, "10-K", date(2023, 3, 14)),
             _fact("CommonStockSharesOutstanding", 459_188_000, year_end, "10-K", date(2022, 3, 7)),
             _fact("CommonStockSharesOutstanding", 45_919_000, year_end, "10-Q", date(2022, 8, 10))]
    assert detect_splits(facts) == [{"date": split, "ratio": 0.1}]


@pytest.mark.parametrize("ratios", [KLAC_RATIOS, KLAC_RATIOS[::-1]])
def test_latest_filed_ratio_is_kept_without_restated_shares(ratios):
    assert detect_splits(ratios) == [{"date": KLAC_SPLIT, "ratio": 10.0}]


def test_splits_on_different_dates_are_both_kept():
    # NVIDIA: 4-for-1 (10-K 0001045810-22-000036) and 10-for-1 (10-Q 0001045810-24-000264)
    ten_for_one = _fact("StockholdersEquityNoteStockSplitConversionRatio1", 10, date(2024, 5, 31), "10-Q",
                        date(2024, 8, 28), unit="pure", start=date(2024, 5, 1))
    facts = [_ratio(4, date(2021, 7, 19), "10-K", date(2022, 3, 18)), ten_for_one]
    assert detect_splits(facts) == [{"date": date(2021, 7, 19), "ratio": 4.0},
                                    {"date": date(2024, 5, 31), "ratio": 10.0}]
