"""
Regression test: holdings in the HTML of Forms 3, 4 and 5 sit under the right headings.

`to_html()` is also what `filing.html()` and `filing.text()` show for these forms.

- Table II of a Form 3 has 6 columns. The rows were built with the 14 cells of a Form 4, so the
  exercise price was printed under "Date Exercisable and Expiration Date", and the rest under
  no heading at all.
- The "Direct (D) or Indirect (I)" column was blank for every non-derivative holding, and the
  nature of ownership was blank for every derivative holding.
- A holding whose D code has a footnote was stored as not direct.
- A Form 4 or 5 that reports holdings and no transactions showed no holdings.

Ground truth for the Form 3 is the SEC's own rendering of it, data/ownership/form3.snow.html.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2289
"""
from pathlib import Path

import lxml.html
import pytest

import edgar.ownership.owners as owners_module
from edgar.ownership.forms import Form3, Form4, Form5

# Snowflake Inc., Form 3 of Mark Garrett (CIK 1246215), accession 0001628280-20-013629: options and preferred stock only
SNOW_FORM3 = Path('data/ownership/form3.snow.xml')
# Snowflake Inc., Form 3 of Berkshire Hathaway, 2020-09-18: common stock held indirectly
SNOW_FORM3_COMMON = Path('data/form3.snow.nonderiv.xml')
# Snowflake Inc., Form 5 for the fiscal year ended 2022-01-31: one gift, two trusts
SNOW_FORM5 = Path('data/ownership/form5.snow.xml')


@pytest.fixture(autouse=True)
def offline_owners(monkeypatch):
    """Stub the reporting-owner CIK lookup, the only fetch in this parse path."""
    class StubEntity:
        def __init__(self, cik):
            self.data = type("Data", (), {"is_company": False})()

    monkeypatch.setattr(owners_module, "Entity", StubEntity)


def _table(form, number: int):
    """(headings of the last header row, body rows) of Table I or II, as text."""
    table = lxml.html.fromstring(form.to_html()).xpath('//table[@class="ReportTable"]')[number - 1]
    rows = [[' '.join(cell.text_content().split()) for cell in row] for row in table.xpath('./thead/tr | ./tbody/tr')]
    header_rows = len(table.xpath('./thead/tr'))
    return rows[header_rows - 1], rows[header_rows:]


def test_form3_derivative_holdings_match_their_headings():
    headings, rows = _table(Form3.parse_xml(SNOW_FORM3.read_text()), 2)

    assert [len(row) for row in rows] == [len(headings)] * 6
    option = dict(zip(headings, rows[1], strict=True))
    assert option['1. Title of Derivative Security (Instr. 5)'] == 'Stock Option (Right to Buy)'
    # It was "$3.74", the exercise price
    assert option['2. Date Exercisable and Expiration Date (Month/Day/Year)'] == '[F5] - 04/14/2028'
    assert option['3. Title and Amount of Securities Underlying Derivative Security (Instr. 4)'] == \
        'Class B Common Stock [F2,F3] - 383,594'
    assert option['4. Conversion or Exercise Price of Derivative Security'] == '$3.74'
    assert option['5. Ownership Form: Direct (D) or Indirect (I) (Instr. 5)'] == 'D'
    assert option['6. Nature of Indirect Beneficial Ownership (Instr. 5)'] == ''


def test_form3_derivative_holdings_say_how_they_are_owned():
    _, rows = _table(Form3.parse_xml(SNOW_FORM3.read_text()), 2)

    assert [row[4:] for row in rows] == [
        ['I', 'Limited Partnership [F4]'], ['D', ''],
        ['I', 'Trust [F6]'], ['I', 'Trust [F7]'], ['I', 'Trust [F8]'], ['I', 'Trust [F9]'],
    ]


def test_form3_common_stock_says_direct_or_indirect():
    _, rows = _table(Form3.parse_xml(SNOW_FORM3_COMMON.read_text()), 1)

    assert rows == [['Class A Common Stock', '6,125,376', 'I', 'See footnote [F1]']]


def test_form5_holdings_say_direct_or_indirect():
    _, rows = _table(Form5.parse_xml(SNOW_FORM5.read_text()), 1)

    # The gift, then the two trusts, which had no D/I code
    assert [(row[8], row[9]) for row in rows] == [('54,666', 'D'), ('151,188', 'I'), ('125,737', 'I')]


# The cases below edit a real filing, because no recorded one has them.

def test_a_footnote_on_the_code_keeps_a_holding_direct():
    xml = SNOW_FORM3_COMMON.read_text()
    code = '<value>I</value>'
    assert xml.count(code) == 1
    form = Form3.parse_xml(xml.replace(code, '<value>D</value><footnoteId id="F1"/>'))

    assert form.non_derivative_table.holdings.data.Direct.tolist() == ['Yes']
    assert _table(form, 1)[1][0][2] == 'D'


def test_a_missing_code_is_left_blank():
    form = Form3.parse_xml(SNOW_FORM3_COMMON.read_text().replace('<value>I</value>', ''))

    assert _table(form, 1)[1][0][2] == ''


def test_form5_shows_holdings_without_transactions():
    xml = SNOW_FORM5.read_text()
    start, end = xml.index('<nonDerivativeTransaction>'), xml.index('</nonDerivativeTransaction>')
    form = Form5.parse_xml(xml[:start] + xml[end + len('</nonDerivativeTransaction>'):])

    assert [(row[8], row[9]) for row in _table(form, 1)[1]] == [('151,188', 'I'), ('125,737', 'I')]


def test_form4_derivative_holdings_say_how_they_are_owned():
    xml = SNOW_FORM3.read_text().replace('<documentType>3</documentType>', '<documentType>4</documentType>')
    _, rows = _table(Form4.parse_xml(xml), 2)

    assert [row[12:] for row in rows] == [
        ['I', 'Limited Partnership [F4]'], ['D', ''],
        ['I', 'Trust [F6]'], ['I', 'Trust [F7]'], ['I', 'Trust [F8]'], ['I', 'Trust [F9]'],
    ]
