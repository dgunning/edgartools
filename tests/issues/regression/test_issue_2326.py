"""Regression test for GitHub Issue #2326.

``get_ttm_revenue()`` tried four revenue concepts while ``get_revenue()`` tried ten.
A filer that moved to a concept only the longer list has kept its abandoned tag:
Akamai's TTM revenue came back as $2.562B for the year to 2018-03-31.

Both getters now share ``_REVENUE_VARIANTS``. Its order matters for utilities:
NextEra files total operating revenue beside a smaller contract-revenue figure
for the same periods, and the total must win.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2326
"""
import json
from datetime import date
from pathlib import Path

import pytest

from edgar.entity.parser import EntityFactsParser

pytestmark = [pytest.mark.regression, pytest.mark.fast]

FIXTURES = Path(__file__).parents[2] / 'fixtures' / 'entity'


def _facts(name):
    return EntityFactsParser.parse_company_facts(
        json.loads((FIXTURES / f'{name}_ttm_revenue_companyfacts.json').read_text()))


def test_ttm_revenue_follows_filer_to_including_assessed_tax():
    """Akamai, four quarters to 2026-09-30.

    FY2025 4,208,175K (10-K 0001086222-26-000022), plus nine months of 2026
    3,295,253K, less nine months of 2025 3,113,263K (10-Q 0001086222-26-000100).
    """
    ttm = _facts('akam').get_ttm_revenue(as_of=date(2026, 12, 31))

    assert ttm.as_of_date == date(2026, 9, 30)
    assert ttm.value == 4_208_175_000 + 3_295_253_000 - 3_113_263_000 == 4_390_165_000
    assert not ttm.is_stale
    assert not ttm.has_gaps


def test_ttm_revenue_prefers_utility_total_over_contract_revenue():
    """NextEra, four quarters to 2026-03-31: total operating revenue, not contract revenue.

    Filed: Q2 2025 6,700M, Q3 2025 7,966M, FY2025 27,412M less nine months 20,912M
    (10-K 0000753308-26-000015, 10-Q 0000753308-25-000056), Q1 2026 6,701M
    (10-Q 0000753308-26-000031). Contract revenue for the same quarters is $26.0B.
    """
    ttm = _facts('nee').get_ttm_revenue(as_of=date(2026, 6, 30))

    assert ttm.as_of_date == date(2026, 3, 31)
    assert ttm.concept.endswith('RegulatedAndUnregulatedOperatingRevenue')
    assert ttm.value == (6_700 + 7_966 + (27_412 - 20_912) + 6_701) * 1_000_000


def test_ttm_revenue_keeps_the_old_tag_before_the_switch():
    """An as_of date before Akamai's switch still reads Revenues."""
    ttm = _facts('akam').get_ttm_revenue(as_of=date(2018, 4, 30))

    assert ttm.concept.endswith(':Revenues')
    assert ttm.as_of_date == date(2018, 3, 31)
