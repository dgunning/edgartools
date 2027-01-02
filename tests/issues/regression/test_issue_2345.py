"""40-F Dividends must start and end at the linked AIF chapter headings.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2345

Reduced offline HTML reproductions of Manulife FY2025 (EX-99.3, page 20)
and Shopify FY2023 (EX-1.1, pages 63-64). The exhibits are supplied directly
to isolate chapter boundaries from attachment discovery.
"""
import pytest

from edgar import Filing
from edgar.company_reports import FortyF

pytestmark = [pytest.mark.fast, pytest.mark.regression]


# Reduced structure of Manulife Financial Corp's 40-F, 0001086888-26-000003,
# EX-99.3 (aiffebruary2026.htm). The ownership anchor precedes a page marker.
def _manulife_aif():
    report = FortyF(Filing(company='Manulife Financial Corp', cik=1086888, form='40-F',
                           filing_date='2026-02-11', accession_no='0001086888-26-000003'))
    report.aif_html = (
        '<table><tr><td>TABLE OF CONTENTS</td><td>Annual Information Form</td></tr>'
        '<tr><td>GOVERNMENT REGULATION</td><td><a href="#reg">8</a></td></tr>'
        '<tr><td>GENERAL DESCRIPTION OF CAPITAL STRUCTURE</td><td><a href="#capital">16</a></td></tr>'
        '<tr><td><a href="#div">DIVIDENDS</a></td><td><a href="#div">20</a></td></tr>'
        '<tr><td><a href="#next">CONSTRAINTS ON OWNERSHIP OF SHARES</a></td><td>21</td></tr></table>'
        + '<p>Forward-looking statements.</p>' * 210
        + '<div id="reg">GOVERNMENT REGULATION</div>'
        '<div>Restrictions on Shareholder Dividends and Capital Transactions</div>'
        '<p>Capital restrictions apply.</p>'
        + '<p>Regulatory information.</p>' * 20
        + '<div id="capital">GENERAL DESCRIPTION OF CAPITAL STRUCTURE</div>'
        + '<p>Common shares.</p>' * 25
        + '<div id="div"></div><div>DIVIDENDS</div>'
        '<div>The declaration and payment of dividends and the amount thereof is subject to the discretion of the Board</div>'
        '<table><tr><td>Common Shares</td><td>$1.7600</td></tr></table>'
        '<div id="next"></div><div>Page | 21</div>'
        '<div>CONSTRAINTS ON OWNERSHIP OF SHARES</div><p>Ownership restrictions apply.</p>'
    )
    return report


def test_manulife_dividends_uses_linked_heading_and_next_boundary():
    report = _manulife_aif()
    opening = 'The declaration and payment of dividends'
    section = report.section('Dividends')
    assert section.text().startswith('DIVIDENDS ' + opening)
    assert 'discretion of the Board' in section.text()
    assert section.text().endswith('$1.7600')  # FY2025 common-share dividends, AIF p. 20
    assert report.dividends == report['Dividends'] == section.text()
    assert 'Capital Transactions' not in report.dividends
    assert 'Ownership restrictions' not in report.dividends
    assert opening not in report.capital_structure
    assert 'Restrictions on Shareholder' in report['Government Regulation']
    assert 'Ownership restrictions' in report['Constraints On Ownership Of Shares']
    assert report.items.count('Dividends') == 1
    assert section.detection_method == 'toc'


@pytest.mark.parametrize('bad_link', ['#missing', '#reg', '#capital', 'other.htm#div', ''])
def test_inconsistent_aif_links_keep_heading_fallback(bad_link):
    report = _manulife_aif()
    report.aif_html = report.aif_html.replace('href="#div"', f'href="{bad_link}"')
    assert report.section('Dividends').detection_method == 'aif_heading'


@pytest.mark.parametrize(('before', 'after'), [
    ('<div id="div"></div>', '<div id="div"></div><a name="div"></a>'),
    ('<a href="#next">CONSTRAINTS ON OWNERSHIP OF SHARES</a>', 'CONSTRAINTS ON OWNERSHIP OF SHARES'),
    ('<a href="#div">20</a>', '<a href="#next">20</a>'),
    ('<div id="div"></div><div>DIVIDENDS</div>', '<div id="div">DIVIDENDS AND CAPITAL TRANSACTIONS</div>'),
])
def test_unreliable_contents_keep_heading_scan(before, after):
    report = _manulife_aif()
    report.aif_html = report.aif_html.replace(before, after)
    assert report.section('Dividends').detection_method == 'aif_heading'


def test_out_of_order_headings_keep_heading_scan():
    report = _manulife_aif()
    heading = '<div id="div"></div><div>DIVIDENDS</div>'
    report.aif_html = report.aif_html.replace(heading, '').replace('<div id="capital">', heading + '<div id="capital">')
    assert report.section('Dividends').detection_method == 'aif_heading'


def test_shopify_page_column_stops_dividends_at_capital_structure():
    # Shopify, 0001594805-24-000007, EX-1.1. The first link lands above
    # the document title and issuer name. Capital Structure has no "Description of".
    report = FortyF(Filing(company='SHOPIFY INC.', cik=1594805, form='40-F',
                           filing_date='2024-02-13', accession_no='0001594805-24-000007'))
    report.aif_html = """
        <div>Table of Contents</div><table><tr><td>Section</td><td>Page Number</td></tr>
        <tr><td>General Matters</td><td><a href="#intro">3</a></td></tr>
        <tr><td>Risk Factors</td><td><a href="#risk">27</a></td></tr>
        <tr><td>Dividends and Distributions</td><td><a href="#div">63</a></td></tr>
        <tr><td>Capital Structure</td><td><a href="#capital">64</a></td></tr>
        <tr><td>Legal Proceedings and Regulatory Actions</td><td><a href="#legal">83</a></td></tr>
        </table>
        <div id="intro"></div><div>ANNUAL INFORMATION FORM</div><div>SHOPIFY INC.</div>
        <div>GENERAL MATTERS</div><div id="risk">RISK FACTORS</div>
        <div id="div">DIVIDENDS AND DISTRIBUTIONS</div>
        <p>We have, to date, not declared or paid any dividends or distributions on our securities.</p>
        <div id="capital">CAPITAL STRUCTURE</div><div>Common shares</div>
        <div id="legal">LEGAL PROCEEDINGS AND REGULATORY ACTIONS</div><p>Legal details</p>
    """
    assert 'not declared or paid any dividends' in report.dividends
    assert 'CAPITAL STRUCTURE' not in report.dividends
    assert 'Common shares' not in report.dividends
    assert 'Common shares' in report['Capital Structure']
    assert 'Legal Proceedings' in report.items
    assert report.legal_proceedings == report['Legal Proceedings And Regulatory Actions']
