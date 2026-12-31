"""Regression: PortfolioInvestments excludes rounded and narrative Blue Owl restatements.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2276

After #2261 removes the trailing ``| Affiliated Issuer`` and ``| Non-Affiliated Issuer``
company totals, two Q3 2026 10-Qs still summed above their balance-sheet totals:

- Blue Owl Technology Finance Corp. (0001747777-26-000036, reported $14,814,824,000):
  - cost-less footnote rows rounded to $0.1M (``decimals="-5"``) missed the $1,000/row
    tolerance of their ``decimals="-3"`` schedule rows: ``LSI Financing LLC``
    ($231.0M vs $230.95M), ``Fifth Season Investments LLC`` ($139.9M vs $139.903M),
    and ``LSI Financing 1 DAC`` ($5.6M vs $5.628M);
  - ``BOCSO`` ($91.0M, ``decimals="-5"``) restated ``Blue Owl Cross-Strategy
    Opportunities 2025-1 LLC (fka Blue Owl Cross-Strategy Opportunities LLC)``
    ($91.04M) under its acronym;
  - ``AAM Series 1.1 Rail and Domestic Intermodal Feeder, LLC | Specialty finance
    equity investment 1| Non-Affiliated Issuer`` lacked a space before ``|``, so its
    company name parsed as ``Specialty finance`` instead of the issuer.
- Blue Owl Capital Corp (0001655888-26-000069, reported $15,095,927,000):
  - the footnote breakdown loop stopped at the first 6 of 7 ``Windows Entities`` rows
    ($139.2M, matching an unrelated $139.5M Trucordia loan at the $300k edge), leaving
    ``Fairchester Custom Windows`` ($8.1M) behind instead of matching all 7 rows
    ($147.3M) to ``Windows Entities`` ($147.243M, diff $57k);
  - two ``decimals="-7"`` narrative summary rows from footnote 34 — the BOCSO 2025
    portfolio total ($720M fair value / $730M cost) and BOCSO 2026 portfolio total
    ($350M / $350M) — were counted alongside OBDC's actual $97.868M and $18.030M
    holdings.
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from edgar.bdc.investments import PortfolioInvestments, _parse_investment_identifier

PERIOD = '2026-09-30'
AXIS = 'dim_us-gaap_InvestmentIdentifierAxis'


def _fact(identifier, concept, value, decimals='-3'):
    return {
        'concept': f'us-gaap:{concept}',
        'period_instant': PERIOD,
        'period_type': 'instant',
        'numeric_value': float(value),
        'decimals': decimals,
        'unit_ref': 'usd',
        AXIS: identifier,
    }


def _total(value):
    return {
        'concept': 'us-gaap:InvestmentOwnedAtFairValue',
        'period_instant': PERIOD,
        'period_type': 'instant',
        'numeric_value': float(value),
        'decimals': '-3',
        'unit_ref': 'usd',
    }


def _portfolio(facts):
    xbrl = SimpleNamespace(facts=SimpleNamespace(get_facts=lambda: facts), element_catalog={})
    return PortfolioInvestments.from_xbrl(xbrl, include_untyped=True)


@pytest.mark.fast
def test_costless_company_totals_rounded_to_tenth_million_are_excluded():
    """OTF 0001747777-26-000036: -5 footnote rows match -3 schedule rows within $50k."""
    facts = [
        _total(376_481_000),
        _fact('LSI Financing LLC | Specialty finance equity investment | Affiliated Issuer',
              'InvestmentOwnedAtFairValue', 230_950_000),
        _fact('LSI Financing LLC | Specialty finance equity investment | Affiliated Issuer',
              'InvestmentOwnedAtCost', 216_993_000),
        _fact('LSI Financing LLC', 'InvestmentOwnedAtFairValue', 231_000_000, decimals='-5'),
        _fact('Fifth Season Investments LLC | Specialty finance equity investment | Non-Affiliated Issuer',
              'InvestmentOwnedAtFairValue', 139_903_000),
        _fact('Fifth Season Investments LLC | Specialty finance equity investment | Non-Affiliated Issuer',
              'InvestmentOwnedAtCost', 130_689_000),
        _fact('Fifth Season Investments LLC', 'InvestmentOwnedAtFairValue', 139_900_000, decimals='-5'),
        _fact('LSI Financing 1 DAC | Specialty finance equity investment | Affiliated Issuer',
              'InvestmentOwnedAtFairValue', 5_628_000),
        _fact('LSI Financing 1 DAC | Specialty finance equity investment | Affiliated Issuer',
              'InvestmentOwnedAtCost', 5_556_000),
        _fact('LSI Financing 1 DAC', 'InvestmentOwnedAtFairValue', 5_600_000, decimals='-5'),
    ]
    portfolio = _portfolio(facts)
    assert portfolio.total_fair_value == Decimal('376481000.0')
    assert len(portfolio) == 3
    assert len(portfolio.excluded) == 3


@pytest.mark.fast
def test_costless_acronym_total_matches_single_holding():
    """OTF 0001747777-26-000036: BOCSO ($91.0M) restates BOCSO 2025-1 ($91.04M), not 2026-1."""
    facts = [
        _total(103_070_000),
        _fact(
            'Blue Owl Cross-Strategy Opportunities 2025-1 LLC '
            '(fka Blue Owl Cross-Strategy Opportunities LLC) | Specialty finance equity investment | Non-Affiliated Issuer',
            'InvestmentOwnedAtFairValue', 91_040_000,
        ),
        _fact(
            'Blue Owl Cross-Strategy Opportunities 2025-1 LLC '
            '(fka Blue Owl Cross-Strategy Opportunities LLC) | Specialty finance equity investment | Non-Affiliated Issuer',
            'InvestmentOwnedAtCost', 91_040_000,
        ),
        _fact(
            'Blue Owl Cross-Strategy Opportunities 2026-1 LLC | Specialty finance equity investment | Non-Affiliated Issuer',
            'InvestmentOwnedAtFairValue', 12_030_000,
        ),
        _fact(
            'Blue Owl Cross-Strategy Opportunities 2026-1 LLC | Specialty finance equity investment | Non-Affiliated Issuer',
            'InvestmentOwnedAtCost', 12_030_000,
        ),
        _fact('BOCSO', 'InvestmentOwnedAtFairValue', 91_000_000, decimals='-5'),
    ]
    portfolio = _portfolio(facts)
    assert portfolio.total_fair_value == Decimal('103070000.0')
    assert [e.investment.identifier for e in portfolio.excluded] == ['BOCSO']


@pytest.mark.fast
def test_missing_space_before_trailing_pipe_keeps_company_name():
    """OTF 0001747777-26-000036: '1| Non-Affiliated Issuer' parsed company as 'Specialty finance'."""
    label = (
        'us-gaap:InvestmentIdentifierAxis: '
        'AAM Series 1.1 Rail and Domestic Intermodal Feeder, LLC | '
        'Specialty finance equity investment 1| Non-Affiliated Issuer'
    )
    _, company_name, investment_type = _parse_investment_identifier(
        label, member_candidates=('specialty finance',),
    )
    assert company_name == 'AAM Series 1.1 Rail and Domestic Intermodal Feeder, LLC'
    assert investment_type == 'Equity'


@pytest.mark.fast
def test_footnote_breakdown_prefers_full_match_over_early_edge_match():
    """OBDC 0001655888-26-000069: all 7 Windows rows ($147.3M) beat 6 rows ($139.2M vs $139.5M)."""
    parts = [
        ('Midwest Custom Windows, LLC', 25_600_000),
        ('Greater Toronto Custom Windows, Corp.', 10_600_000),
        ('Garden State Custom Windows, LLC', 35_500_000),
        ('Long Island Custom Windows, LLC', 30_700_000),
        ('Jemico, LLC', 24_600_000),
        ('Atlanta Custom Windows, LLC', 12_200_000),
        ('Fairchester Custom Windows', 8_100_000),
    ]
    facts = [
        _total(286_743_000),
        _fact('Trucordia Insurance Holdings, LLC | Second lien senior secured loan | Non-Affiliated',
              'InvestmentOwnedAtFairValue', 139_500_000),
        _fact('Trucordia Insurance Holdings, LLC | Second lien senior secured loan | Non-Affiliated',
              'InvestmentOwnedAtCost', 148_674_000),
        _fact('Windows Entities | LLC Units | Non-Affiliated',
              'InvestmentOwnedAtFairValue', 147_243_000),
        _fact('Windows Entities | LLC Units | Non-Affiliated',
              'InvestmentOwnedAtCost', 60_319_000),
    ] + [
        _fact(name, 'InvestmentOwnedAtFairValue', value, decimals='-5')
        for name, value in parts
    ]
    portfolio = _portfolio(facts)
    assert sorted(inv.identifier for inv in portfolio) == [
        'Trucordia Insurance Holdings, LLC | Second lien senior secured loan | Non-Affiliated',
        'Windows Entities | LLC Units | Non-Affiliated',
    ]
    assert len(portfolio.excluded) == 7


@pytest.mark.fast
def test_footnote_breakdown_prefers_full_match_over_closer_short_match():
    """OBDC 0001655888-26-000033: 5 Windows rows ($119.6M) land $6k from an unrelated
    $119.606M loan, closer than all 7 ($138.7M) do to Windows Entities ($138.629M)."""
    parts = [
        ('Midwest Custom Windows, LLC', 24_100_000),
        ('Greater Toronto Custom Windows, Corp.', 10_000_000),
        ('Garden State Custom Windows, LLC', 33_400_000),
        ('Long Island Custom Windows, LLC', 28_900_000),
        ('Jemico, LLC', 23_200_000),
        ('Atlanta Custom Windows, LLC', 11_500_000),
        ('Fairchester Custom Windows', 7_600_000),
    ]
    loan = 'Hercules Borrower, LLC (dba The Vincit Group) | First lien senior secured loan | Non-Affiliated'
    windows = 'Windows Entities | LLC Units | Non-Affiliated'
    facts = [
        _total(258_235_000),
        _fact(loan, 'InvestmentOwnedAtFairValue', 119_606_000),
        _fact(loan, 'InvestmentOwnedAtCost', 119_282_000),
        _fact(windows, 'InvestmentOwnedAtFairValue', 138_629_000),
        _fact(windows, 'InvestmentOwnedAtCost', 60_319_000),
    ] + [
        _fact(name, 'InvestmentOwnedAtFairValue', value, decimals='-5')
        for name, value in parts
    ]
    portfolio = _portfolio(facts)
    assert portfolio.total_fair_value == Decimal('258235000.0')
    assert sorted(inv.identifier for inv in portfolio) == [loan, windows]
    assert len(portfolio.excluded) == 7


@pytest.mark.fast
def test_coarse_narrative_portfolio_totals_are_excluded():
    """OBDC 0001655888-26-000069: decimals='-7' BOCSO portfolio totals are not OBDC holdings."""
    facts = [
        _total(115_898_000),
        _fact('Blue Owl Cross-Strategy Opportunities LLC | Specialty finance equity investment | Affiliated',
              'InvestmentOwnedAtFairValue', 97_868_000),
        _fact('Blue Owl Cross-Strategy Opportunities LLC | Specialty finance equity investment | Affiliated',
              'InvestmentOwnedAtCost', 97_868_000),
        _fact('Blue Owl Cross-Strategy Opportunities 2026-1 LLC | Specialty finance equity investment | Non-Affiliated',
              'InvestmentOwnedAtFairValue', 18_030_000),
        _fact('Blue Owl Cross-Strategy Opportunities 2026-1 LLC | Specialty finance equity investment | Non-Affiliated',
              'InvestmentOwnedAtCost', 18_030_000),
        _fact('Blue Owl Cross-Strategy Opportunities LLC (BOCSO 2025)',
              'InvestmentOwnedAtFairValue', 720_000_000, decimals='-7'),
        _fact('Blue Owl Cross-Strategy Opportunities LLC (BOCSO 2025)',
              'InvestmentOwnedAtCost', 730_000_000, decimals='-7'),
        _fact('Blue Owl Cross-Strategy Opportunities LLC (BOCSO 2026)',
              'InvestmentOwnedAtFairValue', 350_000_000, decimals='-7'),
        _fact('Blue Owl Cross-Strategy Opportunities LLC (BOCSO 2026)',
              'InvestmentOwnedAtCost', 350_000_000, decimals='-7'),
    ]
    portfolio = _portfolio(facts)
    assert portfolio.total_fair_value == Decimal('115898000.0')
    assert sorted(e.investment.identifier for e in portfolio.excluded) == [
        'Blue Owl Cross-Strategy Opportunities LLC (BOCSO 2025)',
        'Blue Owl Cross-Strategy Opportunities LLC (BOCSO 2026)',
    ]


@pytest.mark.fast
def test_coarse_fund_without_a_related_holding_is_kept():
    """Silence check: a decimals='-6' fund on a schedule in thousands is the only
    disclosure of that holding, and two coarse rows of one fund do not vouch for each other."""
    funds = ['Granite Peak Credit Fund LP', 'Harbor Point Fund LP (Class A)', 'Harbor Point Fund LP (Class B)']
    facts = [
        _total(260_950_000),
        _fact('Acme Lending LLC | First lien senior secured loan',
              'InvestmentOwnedAtFairValue', 230_950_000),
        _fact('Acme Lending LLC | First lien senior secured loan',
              'InvestmentOwnedAtCost', 230_000_000),
        _fact('Delta Corp | Second lien senior secured loan',
              'InvestmentOwnedAtFairValue', 4_500_000),
        _fact('Delta Corp | Second lien senior secured loan',
              'InvestmentOwnedAtCost', 4_400_000),
        _fact('Echo Holdings LLC | First lien senior secured loan',
              'InvestmentOwnedAtFairValue', 3_500_000),
        _fact('Echo Holdings LLC | First lien senior secured loan',
              'InvestmentOwnedAtCost', 3_400_000),
        _fact('Foxtrot Inc | First lien senior secured loan',
              'InvestmentOwnedAtFairValue', 2_000_000),
        _fact('Foxtrot Inc | First lien senior secured loan',
              'InvestmentOwnedAtCost', 1_900_000),
    ]
    for name, value in zip(funds, (12_000_000, 5_000_000, 3_000_000)):
        facts += [
            _fact(name, 'InvestmentOwnedAtFairValue', value, decimals='-6'),
            _fact(name, 'InvestmentOwnedAtCost', value, decimals='-6'),
        ]
    portfolio = _portfolio(facts)
    assert portfolio.excluded == []
    assert portfolio.total_fair_value == Decimal('260950000.0')


@pytest.mark.fast
def test_precise_and_typed_rows_are_not_dropped():
    """Silence check: -3 rows differing by $50k and typed/detailed -7 rows remain kept."""
    facts = [
        _total(861_950_000),
        _fact('Acme Lending LLC | First lien senior secured loan',
              'InvestmentOwnedAtFairValue', 230_950_000),
        _fact('Acme Lending LLC | First lien senior secured loan',
              'InvestmentOwnedAtCost', 230_000_000),
        # Exact to thousands (-3), $50k away from the row above: must NOT drop
        _fact('Acme Lending LLC', 'InvestmentOwnedAtFairValue', 231_000_000, decimals='-3'),
        # Coarse (-7) but carries an instrument type: must NOT drop
        _fact('Delta Corp | First lien senior secured loan',
              'InvestmentOwnedAtFairValue', 400_000_000, decimals='-7'),
        _fact('Delta Corp | First lien senior secured loan',
              'InvestmentOwnedAtCost', 400_000_000, decimals='-7'),
    ]
    portfolio = _portfolio(facts)
    assert len(portfolio) == 3
    assert portfolio.excluded == []
