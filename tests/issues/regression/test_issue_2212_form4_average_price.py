"""
Regression test: the average buy and sell price of a Form 4 or 5 summary.

The printed `AVG BUY PRICE` and `AVG SELL PRICE` divided by the shares of every trade,
also of those with no price on the form (often only a footnote). That counts them as
sold for $0. `to_dataframe(detailed=False)` left them out, so the two disagreed. It also
left out trades with a stated price of 0, which is a price.

GitHub PR: https://github.com/dgunning/edgartools/pull/2212
"""
import io
import re
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from rich.console import Console

import edgar.ownership.owners as owners_module
from edgar.ownership.core import compute_average_price
from edgar.ownership.forms import Form4
from edgar.ownership.summary import TransactionSummary
from edgar.ownership.summary_records import TransactionActivity

# BGC Group, Howard W. Lutnick, accession 0001437749-25-030570: four sales. Three have
# only a footnote for a price (96,313,001, 3,946,149 and 600,939 shares); the fourth is
# 8,973,721 shares at $9.2082.
BGC = Path('data/ownership/BGCForm4.unpriced-sales.xml')
# Snowflake, Michael Scarpelli, 2022-12-13: every sale is priced.
SNOWFLAKE = Path('data/form4.snow.xml')
SNOWFLAKE_SALES = [(73_170, 150.841), (74_907, 151.814), (41_986, 152.655), (5_496, 153.872), (4_441, 154.76)]
SNOWFLAKE_AVERAGE = 151.756548  # sum of shares x price, / 200,000

NO_PRICE = '<footnoteId id="F1"/>'


@pytest.fixture(autouse=True)
def offline_owners(monkeypatch):
    """Stub the reporting-owner CIK lookup, the only fetch in this parse path."""
    class StubEntity:
        def __init__(self, cik):
            self.data = type("Data", (), {"is_company": False})()

    monkeypatch.setattr(owners_module, "Entity", StubEntity)


def _printed(summary: TransactionSummary, label: str) -> str:
    """The value on one line of the printed summary."""
    console = Console(width=200, file=io.StringIO())
    console.print(summary)
    line, = [line for line in console.file.getvalue().splitlines() if label in line]
    return line.strip('│ ').removeprefix(label).strip()


def _in_dataframe(summary: TransactionSummary, column: str):
    """The value in the one-row DataFrame, or None if it has no such column."""
    df = summary.to_dataframe(detailed=False)
    return df[column].iloc[0] if column in df else None


def _summary(*trades) -> TransactionSummary:
    """A summary of (type, shares, price) trades."""
    return TransactionSummary(
        reporting_date='2025-11-07', issuer_name='Issuer', issuer_ticker='ISS', insider_name='Insider',
        position='Director', form_type='4',
        transactions=[TransactionActivity(transaction_type=kind, code='P' if kind == 'purchase' else 'S',
                                          shares=shares, price_per_share=price, value=shares * (price or 0))
                      for kind, shares, price in trades])


def _form(*prices: str) -> TransactionSummary:
    """The Snowflake form with one sale of 100 shares per price, parsed from XML."""
    xml = SNOWFLAKE.read_text()
    sale = next(row for row in re.findall(r'<nonDerivativeTransaction>.*?</nonDerivativeTransaction>', xml, re.S)
                if '<transactionCode>S<' in row)
    sale = re.sub(r'(<transactionShares>\s*<value>)\d+', r'\g<1>100', sale)
    rows = ''.join(re.sub(r'(<transactionPricePerShare>).*?(</transactionPricePerShare>)',
                          rf'\g<1>{price}\g<2>', sale, flags=re.S) for price in prices)
    xml = re.sub(r'(<nonDerivativeTable>).*?(</nonDerivativeTable>)', rf'\g<1>{rows}\g<2>', xml, flags=re.S)
    return Form4.parse_xml(xml).get_ownership_summary()


