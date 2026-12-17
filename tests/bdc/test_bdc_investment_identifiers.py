"""Portfolio identifier coverage across BDC filings.

The fixture contains individual XBRL InvestmentIdentifierAxis member values
and their USD fair values from SEC filings, identified by accession and context
instant. The member labels are the normalized taxonomy labels needed to resolve
ambiguous company names. PFX and ICMB values come from the corresponding inline
XBRL facts. Each case exercises the same facts-based portfolio entry point as
Filing.xbrl() callers, without downloading a new filing during the test.
"""
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.bdc.investments import PortfolioInvestments

pytestmark = pytest.mark.fast

POSITIONS = json.loads(
    (Path(__file__).parents[1] / 'fixtures' / 'bdc' / 'investment_identifier_positions.json').read_text(encoding='utf-8')
)
IDENTIFIER_AXIS = 'dim_us-gaap_InvestmentIdentifierAxis'


def _fact(concept, period, amount, identifier=None):
    fact = {
        'concept': f'us-gaap:{concept}',
        'period_type': 'instant',
        'period_instant': period,
        'numeric_value': amount,
        'value': str(amount),
        'unit_ref': 'USD',
    }
    if identifier is not None:
        fact[IDENTIFIER_AXIS] = identifier
    return fact


def _xbrl(facts, report_date, member_labels=()):
    return SimpleNamespace(
        facts=SimpleNamespace(get_facts=lambda: facts),
        period_of_report=report_date,
        element_catalog={
            f'filing_Label{i}Member': SimpleNamespace(labels={'label': label})
            for i, label in enumerate(member_labels)
        },
    )


@pytest.mark.parametrize('position', [
    pytest.param(position, id=f"{position['ticker']}-{position['accession']}-{index}")
    for index, position in enumerate(POSITIONS)
])
def test_filed_position(position):
    period = position['period']
    identifier = position['identifier']
    facts = [_fact('InvestmentOwnedAtFairValue', period, position['fair_value'], identifier)]
    if 'principal_amount' in position:
        facts.append(_fact('InvestmentOwnedBalancePrincipalAmount', period,
                           position['principal_amount'], identifier))
    portfolio = PortfolioInvestments.from_xbrl(_xbrl(facts, period, position.get('member_labels', ())))

    assert len(portfolio) == 1
    investment = portfolio[0]
    assert investment.identifier == identifier
    assert investment.company_name == position['company_name']
    assert investment.investment_type == position['investment_type']
    assert investment.fair_value == Decimal(position['fair_value'])
    assert portfolio.period == period


def test_oxsq_uses_the_instant_with_holding_facts():
    """Oxford Square's September 10-Q, 0001213900-26-115688, tags the schedule in June."""
    position = next(position for position in POSITIONS if position['ticker'] == 'OXSQ')
    holding = _fact('InvestmentOwnedAtFairValue', position['period'], position['fair_value'], position['identifier'])
    aggregate = _fact('InvestmentOwnedAtFairValue', '2026-09-30', 255081298)
    aggregate['dim_us-gaap_InvestmentIssuerAffiliationAxis'] = 'oxsq:NonControlAndNonAffiliateInvestmentsIssuerMember'
    xbrl = _xbrl([holding, aggregate], '2026-09-30')

    portfolio = PortfolioInvestments.from_xbrl(xbrl)
    assert portfolio.period == '2026-06-30'
    assert portfolio[0].company_name == 'Vantor, Inc.'
    assert portfolio[0].fair_value == Decimal('9999938')
    assert len(PortfolioInvestments.from_xbrl(xbrl, period='2026-09-30')) == 0


