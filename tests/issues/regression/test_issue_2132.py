"""Regression test: percent-headed identifiers named the schedule heading as the company.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2132

Four filers print each schedule heading with its share of net assets in front
of the company in the Investment Identifier: PNNT (10-Q 0000950170-25-069165)
"Investments in Non-Controlled, Non-Affiliated Portfolio Companies - 148.3%
First Lien Secured Debt - 78.4% Issuer Name <Company> Maturity ...", PFLT
(10-Q 0000950170-25-069167) the same without "Issuer Name", SAR (10-Q
0001213900-26-107187) "Control investments - 12.8% - <Company> - <Industry> -
<Instrument>", GSBD (10-Q 0001193125-26-450076) "Investment Debt Investments –
217.3% United States - 204.3% 1st Lien/Senior Secured Debt - 195.7% <Company>
Industry ...". The parse took a heading for the company: PFLT's company_name
was "in Non-Controlled, Non-Affiliated Portfolio Companies - 198.1%".

Every identifier below is verbatim from those filings, or from BCSF, KBDC and
FDUS for the identifiers that must not change. Offline: `member_candidates=()`
needs no filing.
"""

import pytest

from edgar.bdc.investments import _percent_headed_fields, parse_investment_identifier


@pytest.mark.parametrize(
    ('identifier', 'company_name', 'investment_type'),
    [
        # PNNT: the issue's example; "Funded Revolver" follows the name without a dash.
        ('Investments in Non-Controlled, Non-Affiliated Portfolio Companies - 148.3% First Lien Secured Debt '
         '- 78.4% Issuer Name CJX Borrower, LLC Funded Revolver Maturity -7/13/2027 Industry Media Current '
         'Coupon 10.07 % Basis Point Spread Above Index 3M SOFR+576',
         'CJX Borrower, LLC', 'First Lien Secured Debt'),
        # PNNT: "... - 26.3% of Net Assets".
        ('Investments in Non-Controlled, Non-Affiliated Portfolio Companies - 148.3% Common Equity/Partnership '
         'Interests/Warrants - 26.3% of Net Assets Issuer Name AG Investco LP Industry Business Services',
         'AG Investco LP', 'Common Equity/Partnership Interests/Warrants'),
        # PNNT: a heading that names the company before its instrument; the facility after a dash.
        ('Investments in Non-Controlled, Affiliated Portfolio Companies - 2.3% of Net Assets Walker Edison '
         'Furniture Company LLC First Lien Secured Debt - 0.4% Issuer Name Walker Edison Furniture Company LLC '
         '- Junior Revolver Maturity 03/01/2029 Industry Home and Office Furnishings',
         'Walker Edison Furniture Company LLC', 'First Lien Secured Debt'),
        # PFLT: "Equity/" before.
        ('Investments in Non-Controlled, Non-Affiliated Portfolio Companies - 198.1% Common Equity/Warrants - '
         '15.1% By Light Investco LP Industry High Tech Industries',
         'By Light Investco LP', 'Common Equity/Warrants'),
        ('Investments in Non-Controlled, Non-Affiliated Portfolio Companies - 198.1% First Lien Secured Debt - '
         '174.5% Dynata, LLC - Last-Out Term Loan Maturity 10/16/2028 Industry Business Services Current Coupon '
         '10.08% Basis Point Spread Above Index 3M SOFR+ 576',
         'Dynata, LLC', 'First Lien Secured Debt'),
        # SAR: "- 299.4% - ComForCare Health Care - Healthcare Services -" before.
        ('Non-control/Non-affiliate investments - 299.4% - ComForCare Health Care - Healthcare Services - First '
         'Lien Term Loan (3M USD TERM SOFR+6.25%), 10.05% Cash, 12/31/2028',
         'ComForCare Health Care', 'Term Loan'),
        # SAR: a doubled percent sign, and no space before the dash.
        ('Non-control/Non-affiliate investments - 299.4%% - Artemis Wax Corp.- Consumer Services - Delayed Draw '
         'Term Loan - (1M USD TERM SOFR+6.75%), 10.46% Cash, 5/20/2029',
         'Artemis Wax Corp.', 'Delayed Draw Term Loan'),
        # SAR: no industry; typed Unknown and dropped from the portfolio before.
        ('Control investments - 12.8% - Saratoga Senior Loan Fund I JV, LLC - Membership Interest',
         'Saratoga Senior Loan Fund I JV, LLC', 'Membership Interest'),
        # GSBD: "217.3% United States - 204.3% 1st Lien/Senior" before.
        ('Investment Debt Investments – 217.3% United States - 204.3% 1st Lien/Senior Secured Debt - 195.7%- '
         'Heartland Home Services, Inc. Industry Diversified Consumer Services Interest Rate 10.17% Reference '
         'Rate and Spread S + 6.00% Maturity 12/15/26',
         'Heartland Home Services, Inc.', '1st Lien/Senior Secured Debt'),
        # GSBD: the percent sign left out ("195.7Blast").
        ('Investment Debt Investments - United States - 204.3% 1st Lien/Senior Secured Debt - 195.7Blast Bidco '
         'Inc. (dba Bazooka Candy Brands) Industry Consumer Staples Distribution & Retail Interest Rate 10.07% '
         'Reference Rate and Spread S + 6.00% Maturity 10/04/30',
         'Blast Bidco Inc. (dba Bazooka Candy Brands)', '1st Lien/Senior Secured Debt'),
        # GSBD: the instrument heading without its percent.
        ('Investment Debt Investments -217.3% United States - 204.2% 2nd Lien/Senior Secured Debt - Tiger '
         'Acquisition, LLC (dba Sabre Industries) Industry Wireless Telecommunication Services Interest Rate '
         '9.15% Reference Rate and Spread S + 5.25% Maturity 05/01/34',
         'Tiger Acquisition, LLC (dba Sabre Industries)', '2nd Lien/Senior Secured Debt'),
        # GSBD: parsed right before; still right.
        ('Investment Debt Investments – 217.3% United States – 204.3% 1st Lien/Senior Secured Debt – 195.7% '
         'Zarya HoldCo, Inc. (dba Eptura) Industry Real Estate Mgmt. & Development Interest Rate 10.26% '
         'Reference Rate and Spread S + 6.50% Maturity 07/01/27',
         'Zarya HoldCo, Inc. (dba Eptura)', '1st Lien/Senior Secured Debt'),
    ],
)
def test_a_percent_headed_identifier_names_the_company(identifier, company_name, investment_type):
    parsed = parse_investment_identifier(identifier)

    assert parsed.company_name == company_name
    assert parsed.investment_type == investment_type


