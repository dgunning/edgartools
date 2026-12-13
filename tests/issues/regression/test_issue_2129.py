"""An early-January period end was labelled with the prior fiscal year for every year-end month.

``calculate_fiscal_year_for_label`` moved any period ending 1-7 January into the
previous year. That is the 52/53-week rule for a December year end, whose year
can close a few days into January. For any other year-end month an
early-January period is mid-year, so it belongs to the fiscal year that ends
later in the same calendar year.

Ground truth, read from SEC:
- Qorvo (CIK 1604778), fiscal year end --04-03. 10-Q 0001604778-22-000010 for
  the quarter 2021-10-03 to 2022-01-01: Revenues 1,113,957,000, fy 2022,
  fp Q3. The fiscal year it belongs to ended 2022-04-02 (10-K
  0001604778-22-000029).

GitHub Issue: https://github.com/dgunning/edgartools/issues/2129
"""
from datetime import date

import pytest

from edgar.dates import calculate_fiscal_year_for_label, fiscal_year_end_month
from edgar.xbrl.parsers.instance import _fiscal_year_for_date

pytestmark = pytest.mark.regression


def test_qorvo_third_quarter_ending_on_new_years_day_is_fiscal_2022():
    # Qorvo's fiscal year ends on 3 April or the nearest weekend, a March year.
    assert fiscal_year_end_month(4, 3) == 3
    assert calculate_fiscal_year_for_label(date(2022, 1, 1), 3) == 2022
    assert _fiscal_year_for_date(date(2022, 1, 1), 4, 3) == 2022


@pytest.mark.parametrize("period_end, fye_month, label", [
    (date(2023, 1, 1), 9, 2023),    # September year: Q1 closing on 1 January
    (date(2022, 1, 2), 6, 2022),    # June year: Q2 closing on 2 January
    (date(2023, 1, 1), 12, 2022),   # December year closing on 1 January (unchanged)
    (date(2024, 1, 2), 12, 2023),   # CAKE: December year closing on 2 January (unchanged)
])
def test_early_january_period_end_uses_the_year_end_month(period_end, fye_month, label):
    assert calculate_fiscal_year_for_label(period_end, fye_month) == label
