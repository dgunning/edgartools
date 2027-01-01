"""Run-together schedule totals are not counted as portfolio holdings.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2313

Remora Capital's 2026-09-30 10-Q (0001437749-26-036570) tags every
InvestmentIdentifierAxis member as one run-together word ending in
FLSSLMember. The Household Products subtotal "NNHouseholdProductsFLSSLMember"
(fair value $9,950,000, cost $9,934,000) equals its two tranches
"NNHouseholdProductsTPCUSParentLLCOneFLSSLMember" ($9,361,000 / $9,346,000)
and "NNHouseholdProductsTPCUSParentLLCTwoFLSSLMember" ($589,000 / $588,000).
"""
from decimal import Decimal
from types import SimpleNamespace

from edgar.bdc.investments import PortfolioInvestments

PERIOD = "2026-09-30"
IDENTIFIER_AXIS = "dim_us-gaap_InvestmentIdentifierAxis"


def _fact(concept, amount, identifier, unit="USD"):
    return {
        "concept": f"us-gaap:{concept}",
        "period_type": "instant",
        "period_instant": PERIOD,
        "numeric_value": amount,
        "value": str(amount),
        "unit_ref": unit,
        IDENTIFIER_AXIS: identifier,
    }


def _portfolio(rows):
    facts = [
        _fact(concept, amount, identifier, unit)
        for identifier, fair_value, cost, shares in rows
        for concept, amount, unit in (
            ("InvestmentOwnedAtFairValue", fair_value, "USD"),
            ("InvestmentOwnedAtCost", cost, "USD"),
            ("InvestmentOwnedBalanceShares", shares, "Share"),
        )
        if amount is not None
    ]
    xbrl = SimpleNamespace(
        facts=SimpleNamespace(get_facts=lambda: facts),
        period_of_report=PERIOD,
        element_catalog={},
    )
    return PortfolioInvestments.from_xbrl(xbrl)


def test_run_together_member_parent_is_excluded_as_a_total():
    portfolio = _portfolio([
        ("NNHouseholdProductsTPCUSParentLLCOneFLSSLMember", 9_361_000, 9_346_000, 9_361),
        ("NNHouseholdProductsTPCUSParentLLCTwoFLSSLMember", 589_000, 588_000, 589),
        ("NNHouseholdProductsFLSSLMember", 9_950_000, 9_934_000, None),
    ])
    assert len(portfolio) == 2
    assert portfolio.total_fair_value == Decimal("9950000")
    assert [(row.investment.identifier, row.reason) for row in portfolio.excluded] == [
        ("NNHouseholdProductsFLSSLMember", "total of 2 row(s) that extend it"),
    ]


def test_run_together_parent_with_its_own_balance_is_kept():
    portfolio = _portfolio([
        ("NNHouseholdProductsTPCUSParentLLCOneFLSSLMember", 9_361_000, 9_346_000, 9_361),
        ("NNHouseholdProductsTPCUSParentLLCTwoFLSSLMember", 589_000, 588_000, 589),
        ("NNHouseholdProductsFLSSLMember", 9_950_000, 9_934_000, 9_950),
    ])
    assert len(portfolio) == 3
    assert portfolio.total_fair_value == Decimal("19900000")


def test_run_together_parent_whose_cost_does_not_reconcile_is_kept():
    portfolio = _portfolio([
        ("NNHouseholdProductsTPCUSParentLLCOneFLSSLMember", 9_361_000, 9_346_000, 9_361),
        ("NNHouseholdProductsTPCUSParentLLCTwoFLSSLMember", 589_000, 588_000, 589),
        ("NNHouseholdProductsFLSSLMember", 9_950_000, 9_999_000, None),
    ])
    assert len(portfolio) == 3
    assert portfolio.total_fair_value == Decimal("19900000")


def test_run_together_parent_with_net_asset_percent_is_kept():
    rows = [
        ("NNHouseholdProductsTPCUSParentLLCOneFLSSLMember", 9_361_000, 9_346_000, 9_361),
        ("NNHouseholdProductsTPCUSParentLLCTwoFLSSLMember", 589_000, 588_000, 589),
        ("NNHouseholdProductsFLSSLMember", 9_950_000, 9_934_000, None),
    ]
    facts = [
        _fact(concept, amount, identifier, unit)
        for identifier, fair_value, cost, shares in rows
        for concept, amount, unit in (
            ("InvestmentOwnedAtFairValue", fair_value, "USD"),
            ("InvestmentOwnedAtCost", cost, "USD"),
            ("InvestmentOwnedBalanceShares", shares, "Share"),
        )
        if amount is not None
    ]
    facts.append(_fact("InvestmentOwnedPercentOfNetAssets", 0.0473,
                       "NNHouseholdProductsFLSSLMember", "Pure"))
    xbrl = SimpleNamespace(
        facts=SimpleNamespace(get_facts=lambda: facts),
        period_of_report=PERIOD,
        element_catalog={},
    )
    portfolio = PortfolioInvestments.from_xbrl(xbrl)
    assert len(portfolio) == 3
    assert portfolio.total_fair_value == Decimal("19900000")


def test_run_together_non_prefix_schedule_totals_are_excluded():
    rows = [
        ("NNFooCompanyOneFLSSLMember", 60_000_000, 60_000_000, 6_000, 0.006),
        ("NNFooCompanyTwoFLSSLMember", 40_000_000, 40_000_000, 4_000, 0.004),
        ("NNFooFLSSLMember", 100_000_000, 100_000_000, None, 0.01),
        ("NNFirstLienSeniorSecuredLoanFLSSLMember", 100_000_000, 100_000_000, None, 0.01),
        ("NoncontrolledOrNonaffiliatedInvestmentsFLSSLMember", 100_000_000, 100_000_000, None, 0.01),
        ("NNFirstAmericanTreasuryObligationsFundFLSSLMember", 5_000_000, 5_000_000, None, 0.0005),
        ("NNMoneyMarketFundFirstAmericanTreasuryObligationsFundFLSSLMember", 5_000_000, 5_000_000, None, 0.0005),
        ("NNPortfolioInvestmentsAndMoneyMarketFundFLSSLMember", 105_000_000, 105_000_000, None, 0.0105),
    ]
    facts = [
        _fact(concept, amount, identifier, unit)
        for identifier, fair_value, cost, shares, percent in rows
        for concept, amount, unit in (
            ("InvestmentOwnedAtFairValue", fair_value, "USD"),
            ("InvestmentOwnedAtCost", cost, "USD"),
            ("InvestmentOwnedBalanceShares", shares, "Share"),
            ("InvestmentOwnedPercentOfNetAssets", percent, "Pure"),
        )
        if amount is not None
    ]
    facts.append(_fact("InvestmentOwnedAtFairValue", 100_000_000, None, "USD"))
    xbrl = SimpleNamespace(
        facts=SimpleNamespace(get_facts=lambda: facts),
        period_of_report=PERIOD,
        element_catalog={},
    )
    portfolio = PortfolioInvestments.from_xbrl(xbrl)
    assert len(portfolio) == 2
    assert portfolio.total_fair_value == Decimal("100000000")
    assert {row.investment.identifier for row in portfolio.excluded} == {
        "NNFooFLSSLMember",
        "NNFirstLienSeniorSecuredLoanFLSSLMember",
        "NoncontrolledOrNonaffiliatedInvestmentsFLSSLMember",
        "NNFirstAmericanTreasuryObligationsFundFLSSLMember",
        "NNMoneyMarketFundFirstAmericanTreasuryObligationsFundFLSSLMember",
        "NNPortfolioInvestmentsAndMoneyMarketFundFLSSLMember",
    }
