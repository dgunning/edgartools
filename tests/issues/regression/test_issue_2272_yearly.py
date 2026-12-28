"""
Regression tests for the yearly CEO pay tables of ProxyStatement when a company had several CEOs.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2272
Figures are the XBRL facts of the filings named in each test.
"""
from unittest.mock import MagicMock

import pandas as pd
import pytest

from edgar.proxy.core import ProxyStatement

pytestmark = pytest.mark.fast

TOTAL, PAID, NAME = "ecd:PeoTotalCompAmt", "ecd:PeoActuallyPaidCompAmt", "ecd:PeoName"
TSR, NEO = "ecd:TotalShareholderRtnAmt", "ecd:NonPeoNeoAvgTotalCompAmt"


def fact(concept, end, value, member=None, start=None):
    number = value if isinstance(value, (int, float)) else None
    return {"concept": concept, "period_start": start, "period_end": end, "value": str(value or ""),
            "numeric_value": number, "dim_ecd_IndividualAxis": member}


def make_proxy(facts):
    proxy = ProxyStatement.__new__(ProxyStatement)
    proxy._filing = MagicMock()
    proxy._facts_dataframe = pd.DataFrame(facts)
    return proxy


def yearly(proxy):
    df = proxy.executive_compensation
    return {r.fiscal_year_end: (r.peo_name, r.peo_total_comp, r.peo_count) for r in df.itertuples()}


def everyone(proxy, year):
    df = proxy.peo_compensation
    return [(r.peo_name, r.peo_total_comp) for r in df[df.fiscal_year_end == year].itertuples()]


@pytest.fixture
def procter_gamble():
    """0001193125-25-191749: the former CEO's column comes first and is 0 after he left."""
    taylor, moeller = "pg:DavidTaylorMember", "pg:Mr.MoellerMember"
    facts = [fact(NAME, "2025-06-30", "Mr. Moeller", moeller), fact(NAME, "2022-06-30", "Mr. Moeller", moeller),
             fact(NAME, "2021-10-31", "Mr. Taylor", taylor), fact(NAME, "2021-06-30", "Mr. Taylor", taylor)]
    for year, t_total, t_paid, m_total, m_paid, neo, tsr in [
        ("2021-06-30", 23900381, 38202429, None, None, 6683975, 115.62),
        ("2022-06-30", 18595382, 34333232, 17716015, 30332659, 6783743, 126.14),
        ("2023-06-30", 0, 0, 21715625, 26736735, 7174555, 136.63),
        ("2024-06-30", 0, 0, 22963881, 37998329, 8191635, 152.28),
        ("2025-06-30", 0, 0, 21909816, 15425410, 7832698, 150.71),
    ]:
        facts += [fact(TOTAL, year, t_total, taylor), fact(PAID, year, t_paid, taylor),
                  fact(NEO, year, neo), fact(TSR, year, tsr)]
        if m_total:
            facts += [fact(TOTAL, year, m_total, moeller), fact(PAID, year, m_paid, moeller)]
    return make_proxy(facts)


def test_former_ceo_zero_is_not_the_years_pay(procter_gamble):
    assert yearly(procter_gamble) == {
        "2021-06-30": ("Mr. Taylor", 23900381, 1),
        "2022-06-30": ("Mr. Moeller", 17716015, 2),
        "2023-06-30": ("Mr. Moeller", 21715625, 1),
        "2024-06-30": ("Mr. Moeller", 22963881, 1),
        "2025-06-30": ("Mr. Moeller", 21909816, 1),
    }
    assert everyone(procter_gamble, "2022-06-30") == [("Mr. Taylor", 18595382), ("Mr. Moeller", 17716015)]


def test_pay_vs_performance_shows_the_same_ceo(procter_gamble):
    pay, pvp = procter_gamble.executive_compensation, procter_gamble.pay_vs_performance
    for column in ("fiscal_year_end", "peo_name", "peo_count", "peo_actually_paid_comp"):
        assert list(pvp[column]) == list(pay[column])
    assert list(pvp.peo_actually_paid_comp) == [38202429, 30332659, 26736735, 37998329, 15425410]
    assert list(pvp.total_shareholder_return) == [115.62, 126.14, 136.63, 152.28, 150.71]