@pytest.mark.parametrize('ticker, accession, subtotal, amount, company', [
    ('SAR', '0001213900-26-107187', 'Sub Total Non-control/Non-affiliate investments',
     1056184544, 'ComForCare Health Care'),
    ('HRZN', '0001437749-26-035289', 'ShorttermUnrestrictedInvestmentsMember',
     85146000, 'Kodiak Robotics Inc'),
    ('BCIC', '0001193125-26-456879', 'Non Controlled Affiliated and Controlled Investments [Member]',
     104693000, 'VBC Spine Opco LLC (DxTx Pain and Spine LLC)'),
    ('BBDC', '0001379785-26-000040', 'Eclipse Business Capital LLC,  Commitment',
     122100000, 'Screenvision, LLC'),
])
def test_schedule_subtotals_are_not_portfolio_positions(ticker, accession, subtotal, amount, company):
    position = next(position for position in POSITIONS
                    if position['accession'] == accession and position['company_name'] == company)
    period = position['period']
    facts = [
        _fact('InvestmentOwnedAtFairValue', period, position['fair_value'], position['identifier']),
        _fact('InvestmentOwnedAtFairValue', period, amount, subtotal),
    ]
    portfolio = PortfolioInvestments.from_xbrl(
        _xbrl(facts, period, position.get('member_labels', ())), include_untyped=True,
    )
    assert [(investment.company_name, investment.fair_value) for investment in portfolio] == [
        (company, Decimal(position['fair_value']))
    ]
    assert [excluded.investment.identifier for excluded in portfolio.excluded] == [subtotal]


def test_earn_10q_without_an_investment_schedule():
    """Ellington Credit's 2024-09-30 10-Q, 0001560672-24-000143, has no InvestmentIdentifierAxis."""
    xbrl = _xbrl([_fact('Assets', '2024-09-30', 752303000)], '2024-09-30')
    portfolio = PortfolioInvestments.from_xbrl(xbrl)
    assert len(portfolio) == 0
    assert portfolio.total_fair_value == Decimal(0)


def test_pfx_combined_company_total_is_excluded():
    """PhenixFIN's June 2026 10-Q, 0001213900-26-085667, repeats a combined company total."""
    period = '2026-06-30'
    rows = [
        ('Non-Controlled/Non-Affiliated Investments - Arora Engineers, LLC - Construction  Building - First Lien Term Loan',
         9387422, 9449978),
        ('Non-Controlled/Non-Affiliated Investments - Arora Engineers, LLC - Construction  Building - Warrants',
         802585, 870125),
        ('Non-Controlled/Non-Affiliated Investments - Jacmel Arora, LLC - Equity', 2436382, 2185375),
        ('Non-Controlled/Non-Affiliated Investments - Arora Engineers, LLC - Arora Holdings, LLC - Jacmel Arora, LLC',
         12626389, 12505478),
    ]
    facts = [_fact(concept, period, amount, identifier)
             for identifier, fair_value, cost in rows
             for concept, amount in [('InvestmentOwnedAtFairValue', fair_value), ('InvestmentOwnedAtCost', cost)]]
    portfolio = PortfolioInvestments.from_xbrl(_xbrl(facts, period), include_untyped=True)
    assert len(portfolio) == 3
    assert portfolio.total_fair_value == Decimal('12626389')
    assert {investment.company_name for investment in portfolio} == {'Arora Engineers, LLC', 'Jacmel Arora, LLC'}


def test_oxsq_member_with_repeated_axis_label():
    """OXSQ's 0001213900-26-115688 includes an axis label inside the typed member."""
    period = '2026-06-30'
    identifier = ('Investment, Identifier [Axis]: Senior Secured Notes - United States - Software - '
                  'Dodge Construction Network LLC (f/k/a Dodge Data & Analytics, LLC) - second lien senior secured notes')
    portfolio = PortfolioInvestments.from_xbrl(_xbrl([
        _fact('InvestmentOwnedAtFairValue', period, 9312421, identifier),
    ], period))
    assert portfolio[0].company_name == 'Dodge Construction Network LLC (f/k/a Dodge Data & Analytics, LLC)'
    assert portfolio[0].investment_type == 'second lien senior secured notes'
    assert portfolio[0].fair_value == Decimal('9312421')


def test_aggregate_only_facts_preserve_reported_total():
    """FS KKR's 2025 10-K, 0001628280-26-011734, reports $13,008.6M at fair value."""
    period = '2025-12-31'
    aggregate = _fact('InvestmentOwnedAtFairValue', period, 13008600000)
    portfolio = PortfolioInvestments.from_xbrl(_xbrl([aggregate], period))
    assert portfolio.period == period
    assert len(portfolio) == 0
    assert portfolio.reported_total_fair_value == Decimal('13008600000')


