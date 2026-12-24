"""
Regression test: the dollar value of a derivative transaction on a Form 4.

Column 8 of Table II is the "Price of Derivative Security": what was paid for one
option, warrant or preferred share. Column 5 is how many of them changed hands.
`get_transaction_activities()` multiplied column 8 by column 7, the shares the
derivatives convert into, so the value was wrong whenever one derivative does not
stand for exactly one share.

TeraWulf's filing is a real one that is not one-for-one. Vertex's is one-for-one, and the
edge cases here are that filing with its numbers edited by hand.

GitHub PR: https://github.com/dgunning/edgartools/pull/2210
"""
import re
from pathlib import Path

import pytest

import edgar.ownership.owners as owners_module
from edgar.ownership.forms import Form4

# Vertex Pharmaceuticals, accession 0001209191-20-055264: 196.356 deferred stock units
# at $222.81, for 196.356 common shares.
VERTEX = Path('data/ownership/VertexForm4.derivative-only.xml')
# TeraWulf, accession 0001083301-25-000118: 250 Series A preferred shares at $1,000,
# converted into 35,487 common shares.
TERAWULF = Path('data/ownership/TeraWulfForm4.preferred-conversion.xml')
SNOWFLAKE = Path('data/form4.snow.xml')


@pytest.fixture(autouse=True)
def offline_owners(monkeypatch):
    """Stub the reporting-owner CIK lookup, the only fetch in this parse path."""
    class StubEntity:
        def __init__(self, cik):
            self.data = type("Data", (), {"is_company": False})()

    monkeypatch.setattr(owners_module, "Entity", StubEntity)


def _set(xml: str, element: str, content: str) -> str:
    """Replace what is inside the one `element` of the form."""
    edited, count = re.subn(rf'(<{element}>).*?(</{element}>)', rf'\g<1>{content}\g<2>', xml, flags=re.S)
    assert count == 1
    return edited


def _derivative_form(shares='<value>100</value>', price='<value>10</value>',
                     underlying='<value>1000</value>', exercise_price='<value>3</value>') -> Form4:
    """100 preferred shares bought at $10 each, converting into 1,000 common shares."""
    xml = VERTEX.read_text()
    xml = _set(xml, 'transactionShares', shares)
    xml = _set(xml, 'transactionPricePerShare', price)
    xml = _set(xml, 'underlyingSecurityShares', underlying)
    xml = _set(xml, 'conversionOrExercisePrice', exercise_price)
    return Form4.parse_xml(xml)


def _activity(form4: Form4):
    activity, = form4.get_transaction_activities()
    return activity


def test_terawulf_preferred_conversion_as_filed():
    """250 x $1,000 = $250,000. It was 35,487 x $1,000 = $35,487,000."""
    trades = Form4.parse_xml(TERAWULF.read_text()).get_transaction_activities()
    preferred, = [t for t in trades if t.security_type == 'derivative']

    assert preferred.security_title == 'Series A Convertible Preferred Stock'
    assert preferred.value_numeric == 250_000
    assert preferred.shares_numeric == 35_487


def test_value_is_price_times_derivatives_traded():
    """100 x $10 = $1,000. It was 1,000 x $10 = $10,000."""
    activity = _activity(_derivative_form())

    assert activity.value_numeric == 1000
    # The columns beside it keep their meaning: underlying shares and exercise price
    assert activity.shares_numeric == 1000
    assert activity.price_numeric == 3


def test_one_derivative_for_less_than_one_share():
    """The error goes the other way: 100 x $10 = $1,000, and it was 50 x $10 = $500."""
    assert _activity(_derivative_form(underlying='<value>50</value>')).value_numeric == 1000


def test_value_reaches_the_dataframe_and_the_ai_context():
    summary = _derivative_form().get_ownership_summary()

    assert summary.to_dataframe().iloc[0]['Value'] == 1000

    context = _derivative_form().to_context()
    assert '($1,000)' in context
    assert '($10,000)' not in context


def test_value_does_not_need_the_underlying_share_count():
    """Column 7 can hold only a footnote. 100 x $10 is still $1,000; it was 0."""
    assert _activity(_derivative_form(underlying='<footnoteId id="F1"/>')).value_numeric == 1000


def test_no_value_without_the_number_of_derivatives():
    """A form may give a total amount instead of a count. The parser does not read
    that amount, so no value is reported; it was 1,000 x $10 = $10,000."""
    assert _activity(_derivative_form(shares='')).value == 0


@pytest.mark.parametrize('price', ['<footnoteId id="F1"/>', '<value>0</value>'])
def test_no_price_still_means_no_value(price):
    """Control: a footnoted or zero price gave 0 and still does."""
    assert _activity(_derivative_form(price=price)).value == 0


def test_one_for_one_filing_is_unchanged():
    """Control, the filing as filed: 196.356 x $222.81 = $43,750.08036."""
    activity = _activity(Form4.parse_xml(VERTEX.read_text()))

    assert activity.value_numeric == pytest.approx(43750.08036)


def test_common_stock_value_is_unchanged():
    """Control: the rows of Table I do not pass through this rule."""
    trades = Form4.parse_xml(SNOWFLAKE.read_text()).get_transaction_activities()
    sales = [t for t in trades if t.transaction_type == 'sale']

    assert len(sales) == 5
    for sale in sales:
        assert sale.value_numeric == pytest.approx(sale.shares_numeric * sale.price_numeric)
