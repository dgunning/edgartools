"""
Regression tests for multi-PEO Pay vs Performance pairing in ProxyStatement.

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
def test_multi_peo_exact_member_match_and_filing_order():
    """Tagged names and pay match by exact dim_ecd_IndividualAxis in filing order (Costco case)."""
    rows = [
        {"concept": "ecd:PeoName", "period_end": "2024-09-01", "value": "Ron Vachris", "numeric_value": None, "dim_ecd_IndividualAxis": "cost:VachrisMember"},
        {"concept": "ecd:PeoName", "period_end": "2024-09-01", "value": "Craig Jelinek", "numeric_value": None, "dim_ecd_IndividualAxis": "cost:JelinekMember"},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2024-09-01", "value": "16800000", "numeric_value": 16800000, "dim_ecd_IndividualAxis": "cost:JelinekMember"},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2024-09-01", "value": "12200000", "numeric_value": 12200000, "dim_ecd_IndividualAxis": "cost:VachrisMember"},
        {"concept": "ecd:PeoActuallyPaidCompAmt", "period_end": "2024-09-01", "value": "18000000", "numeric_value": 18000000, "dim_ecd_IndividualAxis": "cost:JelinekMember"},
        {"concept": "ecd:PeoActuallyPaidCompAmt", "period_end": "2024-09-01", "value": "13500000", "numeric_value": 13500000, "dim_ecd_IndividualAxis": "cost:VachrisMember"},
    ]
    proxy = _make_proxy(rows)
    assert proxy.peo_name == "Ron Vachris"
    assert proxy.peo_total_comp == Decimal("12200000")
    assert proxy.peo_actually_paid_comp == Decimal("13500000")


@pytest.mark.fast
def test_multi_peo_untagged_name_matches_pay_member_by_surname():
    """When only pay carries dim_ecd_IndividualAxis (Caterpillar case), match by surname."""
    rows = [
        {"concept": "ecd:PeoName", "period_end": "2025-12-31", "value": "Mr. Creed", "numeric_value": None, "dim_ecd_IndividualAxis": None},
        {"concept": "ecd:PeoName", "period_end": "2025-12-31", "value": "Mr. Umpleby", "numeric_value": None, "dim_ecd_IndividualAxis": None},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2025-12-31", "value": "22191496", "numeric_value": 22191496, "dim_ecd_IndividualAxis": "cat:UmplebyMember"},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2025-12-31", "value": "17008077", "numeric_value": 17008077, "dim_ecd_IndividualAxis": "cat:CreedMember"},
        {"concept": "ecd:PeoActuallyPaidCompAmt", "period_end": "2025-12-31", "value": "25000000", "numeric_value": 25000000, "dim_ecd_IndividualAxis": "cat:UmplebyMember"},
        {"concept": "ecd:PeoActuallyPaidCompAmt", "period_end": "2025-12-31", "value": "18000000", "numeric_value": 18000000, "dim_ecd_IndividualAxis": "cat:CreedMember"},
    ]
    proxy = _make_proxy(rows)
    assert proxy.peo_name == "Mr. Creed"
    assert proxy.peo_total_comp == Decimal("17008077")
    assert proxy.peo_actually_paid_comp == Decimal("18000000")


@pytest.mark.fast
def test_tagged_name_matches_untagged_pay():
    """When only the name carries dim_ecd_IndividualAxis (Apple case), match untagged pay."""
    rows = [
        {"concept": "ecd:PeoName", "period_end": "2025-09-27", "value": "Timothy D. Cook", "numeric_value": None, "dim_ecd_IndividualAxis": "aapl:CookMember"},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2025-09-27", "value": "74294811", "numeric_value": 74294811, "dim_ecd_IndividualAxis": None},
        {"concept": "ecd:PeoActuallyPaidCompAmt", "period_end": "2025-09-27", "value": "75000000", "numeric_value": 75000000, "dim_ecd_IndividualAxis": None},
    ]
    proxy = _make_proxy(rows)
    assert proxy.peo_name == "Timothy D. Cook"
    assert proxy.peo_total_comp == Decimal("74294811")
    assert proxy.peo_actually_paid_comp == Decimal("75000000")


@pytest.mark.fast
def test_uses_latest_year_with_pay_not_older_year_matching_name():
    """Take the latest year that has PeoTotalCompAmt (Agilent case)."""
    rows = [
        {"concept": "ecd:PeoName", "period_end": "2025-10-31", "value": "Padraig McDonnell", "numeric_value": None, "dim_ecd_IndividualAxis": "a:McDonnellMember"},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2025-10-31", "value": "12827236", "numeric_value": 12827236, "dim_ecd_IndividualAxis": None},
        {"concept": "ecd:PeoName", "period_end": "2024-10-31", "value": "Padraig McDonnell", "numeric_value": None, "dim_ecd_IndividualAxis": "a:McDonnellMember"},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2024-10-31", "value": "9041669", "numeric_value": 9041669, "dim_ecd_IndividualAxis": "a:McDonnellMember"},
    ]
    proxy = _make_proxy(rows)
    assert proxy.peo_name == "Padraig McDonnell"
    assert proxy.peo_total_comp == Decimal("12827236")


@pytest.mark.fast
def test_multi_peo_prefers_member_with_nonzero_comp_over_blank_peo():
    """Skip zero/blank comp rows when another PEO has non-zero pay."""
    rows = [
        {"concept": "ecd:PeoName", "period_end": "2025-12-31", "value": "Reed Hastings", "numeric_value": None, "dim_ecd_IndividualAxis": "nflx:HastingsMember"},
        {"concept": "ecd:PeoName", "period_end": "2025-12-31", "value": "Ted Sarandos", "numeric_value": None, "dim_ecd_IndividualAxis": "nflx:SarandosMember"},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2025-12-31", "value": "0", "numeric_value": 0, "dim_ecd_IndividualAxis": "nflx:HastingsMember"},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2025-12-31", "value": "53905972", "numeric_value": 53905972, "dim_ecd_IndividualAxis": "nflx:SarandosMember"},
        {"concept": "ecd:PeoActuallyPaidCompAmt", "period_end": "2025-12-31", "value": "0", "numeric_value": 0, "dim_ecd_IndividualAxis": "nflx:HastingsMember"},
        {"concept": "ecd:PeoActuallyPaidCompAmt", "period_end": "2025-12-31", "value": "60000000", "numeric_value": 60000000, "dim_ecd_IndividualAxis": "nflx:SarandosMember"},
    ]
    proxy = _make_proxy(rows)
    assert proxy.peo_name == "Ted Sarandos"
    assert proxy.peo_total_comp == Decimal("53905972")
    assert proxy.peo_actually_paid_comp == Decimal("60000000")


@pytest.mark.fast
def test_multiple_untagged_amounts_preserves_first_row():
    """When all pay rows for the latest year are untagged (Escalade case), keep main's first row."""
    rows = [
        {"concept": "ecd:PeoName", "period_end": "2024-12-31", "value": "Walter Glazer", "numeric_value": None, "dim_ecd_IndividualAxis": None},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2024-12-31", "value": "1100000", "numeric_value": 1100000, "dim_ecd_IndividualAxis": None},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2024-12-31", "value": "900000", "numeric_value": 900000, "dim_ecd_IndividualAxis": None},
    ]
    proxy = _make_proxy(rows)
    assert proxy.peo_name == "Walter Glazer"
    assert proxy.peo_total_comp == Decimal("1100000")