def test_nmfc_combined_issuer_total_is_excluded():
    """New Mountain's 2026-09-30 10-Q, 0001496099-26-000034, repeats combined issuer totals."""
    period = '2026-09-30'
    subtotal = 'New Benevis Topco, LLC / New Benevis Holdco, Inc.'
    rows = [
        ('New Benevis Holdco, Inc. | Subordinated', 29426000),
        ('New Benevis Holdco, Inc. | First lien', 26421000),
        ('New Benevis Topco, LLC | Common Stock 1', 24446000),
        ('New Benevis Topco, LLC | Common Stock 2', 11456000),
        (subtotal, 91749000),
    ]
    portfolio = PortfolioInvestments.from_xbrl(_xbrl([
        _fact('InvestmentOwnedAtFairValue', period, fair_value, identifier)
        for identifier, fair_value in rows
    ], period), include_untyped=True)
    assert len(portfolio) == 4
    assert portfolio.total_fair_value == Decimal('91749000')
    assert [row.investment.identifier for row in portfolio.excluded] == [subtotal]


def test_hrzn_affiliate_total_is_excluded():
    """Horizon Technology Finance 10-Q, 0001437749-26-035289, repeats Shengrow's fair value."""
    period = '2026-09-30'
    subtotal = 'NoncontrolledAffiliateShengrowIncMember'
    prefix = 'NoncontrolledAffiliateDebtInvestmentsShengrowIncOtherSustainability'
    facilities = [
        ('TermLoanOne', 1738000), ('RevolverOne', 1597000), ('RevolverTwo', 1316000),
        ('TermLoanTwo', 1144000), ('TermLoanFour', 1144000), ('TermLoanSix', 1143000),
        ('TermLoanThree', 572000), ('TermLoanFive', 572000), ('TermLoanSeven', 571000),
    ]
    facts = [_fact('InvestmentOwnedAtFairValue', period, amount, prefix + facility + 'Member')
             for facility, amount in facilities]
    facts.append(_fact('InvestmentOwnedAtFairValue', period, 9797000, subtotal))
    portfolio = PortfolioInvestments.from_xbrl(_xbrl(facts, period), include_untyped=True)
    assert len(portfolio) == 9
    assert portfolio.total_fair_value == Decimal('9797000')
    assert {investment.company_name for investment in portfolio} == {'Shengrow Inc'}
    assert [row.investment.identifier for row in portfolio.excluded] == [subtotal]


def test_saratoga_annual_industry_subtotals_are_excluded():
    """SAR 10-K for 2026-02-28, accession 0001213900-26-052176."""
    period = '2026-02-28'
    heading = 'Non-control/Non-affiliate investments - 256.5% - '
    rows = [
        ('GreyHeller LLC - Cyber Security - Common Stock', 4233053, 1906275, 7857689),
        ('Cyber Security', 4233053, 1906275, None),
        ('TG Pressure Washing Holdings, LLC - Facilities Maintenance - Preferred Equity', None, 488148, 488148),
        ('Facilities Maintenance', None, 488148, None),
        ('Gen4 Dental Partners Holdings, LLC - Dental Practice Management - First Lien Term Loan '
         '(3M USD TERM SOFR+5.75%), 10.02% Cash, 5/13/2030', 7049786, 6982168, 7035714),
        ('Dental Practice Management', 32422795, 31031272, None),
    ]
    facts = [_fact(concept, period, amount, heading + identifier)
             for identifier, fair_value, cost, principal in rows
             for concept, amount in [('InvestmentOwnedAtFairValue', fair_value),
                                     ('InvestmentOwnedAtCost', cost),
                                     ('InvestmentOwnedBalancePrincipalAmount', principal)]
             if amount is not None]
    orphan = heading + ('Dental Practice Management - Revolving Credit Facility '
                        '(3M USD TERM SOFR+5.75%), 10.02% Cash, 5/13/2030')
    valid_rate_only = heading + ('Gen4 Dental Partners Holdings, LLC - Dental Practice Management - '
                                 'Delayed Draw Term Loan (3M USD TERM SOFR+5.75%), 10.02% Cash, 5/13/2030')
    grand_total = 'TOTAL INVESTMENTS - 280.5%'
    facts.extend([
        _fact('InvestmentInterestRate', period, 0.0575, orphan),
        _fact('InvestmentInterestRate', period, 0.0575, valid_rate_only),
        _fact('InvestmentOwnedAtFairValue', period, 1109133812, grand_total),
    ])
    portfolio = PortfolioInvestments.from_xbrl(_xbrl(facts, period), include_untyped=True)

    assert len(portfolio) == 4
    assert portfolio.total_fair_value == Decimal('11282839')
    assert {investment.company_name for investment in portfolio} == {
        'GreyHeller LLC', 'TG Pressure Washing Holdings, LLC', 'Gen4 Dental Partners Holdings, LLC',
    }
    assert {row.investment.identifier for row in portfolio.excluded} == {
        heading + 'Cyber Security', heading + 'Facilities Maintenance',
        heading + 'Dental Practice Management', orphan, grand_total,
    }


