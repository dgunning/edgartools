"""
Regression test: an amended Form 3, 4 or 5 shows the securities it reports.

`documentType` is "4/A" on an amendment, and the rendering compared it with "4". No table was
filled in, so `to_html()`, and `filing.html()` and `filing.text()` with it, printed "No
non-derivative securities reported" for every amended form. A Form 3/A was also summarized as a
Form 4, and `print(form3)` said "No transactions reported".

NVIDIA's filing is a real amendment. The 3/A is a real Form 3 with its document type edited.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2287
"""
from pathlib import Path

import lxml.html
import pytest

import edgar.ownership.owners as owners_module
from edgar.ownership.forms import Form3, Form4
from edgar.sgml.text_extraction import ownership_xml_to_html

# NVIDIA Corp, Form 4/A of Nicholas P. Parker, accession 0002152188-26-000007: an award of
# 160,418 restricted stock units on 2026-09-09. The document as recorded in the cassette
# test_days_leaves_out_older_form4s.yaml.
NVIDIA = Path('tests/fixtures/ownership/nvidia_form4a_0002152188-26-000007.xml')
# Snowflake Inc., Form 3 of Berkshire Hathaway: 6,125,376 Class A shares
SNOWFLAKE = Path('data/form3.snow.nonderiv.xml')
# Snowflake Inc., Form 3 of Mark Garrett: 134,018 preferred shares and five stock options, no common stock
SNOWFLAKE_DERIVATIVES = Path('data/ownership/form3.snow.xml')
# Vertex, Form 4 with derivatives only. Like the 4/A 0001193125-26-487139, it has no <nonDerivativeTable>
VERTEX_DERIVATIVES = Path('data/ownership/VertexForm4.derivative-only.xml')


@pytest.fixture(autouse=True)
def offline_owners(monkeypatch):
    """Stub the reporting-owner CIK lookup, the only fetch in this parse path."""
    class StubEntity:
        def __init__(self, cik):
            self.data = type("Data", (), {"is_company": False})()

    monkeypatch.setattr(owners_module, "Entity", StubEntity)


def _table_one(html: str) -> list:
    table = lxml.html.fromstring(html).xpath('//table[@class="ReportTable"]')[0]
    return [[' '.join(cell.text_content().split()) for cell in row] for row in table.xpath('./tbody/tr')]


def _amended_form3(path: Path) -> Form3:
    xml = path.read_text()
    assert xml.count('<documentType>3</documentType>') == 1
    return Form3.parse_xml(xml.replace('<documentType>3</documentType>', '<documentType>3/A</documentType>'))


@pytest.fixture
def form3_amendment() -> Form3:
    return _amended_form3(SNOWFLAKE)


def test_form4_amendment_shows_its_transaction():
    html = ownership_xml_to_html(NVIDIA.read_text(), form='4/A')
    row, = _table_one(html)

    assert row[:2] == ['Common Stock', '09/09/2026']
    # Code, amount, acquired or disposed, owned afterwards, direct or indirect
    assert (row[3], row[5], row[6], row[8], row[9]) == ('A', '160,418', 'A', '160,418', 'D')


def test_form4_amendment_keeps_its_name_and_gets_its_title():
    text = lxml.html.fromstring(ownership_xml_to_html(NVIDIA.read_text(), form='4/A')).text_content()

    assert 'FORM 4/A' in text
    assert 'STATEMENT OF CHANGES IN BENEFICIAL OWNERSHIP' in text


def test_form3_amendment_shows_its_holding(form3_amendment):
    row, = _table_one(form3_amendment.to_html())

    assert row[:2] == ['Class A Common Stock', '6,125,376']


def test_form3_amendment_is_an_initial_statement(form3_amendment):
    assert form3_amendment.get_ownership_summary().total_shares == 6_125_376
    assert 'Class A Common Stock: 6,125,376 shares' in form3_amendment.to_context()
    assert '6,125,376' in repr(form3_amendment)


def test_form3_amendment_prints_its_common_stock_table(form3_amendment):
    printed = repr(form3_amendment.non_derivative_table)

    assert 'Common Stock Holdings' in printed
    assert '6,125,376' in printed


def test_form3_amendment_prints_its_derivative_table():
    form3 = _amended_form3(SNOWFLAKE_DERIVATIVES)
    printed = repr(form3.derivative_table)

    assert 'Series E Preferred' in printed and '134,018' in printed
    assert printed.count('Stock Option') == 5


@pytest.mark.parametrize('document_type', ['3', '3/A'])
def test_form3_with_only_derivatives_prints_an_empty_common_stock_table(document_type):
    # This used to raise AttributeError
    xml = SNOWFLAKE_DERIVATIVES.read_text().replace('<documentType>3</documentType>', f'<documentType>{document_type}</documentType>')

    assert 'Holdings' not in repr(Form3.parse_xml(xml).non_derivative_table)


def test_form4_with_only_derivatives_prints_an_empty_common_stock_table():
    # This used to raise AttributeError
    form4 = Form4.parse_xml(VERTEX_DERIVATIVES.read_text())

    assert not form4.non_derivative_table.has_transactions
    assert 'Common stock' in repr(form4.non_derivative_table)