def test_real_filing_with_one_priced_sale_of_four():
    summary = Form4.parse_xml(BGC.read_text()).get_ownership_summary()
    # Before: 8,973,721 x 9.2082 / 109,833,810 = $0.75
    assert _printed(summary, 'AVG SELL PRICE') == '$9.21'
    assert _in_dataframe(summary, 'Avg Sale Price') == pytest.approx(9.2082)
    # The unpriced shares were still sold.
    assert summary.net_change == -109_833_810


def test_footnote_only_price_is_left_out():
    summary = _form('<value>10</value>', NO_PRICE)
    assert _printed(summary, 'AVG SELL PRICE') == '$10.00'
    assert _in_dataframe(summary, 'Avg Sale Price') == 10
    assert summary.net_change == -200


def test_stated_price_of_zero_counts():
    summary = _form('<value>10</value>', '<value>0</value>')
    assert _printed(summary, 'AVG SELL PRICE') == '$5.00'
    assert _in_dataframe(summary, 'Avg Sale Price') == 5


def test_zero_priced_bonus_shares_of_a_real_filing():
    # StartEngine, Howard Marks, accession 0001104659-25-110552. The footnotes call the
    # two $0 sales "Bonus Shares". 57,100 x 1.60 / 65,487 = 1.3951
    summary = _summary(('sale', 52_151, 1.6), ('sale', 7_660, 0), ('sale', 4_949, 1.6), ('sale', 727, 0))
    assert _printed(summary, 'AVG SELL PRICE') == '$1.40'
    assert _in_dataframe(summary, 'Avg Sale Price') == pytest.approx(1.3951, abs=0.0001)


def test_no_price_at_all_is_not_zero():
    summary = _form(NO_PRICE, NO_PRICE)
    assert _printed(summary, 'AVG SELL PRICE') == 'N/A'
    assert _in_dataframe(summary, 'Avg Sale Price') is None


def test_only_zero_prices_is_zero():
    summary = _form('<value>0</value>')
    assert _printed(summary, 'AVG SELL PRICE') == '$0.00'
    assert _in_dataframe(summary, 'Avg Sale Price') == 0


def test_purchases_follow_the_same_rule_and_stay_apart_from_sales():
    summary = _summary(('purchase', 100, 10), ('purchase', 300, 20), ('purchase', 600, None),
                       ('sale', 50, 40), ('sale', 50, None))
    # (100 x 10 + 300 x 20) / 400 = 17.50
    assert _printed(summary, 'AVG BUY PRICE') == '$17.50'
    assert _printed(summary, 'AVG SELL PRICE') == '$40.00'
    assert _in_dataframe(summary, 'Avg Purchase Price') == 17.5
    assert _in_dataframe(summary, 'Avg Sale Price') == 40


def test_priced_trade_without_a_share_count():
    summary = _summary(('sale', 100, 10))
    summary.transactions.append(TransactionActivity('sale', 'S', shares=None, price_per_share=99, value=0))
    assert _printed(summary, 'AVG SELL PRICE') == '$10.00'
    assert _in_dataframe(summary, 'Avg Sale Price') == 10


def test_fully_priced_filing_is_unchanged():
    form = Form4.parse_xml(SNOWFLAKE.read_text())
    sales = form.common_stock_sales
    assert list(zip(sales.Shares, sales.Price, strict=True)) == SNOWFLAKE_SALES
    summary = form.get_ownership_summary()
    assert _in_dataframe(summary, 'Avg Sale Price') == pytest.approx(SNOWFLAKE_AVERAGE)
    assert _printed(summary, 'AVG SELL PRICE') == f'${SNOWFLAKE_AVERAGE:.2f}'


def test_compute_average_price():
    shares = pd.Series([100, 100])
    assert compute_average_price(shares, pd.Series([10, None])) == Decimal('10.00')
    assert compute_average_price(shares, pd.Series([10, 0])) == Decimal('5.00')
    assert compute_average_price(shares, pd.Series([10, 20])) == Decimal('15.00')
    assert compute_average_price(shares, pd.Series([None, None], dtype=float)) is None