def test_saratoga_quarterly_company_subtotal_is_excluded():
    """SAR 10-Q for 2026-08-31, accession 0001213900-26-107187."""
    period = '2026-08-31'
    prefix = 'Non-control/Non-affiliate investments - 299.4% - C2 Educational Systems, Inc. - Education Services - '
    rows = [
        ('First Lien Term Loan (3M USD TERM SOFR+8.50%), 12.30% Cash, 11/30/2026', 23000000, 23000000, 23000000),
        ('Series A-1 Preferred Stock', 308662, 499904, 3127),
        ('First Lien Term Loan', 23308662, 23499904, None),
    ]
    facts = [_fact(concept, period, amount, prefix + identifier)
             for identifier, fair_value, cost, principal in rows
             for concept, amount in [('InvestmentOwnedAtFairValue', fair_value),
                                     ('InvestmentOwnedAtCost', cost),
                                     ('InvestmentOwnedBalancePrincipalAmount', principal)]
             if amount is not None]
    portfolio = PortfolioInvestments.from_xbrl(_xbrl(facts, period), include_untyped=True)

    assert len(portfolio) == 2
    assert portfolio.total_fair_value == Decimal('23308662')
    assert portfolio.total_cost == Decimal('23499904')
    assert [row.investment.identifier for row in portfolio.excluded] == [prefix + 'First Lien Term Loan']


def test_saratoga_quarterly_issuer_from_comparative_schedule():
    """SAR's 0001213900-26-107187 omits Innergy's name from the current typed members."""
    period = '2026-08-31'
    heading = 'Non-control/Non-affiliate investments - 299.4% - Custom Millwork Software - '
    comparative = 'Non-control/Non-affiliate investments - 256.5% - Innergy, Inc. - Custom Millwork Software - '
    current_term = heading + 'First Lien Term Loan - (3M USD TERM SOFR+7.29%), 11.09% Cash, 2/20/2030'
    current_draw = heading + 'Delayed Draw Term Loan - (3M USD TERM SOFR+7.29%), 11.09% Cash, 2/20/2030'
    subtotal = heading + 'Total Custom Millwork Software'
    facts = [
        _fact('InvestmentOwnedAtFairValue', period, 22238291, current_term),
        _fact('InvestmentOwnedBalancePrincipalAmount', period, 22472000, current_term),
        _fact('InvestmentInterestRate', period, 0.0729, current_draw),
        _fact('InvestmentOwnedAtFairValue', period, 22238291, subtotal),
        _fact('InvestmentOwnedAtFairValue', '2026-02-28', 31884800, comparative +
              'First Lien Term Loan (3M USD TERM SOFR+5.50%), 9.67% Cash, 2/20/2030'),
        _fact('InvestmentOwnedAtFairValue', '2026-02-28', 8469400, comparative +
              'Delayed Draw Term Loan (3M USD TERM SOFR+5.50%), 9.67% Cash, 2/20/2030'),
    ]
    portfolio = PortfolioInvestments.from_xbrl(_xbrl(facts, period), include_untyped=True)

    assert len(portfolio) == 2
    assert {investment.company_name for investment in portfolio} == {'Innergy, Inc.'}
    assert {investment.industry for investment in portfolio} == {'Custom Millwork Software'}
    assert portfolio.total_fair_value == Decimal('22238291')
    assert {investment.identifier for investment in portfolio} == {current_term, current_draw}


