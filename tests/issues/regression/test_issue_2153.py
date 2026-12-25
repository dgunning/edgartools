"""BDC debt holdings without a tagged principal amount.

GitHub PR: https://github.com/dgunning/edgartools/pull/2153
"""
from decimal import Decimal

import pytest

from edgar.bdc.investments import PortfolioInvestments
from tests.bdc.test_bdc_investment_identifiers import _fact, _xbrl

pytestmark = pytest.mark.fast


@pytest.mark.parametrize('period, identifier, rate, value', [
    pytest.param(
        '2025-12-31',
        'Other Investments Apidos CLO, Series 2015-23A Investment Structured Credit '
        '($4,000 par, due 10/2038) Initial Acquisition Date 9/3/2025 Reference Rate and '
        'Spread SOFR + 5.20% Interest Rate 9.10%',
        0.091, 4_002_000, id='TSLX-10-K-0001193125-26-048664',
    ),
    pytest.param(
        '2026-09-30',
        'Structured Credit Investments Ares CLO Ltd, Series 2022-64A Investment Structured Credit '
        '($2,000 par, due 10/2039) Initial Acquisition Date 9/4/2025 Reference Rate and '
        'Spread SOFR + 6.50% Interest Rate 10.25%',
        0.1025, 1_860_000, id='TSLX-10-Q-0001193125-26-445299',
    ),
])
def test_tslx_structured_credit_with_interest_rate_is_debt(period, identifier, rate, value):
    portfolio = PortfolioInvestments.from_xbrl(_xbrl([
        _fact('InvestmentOwnedAtFairValue', period, value, identifier),
        _fact('InvestmentInterestRate', period, rate, identifier),
    ], period))
    credit = portfolio[0]
    assert credit.investment_type == 'Structured Credit'
    assert credit.fair_value == Decimal(value)
    assert credit.principal_amount is None
    assert credit.is_debt
    assert not credit.is_equity


def test_tslx_preferred_shares_with_interest_rate_are_equity():
    """TSLX 10-K, 0001193125-26-048664, tags a rate on Ranger's preferred shares."""
    period = '2025-12-31'
    preferred = (
        'Equity and Other Investments Transportation Ranger Parent I, Inc. Series A-1 Preferred Shares '
        '(5,639 Shares) Initial Acquisition Date 10/28/2025 Reference Rate and Spread 14.50% Interest Rate 14.50%'
    )
    portfolio = PortfolioInvestments.from_xbrl(_xbrl([
        _fact('InvestmentOwnedAtFairValue', period, 5_245_000, preferred),
        _fact('InvestmentInterestRate', period, 0.145, preferred),
    ], period))

    assert portfolio[0].is_equity
    assert not portfolio[0].is_debt


def test_ncdl_loan_fund_tranches_count_as_debt():
    """NCDL 10-Q, 0001737924-26-000089, separates the loans from the membership interest."""
    period = '2026-09-30'
    facts = []
    for tranche, rate, value in [
        ('B', 0.0584, 10_500_000),
        ('C', 0.0684, 5_906_000),
        ('D', 0.0999, 8_532_000),
    ]:
        identifier = f'NCDL Senior Loan Fund I SPV LLC | Class {tranche} Loans | Affiliated Issuer'
        facts.append(_fact('InvestmentOwnedAtFairValue', period, value, identifier))
        facts.append(_fact('InvestmentInterestRate', period, rate, identifier))
    equity = 'NCDL Senior Loan Fund I LLC | Membership Interests | Affiliated Issuer'
    facts.append(_fact('InvestmentOwnedAtFairValue', period, 15_821_000, equity))

    portfolio = PortfolioInvestments.from_xbrl(_xbrl(facts, period))
    debt = [holding for holding in portfolio if holding.is_debt]
    assert {holding.investment_type for holding in debt} == {'Class B Loans', 'Class C Loans', 'Class D Loans'}
    assert sum(holding.fair_value for holding in debt) == Decimal('24938000')