def test_part_year_dates_belong_to_the_fiscal_year():
    """Caterpillar 0001308179-26-000358: each CEO's 2025 pay is dated to their own months."""
    umpleby, creed = "CAT:Mr.UmplebyMember", "CAT:Mr.CreedMember"
    proxy = make_proxy([
        fact(TOTAL, "2025-12-31", 22191496, umpleby, "2025-01-01"),
        fact(TOTAL, "2024-12-31", 25261296, umpleby, "2024-01-01"),
        fact(TOTAL, "2025-04-30", 22191496, umpleby, "2025-01-01"),
        fact(TOTAL, "2025-12-31", 17008077, creed, "2025-05-01"),
        fact(NAME, "2025-04-30", "Mr. Umpleby"), fact(NAME, "2025-12-31", "Mr. Creed"),
        fact(NAME, "2024-12-31", "Mr. Umpleby"),
        fact(TSR, "2024-12-31", 217.0), fact(TSR, "2025-12-31", 350.0),
    ])
    assert yearly(proxy) == {"2024-12-31": ("Mr. Umpleby", 25261296, 1), "2025-12-31": ("Mr. Creed", 17008077, 2)}
    assert everyone(proxy, "2025-12-31") == [("Mr. Umpleby", 22191496), ("Mr. Creed", 17008077)]


def test_untagged_pay_goes_to_the_name_left_over():
    """Costco 0000909832-24-000072: only the former CEO's pay is tagged."""
    vachris, jelinek = "cost:RonM.VachrisMember", "cost:W.CraigJelinekMember"
    proxy = make_proxy([
        fact(NAME, "2024-09-01", "Ron M. Vachris", vachris), fact(NAME, "2024-09-01", "W. Craig Jelinek", jelinek),
        fact(TOTAL, "2024-09-01", 12229741), fact(TOTAL, "2024-09-01", 16049870, jelinek),
        fact(TSR, "2024-09-01", 270.0),
    ])
    assert everyone(proxy, "2024-09-01") == [("Ron M. Vachris", 12229741), ("W. Craig Jelinek", 16049870)]
    assert yearly(proxy) == {"2024-09-01": ("Ron M. Vachris", 12229741, 2)}


def test_untagged_copy_of_a_tagged_column_is_not_another_ceo():
    """Shake Shack 0001104659-25-038676."""
    garutti = "shak:RandyGaruttiMember"
    proxy = make_proxy([fact(TOTAL, "2023-12-27", 3557446), fact(TOTAL, "2023-12-27", 3557446, garutti),
                        fact(TOTAL, "2023-12-27", None, "shak:RobertLynchMember")])
    assert yearly(proxy)["2023-12-27"][1:] == (3557446, 1)


def test_steps_of_the_reconciliation_are_not_ceos():
    """SoundHound 0001213900-25-036107 tags them on the axis meant for people."""
    proxy = make_proxy([
        fact(NAME, "2024-12-31", "Dr. Mohajer"),
        fact(TOTAL, "2024-12-31", -6990000, "soun:GrantDateFairValueOfEquityAwardsAsReportedInSCTMember"),
        fact(TOTAL, "2024-12-31", 27948118, "soun:YearEndFairValueOfEquityAwardsGrantedInTheYearMember"),
        fact(TOTAL, "2024-12-31", 7716875, "ecd:PeoMember"), fact(TOTAL, "2024-12-31", 7716875),
    ])
    assert everyone(proxy, "2024-12-31") == [("Dr. Mohajer", 7716875)]


def test_latest_name_is_not_put_on_earlier_untagged_years():
    """Macy's 0001104659-26-037752 names Mr. Spring only; Mr. Gennette was CEO until February 2024."""
    proxy = make_proxy([fact(NAME, "2026-01-31", "Mr. Spring"), fact(TOTAL, "2026-01-31", 100),
                        fact(TOTAL, "2023-01-28", 200)])
    assert [r[0] for r in yearly(proxy).values()] == [None, "Mr. Spring"]


def test_years_without_ceo_pay_keep_the_other_columns():
    """Tesla 0001104659-25-090866 leaves Mr. Musk's total blank."""
    proxy = make_proxy([fact(TOTAL, "2024-12-31", None), fact(NEO, "2024-12-31", 42000000), fact(TSR, "2024-12-31", 9.0)])
    df = proxy.executive_compensation
    assert list(df.neo_avg_total_comp) == [42000000]
    assert df.peo_total_comp.isna().all()
    assert list(df.peo_count) == [0]


def test_no_ceo_facts_gives_empty_tables():
    proxy = make_proxy([fact(NAME, "2024-12-31", "Someone")])
    assert proxy.peo_compensation.empty and proxy.executive_compensation.empty and proxy.pay_vs_performance.empty
    assert "peo_count" in proxy.executive_compensation.columns
