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
from edgar.ownership.forms import Form3
from edgar.sgml.text_extraction import ownership_xml_to_html

# NVIDIA Corp, Form 4/A of Nicholas P. Parker, accession 0002152188-26-000007: an award of
# 160,418 restricted stock units on 2026-09-09. The document as recorded in the cassette
# test_days_leaves_out_older_form4s.yaml.
NVIDIA = Path('tests/fixtures/ownership/nvidia_form4a_0002152188-26-000007.xml')
# Snowflake Inc., Form 3 of Berkshire Hathaway: 6,125,376 Class A shares
SNOWFLAKE = Path('data/form3.snow.nonderiv.xml')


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


@pytest.fixture
def form3_amendment() -> Form3:
    xml = SNOWFLAKE.read_text()
    assert xml.count('<documentType>3</documentType>') == 1
    return Form3.parse_xml(xml.replace('<documentType>3</documentType>', '<documentType>3/A</documentType>'))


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