def test_saratoga_annual_footnote_follows_relationship_heading():
    """The (b) footnote in SAR's 0001213900-26-052176 precedes BQE Software's facility."""
    period = '2026-02-28'
    loan = ('Non-control/Non-affiliate investments - 256.5% - BQE Software, Inc. - '
            'Architecture & Engineering Software - First Lien Term Loan '
            '(3M USD TERM SOFR+5.50%), 9.67% Cash, 4/13/2028 - One')
    draw = ('Non-control/Non-affiliate investments - 256.5% (b) - BQE Software, Inc. - '
            'Architecture & Engineering Software - Delayed Draw Term Loan - '
            '(3M USD TERM SOFR+5.50%), 9.67% Cash, 4/13/2028')
    portfolio = PortfolioInvestments.from_xbrl(_xbrl([
        _fact('InvestmentOwnedAtFairValue', period, 23697400, loan),
        _fact('InvestmentOwnedPercentOfNetAssets', period, 0, draw),
    ], period), include_untyped=True)
    assert len(portfolio) == 2
    assert {investment.company_name for investment in portfolio} == {'BQE Software, Inc.'}
    assert next(investment for investment in portfolio if investment.identifier == draw).investment_type == 'Delayed Draw Term Loan'
    assert portfolio.total_fair_value == Decimal('23697400')


@pytest.mark.parametrize('period, primary, equity, separate', [
    pytest.param('2026-09-30',
                 ('Inv in NCNA Prtfl Comp FLSD PennantPark Senior Secured Loan Fund I, LLC Acquisition 8/10/2020 '
                  'Maturity 05/07/2029 Industry Financial Services Current Coupon 11.73% Basis Point Spread Above Index 3M SOFR+ 800', 237650000),
                 ('Investments in Controlled, Affiliated Portfolio Companies Equity Interests PennantPark Senior Secured Loan Fund I LLC '
                  '- Common Equity Acquisition 8/10/2020 Industry Financial Services', 39496000),
                 ('First Lien Secured Debt Issuer Name Beacon Behavioral Support Services, LLC Acquisition 10/9/2024 Maturity 06/21/2029 '
                  'Industry Health Care Providers & Services Current Coupon 9.57% Basis Point Spread Above Index SOFR + 550', 24747000),
                 id='10-K-0001193125-26-472327'),
    pytest.param('2026-06-30',
                 ('Inv in NCNA Prtfl Comp FLSD Harris & Co. LLC Acquisition 8/9/2024 Maturity 8/9/2030 '
                  'Industry Professional Services Current Coupon 8.89% Basis Point Spread Above Index 3M SOFR+ 525', 77375000),
                 ('Investments in Controlled, Affiliated Portfolio Companies Equity Interests PennantPark Senior Secured Loan Fund I LLC '
                  '- Common Equity Acquisition 8/10/2020 Industry Financial Services', 52671000),
                 ('First Lien Secured Debt Issuer Name Beacon Behavioral Support Services, LLC Acquisition 10/9/2024 Maturity 6/21/2029 '
                  'Industry Healthcare and Pharmaceuticals Current Coupon 9.23% Basis Point Spread Above Index SOFR +550', 24811000),
                 id='10-Q-0001193125-26-342352'),
])
def test_pflt_separate_schedule_requires_reconciliation(period, primary, equity, separate):
    """Use filed rows, with a total calculated for this deliberately small schedule slice."""
    facts = [_fact('InvestmentOwnedAtFairValue', period, amount, identifier)
             for identifier, amount in (primary, equity, separate)]
    subtotal = primary[1] + equity[1]
    reconciled = PortfolioInvestments.from_xbrl(_xbrl(
        facts + [_fact('InvestmentOwnedAtFairValue', period, subtotal)], period,
    ), include_untyped=True)
    assert len(reconciled) == 2
    assert reconciled.total_fair_value == Decimal(subtotal)
    assert [row.investment.identifier for row in reconciled.excluded] == [separate[0]]

    unreconciled = PortfolioInvestments.from_xbrl(_xbrl(
        facts + [_fact('InvestmentOwnedAtFairValue', period, subtotal + separate[1])], period,
    ), include_untyped=True)
    assert len(unreconciled) == 3


