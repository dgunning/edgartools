"""
Regression test for multi-PEO Pay vs Performance pairing in ProxyStatement.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2272
"""

from decimal import Decimal
from unittest.mock import MagicMock

import pandas as pd
import pytest

from edgar.proxy.core import ProxyStatement


def _make_proxy(rows: list[dict]) -> ProxyStatement:
    filing = MagicMock()
    filing.form = "DEF 14A"
    filing.filing_date = "2026-04-01"
    filing.cik = "0000018230"
    filing.accession_no = "0001308179-26-000358"
    proxy = ProxyStatement.__new__(ProxyStatement)
    proxy._filing = filing
    proxy._facts_dataframe = pd.DataFrame(rows)
    return proxy


@pytest.mark.fast
def test_multi_peo_pairs_name_and_pay_for_same_individual():
    """When multiple PEOs share period_end, name and compensation come from the same member."""
    # Deliberately put Creed first for PeoName and Umpleby first for PeoTotalCompAmt
    # (the exact ordering that caused mismatched pairs previously).
    rows = [
        {
            "concept": "ecd:PeoName",
            "period_end": "2025-12-31",
            "value": "Mr. Creed",
            "numeric_value": None,
            "dim_ecd_IndividualAxis": "cat:CreedMember",
        },
        {
            "concept": "ecd:PeoName",
            "period_end": "2025-12-31",
            "value": "Mr. Umpleby",
            "numeric_value": None,
            "dim_ecd_IndividualAxis": "cat:UmplebyMember",
        },
        {
            "concept": "ecd:PeoTotalCompAmt",
            "period_end": "2025-12-31",
            "value": "22191496",
            "numeric_value": 22191496,
            "dim_ecd_IndividualAxis": "cat:UmplebyMember",
        },
        {
            "concept": "ecd:PeoTotalCompAmt",
            "period_end": "2025-12-31",
            "value": "17008077",
            "numeric_value": 17008077,
            "dim_ecd_IndividualAxis": "cat:CreedMember",
        },
        {
            "concept": "ecd:PeoActuallyPaidCompAmt",
            "period_end": "2025-12-31",
            "value": "25000000",
            "numeric_value": 25000000,
            "dim_ecd_IndividualAxis": "cat:UmplebyMember",
        },
        {
            "concept": "ecd:PeoActuallyPaidCompAmt",
            "period_end": "2025-12-31",
            "value": "18000000",
            "numeric_value": 18000000,
            "dim_ecd_IndividualAxis": "cat:CreedMember",
        },
    ]
    proxy = _make_proxy(rows)
    expected = {
        "Mr. Creed": (Decimal("17008077"), Decimal("18000000")),
        "Mr. Umpleby": (Decimal("22191496"), Decimal("25000000")),
    }
    assert proxy.peo_name in expected
    assert (proxy.peo_total_comp, proxy.peo_actually_paid_comp) == expected[proxy.peo_name]


@pytest.mark.fast
def test_multi_peo_prefers_member_with_nonzero_comp_over_blank_peo():
    """When one PEO has blank/zero comp (e.g. former CEO) and another has comp, prefer the one with comp."""
    rows = [
        {
            "concept": "ecd:PeoName",
            "period_end": "2025-12-31",
            "value": "Reed Hastings",
            "numeric_value": None,
            "dim_ecd_IndividualAxis": "nflx:HastingsMember",
        },
        {
            "concept": "ecd:PeoName",
            "period_end": "2025-12-31",
            "value": "Ted Sarandos",
            "numeric_value": None,
            "dim_ecd_IndividualAxis": "nflx:SarandosMember",
        },
        {
            "concept": "ecd:PeoTotalCompAmt",
            "period_end": "2025-12-31",
            "value": "0",
            "numeric_value": 0,
            "dim_ecd_IndividualAxis": "nflx:HastingsMember",
        },
        {
            "concept": "ecd:PeoTotalCompAmt",
            "period_end": "2025-12-31",
            "value": "53905972",
            "numeric_value": 53905972,
            "dim_ecd_IndividualAxis": "nflx:SarandosMember",
        },
        {
            "concept": "ecd:PeoActuallyPaidCompAmt",
            "period_end": "2025-12-31",
            "value": "0",
            "numeric_value": 0,
            "dim_ecd_IndividualAxis": "nflx:HastingsMember",
        },
        {
            "concept": "ecd:PeoActuallyPaidCompAmt",
            "period_end": "2025-12-31",
            "value": "60000000",
            "numeric_value": 60000000,
            "dim_ecd_IndividualAxis": "nflx:SarandosMember",
        },
    ]
    proxy = _make_proxy(rows)
    assert proxy.peo_name == "Ted Sarandos"
    assert proxy.peo_total_comp == Decimal("53905972")
    assert proxy.peo_actually_paid_comp == Decimal("60000000")
