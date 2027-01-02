"""Regression: holdings named "Investments - ... - <company>" are kept and its grand totals are not.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2334

Remora Capital (CIK 2045370) names every holding "Investments - <relationship> -
<instrument> - <industry> - <company>". Any identifier starting with "Investments "
was taken for a roll-up, so the default call dropped all of them and returned only the
two grand totals, which start with "Portfolio Investments": $510.3M over 2 rows in the
March 31, 2026 10-Q (0001213900-26-055928) against a reported $252.495M, and $511.1M
in the 2025 10-K (0001213900-26-035841) against $253.989M.
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from edgar import Filing
from edgar.bdc.investments import PortfolioInvestments, parse_investment_identifier

AXIS = 'dim_us-gaap_InvestmentIdentifierAxis'
RELATIONSHIP = 'Investments - non-controlled/non-affiliated'
LOANS = f'{RELATIONSHIP} - First Lien Senior Secured Loan'


def _portfolio(rows, reported_total=None):
    """Rows are (identifier, fair value, cost, balance), as tagged at March 31, 2026."""
    facts = [
        {'concept': f'us-gaap:{concept}', 'period_type': 'instant', 'period_instant': '2026-03-31',
         'numeric_value': amount, 'value': str(amount), 'unit_ref': unit, AXIS: identifier}
        for identifier, fair_value, cost, balance in rows
        for concept, amount, unit in (('InvestmentOwnedAtFairValue', fair_value, 'usd'),
                                      ('InvestmentOwnedAtCost', cost, 'usd'),
                                      ('InvestmentOwnedBalanceShares', balance, 'shares'))
        if amount is not None
    ]
    if reported_total is not None:
        facts.append({'concept': 'us-gaap:InvestmentOwnedAtFairValue', 'period_type': 'instant',
                      'period_instant': '2026-03-31', 'numeric_value': reported_total,
                      'value': str(reported_total), 'unit_ref': 'usd'})
    return PortfolioInvestments.from_xbrl(SimpleNamespace(
        facts=SimpleNamespace(get_facts=lambda: facts), period_of_report='2026-03-31', element_catalog={}))


# The Trading Companies & Distributors rows of the March 31, 2026 10-Q
TRADING = [
    (f'{LOANS} - Trading Companies & Distributors - AIDC IntermediateCo. 2, LLC', 1_470_000, 1_470_000, 1_470_000),
    (f'{LOANS} - Trading Companies & Distributors - Dusk Acquisition II Corporation', 564_000, 564_000, 564_000),
]
TRADING_TOTAL = (f'{LOANS} - Trading Companies & Distributors', 2_034_000, 2_034_000, None)


@pytest.mark.fast
def test_holdings_are_kept_and_their_industry_total_is_not():
    portfolio = _portfolio([*TRADING, TRADING_TOTAL])

    assert [(i.company_name, i.investment_type, i.industry, i.fair_value) for i in portfolio] == [
        ('AIDC IntermediateCo. 2, LLC', 'First Lien Senior Secured Loan',
         'Trading Companies & Distributors', Decimal('1470000')),
        ('Dusk Acquisition II Corporation', 'First Lien Senior Secured Loan',
         'Trading Companies & Distributors', Decimal('564000')),
    ]
    assert [e.investment.identifier for e in portfolio.excluded] == [TRADING_TOTAL[0]]


@pytest.mark.fast
@pytest.mark.parametrize('identifier, company, investment_type, industry', [
    (f'{LOANS} - Hotels, Household Products - TPC US Parent, LLC Two',
     'TPC US Parent, LLC', 'First Lien Senior Secured Loan', 'Hotels, Household Products'),
    (f'{LOANS} - IT Services - Channel Company, Inc., The',
     'Channel Company, Inc., The', 'First Lien Senior Secured Loan', 'IT Services'),
    (f'{LOANS} - Insurance - VALE Insurance Services LLC',
     'VALE Insurance Services LLC', 'First Lien Senior Secured Loan', 'Insurance'),
    (f'{LOANS} - Software - Trimech', 'Trimech', 'First Lien Senior Secured Loan', 'Software'),
    # The unfunded part of a loan, and a second tranche of it
    (f'{LOANS} - Aerospace & Defense - PAG Holding Corp. (Revolver)',
     'PAG Holding Corp.', 'First Lien Senior Secured Loan - Revolver', 'Aerospace & Defense'),
    (f'{LOANS} - Food & Staples Retailing - QVF Acquisition, Inc. (Delayed Draw) One',
     'QVF Acquisition, Inc.', 'First Lien Senior Secured Loan - Delayed Draw', 'Food & Staples Retailing'),
    # Filed without a space before the counter in the September 30, 2025 10-Q
    (f'{LOANS} - Aerospace & Defense - PAG Holding Corp.One',
     'PAG Holding Corp.', 'First Lien Senior Secured Loan', 'Aerospace & Defense'),
    # The 10-K puts the relationship before the fund, the March 10-Q does not
    (f'{RELATIONSHIP} - Money Market Fund - First American Treasury Obligations Fund (FXFXX)',
     'First American Treasury Obligations Fund (FXFXX)', 'Money Market Fund', None),
    ('Investments - Money Market Fund - First American Treasury Obligations Fund (FXFXX)',
     'First American Treasury Obligations Fund (FXFXX)', 'Money Market Fund', None),
])
def test_identifier_is_split_into_its_fields(identifier, company, investment_type, industry):
    assert parse_investment_identifier(identifier) == (identifier, company, investment_type, industry)


@pytest.mark.fast
@pytest.mark.parametrize('identifier', [
    LOANS,
    f'{LOANS} - Software',
    f'{RELATIONSHIP} - Money Market Fund',
    'Investments - Money Market Fund',
    'Investments - 222.31%',
    'Investments in Joint Venture',
    # Muzinich (0001213900-26-089203): category headings over an industry, not over a company
    f'{RELATIONSHIP} - Senior Secured Loan Debt Investments - Building Materials',
    f'{RELATIONSHIP} - Equity Investments - Preferred Stock - Diversified Support Services',
])
def test_roll_ups_are_still_unknown(identifier):
    assert parse_investment_identifier(identifier).investment_type == 'Unknown'


@pytest.mark.fast
def test_fund_caption_is_kept_unless_it_is_the_grand_total():
    """Remora tags its grand total as "Portfolio Investments - Money Market Fund", which
    would also be a fair name for the fund itself."""
    caption = 'Portfolio Investments - Money Market Fund'
    fund = (f'{RELATIONSHIP} - Money Market Fund - First American Treasury Obligations Fund (FXFXX)',
            5_280_000, 5_280_000, None)

    portfolio = _portfolio([*TRADING, fund, (caption, 7_314_000, 7_314_000, None)], reported_total=2_034_000)
    assert portfolio.total_fair_value == Decimal('7314000')
    assert caption in [e.investment.identifier for e in portfolio.excluded]

    portfolio = _portfolio([*TRADING, (caption, 5_280_000, 5_280_000, None)], reported_total=2_034_000)
    assert caption in [i.identifier for i in portfolio]


@pytest.mark.vcr
def test_remora_2025_10k_holdings_match_the_schedule():
    """Printed schedule: Total Portfolio Investments - non-controlled/non-affiliated
    $253,989K, Total Money Market Fund $3,146K, both together $257,135K."""
    filing = Filing(form='10-K', filing_date='2026-03-30', company='Remora Capital Corp', cik=2045370,
                    accession_no='0001213900-26-035841')
    portfolio = PortfolioInvestments.from_xbrl(filing.xbrl())

    loans = [i for i in portfolio if i.investment_type.startswith('First Lien Senior Secured Loan')]
    funds = [i for i in portfolio if i.investment_type == 'Money Market Fund']
    assert (len(loans), len(funds), len(portfolio)) == (137, 1, 138)
    assert sum(i.fair_value for i in loans if i.fair_value) == Decimal('253989000')
    assert portfolio.reported_total_fair_value == Decimal('253989000')
    assert funds[0].fair_value == Decimal('3146000')
    assert portfolio.total_fair_value == Decimal('257135000')

    dusk = next(i for i in portfolio if i.company_name == 'Dusk Acquisition II Corporation')
    assert (dusk.fair_value, dusk.cost) == (Decimal('566000'), Decimal('566000'))
    assert all(i.industry for i in loans)
    assert {'Portfolio Investments - non-controlled/non-affiliated',
            'Portfolio Investments - Money Market Fund'} <= {e.investment.identifier for e in portfolio.excluded}