def test_oxsq_annual_caption_and_unfunded_warrant():
    """Oxford Square's 10-K, 0001213900-26-024280, tags an investment total and a nil-value warrant."""
    period = '2025-12-31'
    cash = 'Cash Equivalents - First American Government Obligations Fund'
    warrant = 'Warrants - Healthcare - Careismatic Brands, Inc. (f/k/a New Trojan Parent, Inc.) - common equity warrants'
    portfolio = PortfolioInvestments.from_xbrl(_xbrl([
        _fact('InvestmentOwnedAtFairValue', period, 51236068, cash),
        _fact('InvestmentOwnedBalancePrincipalAmount', period, 62157, warrant),
        _fact('InvestmentOwnedAtFairValue', period, 251731345, 'Investments in Securities'),
        _fact('InvestmentOwnedAtFairValue', period, 302967413, 'Investments in Securities and Cash Equivalents'),
    ], period), include_untyped=True)
    assert len(portfolio) == 2
    assert portfolio.total_fair_value == Decimal('51236068')
    assert portfolio[0].company_name == 'First American Government Obligations Fund'
    assert portfolio[1].company_name == 'Careismatic Brands, Inc. (f/k/a New Trojan Parent, Inc.)'
    assert portfolio[1].principal_amount == Decimal('62157')


def test_pfx_annual_combined_subtotal_includes_nil_value_warrants():
    """PhenixFIN's September 2026 10-K, 0001213900-26-128651, combines Lucky Bucks and LB NewHoldCo."""
    period = '2026-09-30'
    heading = 'Non-Controlled/Non-Affiliated Investments - '
    company = 'Lucky Bucks, LLC (dba Arc Gaming & Technologies LLC)'
    subtotal = f'{heading}{company} - LB NewHoldCo, LLC'
    rows = [
        (f'{company} - Consumer Discretionary - Priority First Out Exit Term Loan', 1535077, 1543452, 1646195),
        (f'{company} - Consumer Discretionary - Priority Second Out Term Loan', 1304199, 2248823, 2393025),
        ('LB NewHoldCo, LLC - Consumer Discretionary - Equity - Membership Units', None, 449393, 230739),
        ('LB NewHoldCo, LLC - Consumer Discretionary - Equity - Warrants', None, None, 10668),
        (f'{company} - LB NewHoldCo, LLC', 2839276, 4241668, 4280627),
    ]
    facts = [_fact(concept, period, amount, heading + identifier)
             for identifier, fair_value, cost, principal in rows
             for concept, amount in [('InvestmentOwnedAtFairValue', fair_value),
                                     ('InvestmentOwnedAtCost', cost),
                                     ('InvestmentOwnedBalancePrincipalAmount', principal)]
             if amount is not None]
    portfolio = PortfolioInvestments.from_xbrl(_xbrl(facts, period), include_untyped=True)
    assert len(portfolio) == 4
    assert portfolio.total_fair_value == Decimal('2839276')
    assert portfolio.total_cost == Decimal('4241668')
    assert {investment.company_name for investment in portfolio} == {company, 'LB NewHoldCo, LLC'}
    assert [row.investment.identifier for row in portfolio.excluded] == [subtotal]


def test_pfx_annual_subtotal_names_the_last_company():
    """The same 10-K, 0001213900-26-128651, tags a combined subtotal as Fairlong RFV Holdings."""
    period = '2026-09-30'
    heading = 'Affiliated Investments - '
    advocates = 'Advocates for Disabled Vets, LLC (dba Rep for Vets)'
    fairlong = 'Fairlong RFV Holdings LLC'
    rows = [
        (f'{advocates} - Services: Consumer - Senior Secured First Lien Term Loan', 8331733, 8875856),
        (f'{advocates} - Services: Consumer - Senior Secured Delayed Draw Term', 221918, 221959),
        (f'{fairlong} - Equity', 2389368, 3375000),
        (f'{fairlong} - Preferred Equity', 99396, 99396),
        (fairlong, 11042415, 12572211),
    ]
    facts = [_fact(concept, period, amount, heading + identifier)
             for identifier, fair_value, cost in rows
             for concept, amount in [('InvestmentOwnedAtFairValue', fair_value), ('InvestmentOwnedAtCost', cost)]]
    portfolio = PortfolioInvestments.from_xbrl(_xbrl(facts, period), include_untyped=True)
    assert len(portfolio) == 4
    assert portfolio.total_fair_value == Decimal('11042415')
    assert portfolio.total_cost == Decimal('12572211')
    assert {investment.company_name for investment in portfolio} == {advocates, fairlong}
    assert [row.investment.identifier for row in portfolio.excluded] == [heading + fairlong]