@pytest.mark.parametrize(
    'identifier',
    [
        # Subtotals and roll-ups keep their current names: nothing follows the headings,
        'Investments in Non-Controlled, Non-Affiliated Portfolio Companies - 148.3% First Lien Secured Debt - 78.4%',
        'Related Party PSLF Investments - 1004.3%',
        # or what follows is the filer's "Total".
        'Non-control/Non-affiliate investments - 299.4% - Total Consumer Services',
        'Non-control/Non-affiliate investments - 299.4% - LFR Chicken LLC - Restaurant - Total Restaurant',
        # PNNT's joint venture portfolio is not PNNT's own holdings.
        'Related Party PSLF First Lien Secured Debt - 1002.1% Issuer Name Dr. Squatch, LLC Maturity 08/31/27 '
        'Industry Personal and Non-Durable Consumer Products Current Coupon 9.67% Basis Point Spread Above Index '
        'SOFR+535',
        # A company and loan up to their first coupon are not a heading (BCSF 0001193125-26-453699,
        # FDUS 0001193125-26-449784, KBDC 0001193125-26-449830).
        'Non-controlled/Non-Affiliated Investments High Tech Industries LogRhythm, Inc. First Lien Senior '
        'Secured Loan SOFR Floor 1.00% Spread 7.50% PIK Interest Rate 11.32% Maturity Date 7/2/2029',
        'Non-control/Non-affiliate Investments Pinnergy, Ltd. Oil & Gas Services Subordinated Rate Cash 10.00% '
        'Rate PIK 0.00% Investment date 6/30/2022 Maturity 6/30/2027',
        'Debt Investments - Wireless telecommunication services - Centerline Communications, LLC - First lien '
        'senior secured loan - Interest Rate 12.22% - Spread 8.15% - Reference SOFR(Q) - Maturity Date 6/1/2028',
    ],
)
def test_other_identifiers_are_left_to_the_other_parsers(identifier):
    assert _percent_headed_fields(identifier) is None



def test_a_footnote_mark_in_a_heading_does_not_end_it():
    """GSBD marks a heading with its footnote: "1st Lien/Last-Out Unitranche (14) - 9.5%". The heading
    chain stopped at "(14)", so ten loans were named after it and typed Unclassified."""
    identifier = ('Investment Debt Investments – 226.3% United States – 214.3% 1st Lien/Last-Out Unitranche (14) '
                  '- 9.5% K2 Towers III, LLC Industry Wireless Telecommunication Services Interest Rate 8.37% '
                  'Reference Rate and Spread S + 4.67% Maturity 12/06/28')
    assert _percent_headed_fields(identifier) == ('K2 Towers III, LLC', '1st Lien/Last-Out Unitranche')


@pytest.mark.parametrize(
    ('identifier', 'member_candidates', 'company_name', 'investment_type'),
    [
        # PNNT: the filing's member is "AKW Holdings Limited"; the cut must not leave "(" of "(GBP)".
        ('Investments in Controlled, Affiliated Portfolio Companies - 77.8% First Lien Secured Debt - 21.5% '
         'Issuer Name AKW Holdings Limited (GBP) Maturity 03/15/2027 Industry Healthcare, Education and '
         'Childcare Current Coupon 12.16% (PIK 5.47%) Basis Point Spread Above Index 3M SOFR+700',
         ('akw holding limited',), 'AKW Holdings Limited', 'First Lien Secured Debt'),
        # PFLT prints its fields in capitals; the member bounds the company before the facility.
        ('INVESTMENTS IN CONTROLLED, AFFILIATED PORTFOLIO COMPANIES—40.0% FIRST LIEN SECURED DEBT—31.3% '
         'MARKETPLACE EVENTS, LLC - SUPER PRIORITY FIRST LIEN TERM LOAN, MATURITY 09/30/2025 INDUSTRY '
         'MEDIADiversified and Production Current Coupon 10.26% Basis Point Spread Above Index 3 M S O F R+540',
         ('marketplace event l l c', 'marketplace event llc'), 'MARKETPLACE EVENTS, LLC', 'FIRST LIEN SECURED DEBT'),
    ],
)
def test_the_filings_members_bound_the_company(identifier, member_candidates, company_name, investment_type):
    assert _percent_headed_fields(identifier, member_candidates) == (company_name, investment_type)
