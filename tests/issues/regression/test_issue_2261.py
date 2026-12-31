"""Company totals labelled "| Affiliated Issuer" were counted beside their own holdings.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2261

Ares Capital's 10-Q for 2026-09-30 (0001628280-26-067383) tags a fair value for each
affiliated company in its affiliate roll-forward ("Ivy Hill Asset Management, L.P. |
Affiliated Issuer", $3,066.4M) as well as for each instrument in the schedule of
investments. Nine such totals added $3,795.1M to the portfolio, 13.0% above the
$29,212.6M on the balance sheet.

Blue Owl Technology Finance Corp.'s 10-Q for the same date (0001747777-26-000036) does it
with "| Non-Affiliated Issuer". The identifiers and amounts below are from those filings.
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from edgar.bdc.investments import PortfolioInvestments

pytestmark = [pytest.mark.fast, pytest.mark.regression]

PERIOD = '2026-09-30'
IVY_HILL = 'Ivy Hill Asset Management, L.P.'
APEX = 'Apex Clean Energy TopCo, LLC'

# identifier, fair value, cost, principal amount, shares
HOLDINGS = [
    (f'{IVY_HILL} | Subordinated revolving loan | Affiliated Issuer', 1_000_000_000, 1_000_000_000, 1_000_000_000, None),
    (f'{IVY_HILL} | Member interest | Affiliated Issuer', 2_066_400_000, 1_885_700_000, None, None),
    (f'{APEX} | Class A common units | Affiliated Issuer', 204_300_000, 134_700_000, None, 1_335_610),
    (f'{APEX} | Class B common units | Affiliated Issuer', 17_300_000, 11_300_000, None, 113_136),
]
COMPANY_TOTALS = [
    (f'{IVY_HILL} | Affiliated Issuer', 3_066_400_000, None, None, None),
    (f'{APEX} | Affiliated Issuer', 221_600_000, None, None, None),
]

# Blue Owl Technology Finance Corp.: unfunded commitments carry a negative fair value
PLURALSIGHT = 'Pluralsight, LLC'
PLURALSIGHT_HOLDINGS = [
    (f'{PLURALSIGHT} | First lien senior secured loan 1 | Non-Affiliated Issuer', 25_311_000, 30_195_000, 30_962_000, None),
    (f'{PLURALSIGHT} | First lien senior secured loan 2 | Non-Affiliated Issuer', 0, 34_645_000, 38_846_000, None),
    (f'{PLURALSIGHT} | First lien senior secured delayed draw term loan | Non-Affiliated Issuer', -2_308_000, None, None, None),
    (f'{PLURALSIGHT} | First lien senior secured revolving loan | Non-Affiliated Issuer', -923_000, None, None, None),
]
PLURALSIGHT_TOTAL = (f'{PLURALSIGHT} | Non-Affiliated Issuer', 22_080_000, None, None, None)


def _portfolio(rows):
    concepts = ('InvestmentOwnedAtFairValue', 'InvestmentOwnedAtCost',
                'InvestmentOwnedBalancePrincipalAmount', 'InvestmentOwnedBalanceShares')
    facts = [
        {
            'concept': f'us-gaap:{concept}',
            'period_type': 'instant',
            'period_instant': PERIOD,
            'numeric_value': amount,
            'value': str(amount),
            'unit_ref': 'shares' if concept.endswith('Shares') else 'usd',
            'dim_us-gaap_InvestmentIdentifierAxis': identifier,
        }
        for identifier, *amounts in rows
        for concept, amount in zip(concepts, amounts, strict=True)
        if amount is not None
    ]
    xbrl = SimpleNamespace(facts=SimpleNamespace(get_facts=lambda: facts), period_of_report=PERIOD, element_catalog={})
    return PortfolioInvestments.from_xbrl(xbrl, include_untyped=True)


def test_affiliated_issuer_company_totals_are_not_holdings():
    portfolio = _portfolio(HOLDINGS + COMPANY_TOTALS)

    assert portfolio.total_fair_value == Decimal(3_288_000_000)
    assert sorted(i.identifier for i in portfolio) == sorted(row[0] for row in HOLDINGS)
    assert {e.investment.identifier for e in portfolio.excluded} == {row[0] for row in COMPANY_TOTALS}


def test_non_affiliated_issuer_company_total_is_not_a_holding():
    portfolio = _portfolio(PLURALSIGHT_HOLDINGS + [PLURALSIGHT_TOTAL])

    assert portfolio.total_fair_value == Decimal(22_080_000)
    assert sorted(i.identifier for i in portfolio) == sorted(row[0] for row in PLURALSIGHT_HOLDINGS)
    assert [e.investment.identifier for e in portfolio.excluded] == [PLURALSIGHT_TOTAL[0]]


def test_an_affiliated_issuer_row_that_is_not_the_sum_is_kept():
    """Only the exact sum of the company's own rows marks a total."""
    portfolio = _portfolio(HOLDINGS + [(f'{IVY_HILL} | Affiliated Issuer', 3_000_000_000, None, None, None)])

    assert len(portfolio) == len(HOLDINGS) + 1
    assert portfolio.total_fair_value == Decimal(6_288_000_000)


def test_an_affiliated_issuer_row_that_is_the_only_disclosure_is_kept():
    portfolio = _portfolio(COMPANY_TOTALS[:1])

    assert [i.identifier for i in portfolio] == [COMPANY_TOTALS[0][0]]
    assert portfolio.total_fair_value == Decimal(3_066_400_000)
