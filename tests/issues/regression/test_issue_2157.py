"""Regression test: two Saratoga loans had an empty investment type.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2157

SAR's 10-Q for 2026-08-31 (0001213900-26-107187) leaves the issuer out of two identifiers:
"<heading> - <Industry> - <Instrument> - (<rate>), ...". The parser looked for the instrument
from the third field on, found only the rate, and returned the text before its "(": ''.

Identifiers and amounts are verbatim from that filing.
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from edgar.bdc.investments import PortfolioInvestments, parse_investment_identifier

HEADING = 'Non-control/Non-affiliate investments - 299.4% - '
RATE = ' - (3M USD TERM SOFR+7.29%), 11.09% Cash, 2/20/2030'
TERM_LOAN = HEADING + 'Custom Millwork Software - First Lien Term Loan' + RATE
DELAYED_DRAW = HEADING + 'Custom Millwork Software - Delayed Draw Term Loan' + RATE


@pytest.mark.parametrize(('identifier', 'investment_type'), [
    # "Term Loan", as for the filing's other "First Lien Term Loan" rows.
    (TERM_LOAN, 'Term Loan'),
    (DELAYED_DRAW, 'Delayed Draw Term Loan'),
])
def test_instrument_before_a_bare_rate_is_the_type(identifier, investment_type):
    assert parse_investment_identifier(identifier).investment_type == investment_type


def test_type_is_unclassified_when_no_field_names_an_instrument():
    identifier = HEADING + 'Custom Millwork Software - Facility A' + RATE
    assert parse_investment_identifier(identifier).investment_type == 'Unclassified'


def test_the_loan_is_found_by_type():
    facts = [{'concept': f'us-gaap:{concept}', 'period_type': 'instant', 'period_instant': '2026-08-31',
              'numeric_value': amount, 'value': str(amount), 'unit_ref': 'USD',
              'dim_us-gaap_InvestmentIdentifierAxis': TERM_LOAN}
             for concept, amount in [('InvestmentOwnedAtFairValue', 22238291),
                                     ('InvestmentOwnedAtCost', 22472000)]]
    xbrl = SimpleNamespace(facts=SimpleNamespace(get_facts=lambda: facts), element_catalog={},
                           period_of_report='2026-08-31')
    loans = PortfolioInvestments.from_xbrl(xbrl).filter(investment_type='term loan')
    assert [loan.fair_value for loan in loans] == [Decimal('22238291')]