@pytest.mark.fast
def test_fallback_returns_name_only_if_it_belongs_to_pay_member():
    """If no name matches pay, return first non-zero pay and None name when unrelated."""
    rows = [
        {"concept": "ecd:PeoName", "period_end": "2025-12-31", "value": "Former CEO", "numeric_value": None, "dim_ecd_IndividualAxis": "hd:FormerMember"},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2025-12-31", "value": "16191127", "numeric_value": 16191127, "dim_ecd_IndividualAxis": "hd:DeckerMember"},
        {"concept": "ecd:PeoTotalCompAmt", "period_end": "2025-12-31", "value": "0", "numeric_value": 0, "dim_ecd_IndividualAxis": "hd:FormerMember"},
    ]
    proxy = _make_proxy(rows)
    assert proxy.peo_name is None
    assert proxy.peo_total_comp == Decimal("16191127")


def _filed(name, period_end, pay):
    """Rows for one untagged PeoName and (member, total, actually paid) as filed."""
    rows = [{"concept": "ecd:PeoName", "period_end": period_end, "value": name, "numeric_value": None, "dim_ecd_IndividualAxis": None}]
    for concept, i in (("ecd:PeoTotalCompAmt", 1), ("ecd:PeoActuallyPaidCompAmt", 2)):
        rows += [{"concept": concept, "period_end": period_end, "value": str(p[i]), "numeric_value": p[i], "dim_ecd_IndividualAxis": p[0]} for p in pay]
    return rows


AIR_PRODUCTS_NAME = (
    "Reflects compensation for our Chief Executive Officer, Eduardo Menezes, who served as our "
    "Principal Executive Officer (\u201cPEO\u201d) from February 7, 2025 until the end of fiscal 2025."
)


@pytest.mark.fast
@pytest.mark.parametrize("name, period_end, pay, total, paid", [
    # Caterpillar, 0001308179-26-000358
    ("Mr. Creed", "2025-12-31",
     [("CAT:Mr.UmplebyMember", 22191496, 82309936), ("CAT:Mr.CreedMember", 17008077, 49423389)], "17008077", "49423389"),
    # Ford, 0001552781-26-000164: neither the name nor the first pay row has a member
    ("James D. Farley, Jr.", "2025-12-31",
     [(None, 27519558, 49214346), ("ecd:PeoMember", 27519558, 49214346)], "27519558", "49214346"),
    # Visa, 0001308179-25-000635: the member is misspelled as filed (Mclnerney, with an l)
    ("McInerney", "2025-09-30",
     [("v:KellyMember", 0, 0), ("v:MclnerneyMember", 31560660, 55819305)], "31560660", "55819305"),
    # Air Products, 0001308179-25-000643: the name is a sentence
    (AIR_PRODUCTS_NAME, "2025-09-30",
     [("apd:MenezesMember", 11809287, 8937446), ("apd:GhasemiMember", 23418863, 15415851)], "11809287", "8937446"),
], ids=["caterpillar", "ford", "visa", "air-products"])
def test_name_and_pay_as_filed(name, period_end, pay, total, paid):
    proxy = _make_proxy(_filed(name, period_end, pay))
    assert (proxy.peo_name, proxy.peo_total_comp, proxy.peo_actually_paid_comp) == (name, Decimal(total), Decimal(paid))


@pytest.mark.fast
def test_lone_name_is_not_given_to_one_of_two_paid_people():
    rows = _filed("Pat Smith", "2025-12-31", [("x:JonesMember", 100, 10), ("x:BrownMember", 200, 20)])
    proxy = _make_proxy(rows)
    assert proxy.peo_name is None
    assert proxy.peo_total_comp == Decimal("100")
