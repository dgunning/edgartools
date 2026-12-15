"""
Regression test for Issue #2133: investment_data() dropped N-PORT's currencyConditional, so
every holding stated in another currency read currency_code None.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2133

N-PORT item C.4 states a holding's currency as a plain <curCd>, or, for a holding not in
USD, as <currencyConditional curCd="ZAR" exchangeRt="16.435"/>. FundReport parsed the
conditional form into InvestmentOrSecurity.currency_conditional_code and .exchange_rate,
but investment_data() read only the plain code and had no exchange rate column.
currency_code now falls back to the conditional code, and exchange_rate is a column.

Offline: TEI's NPORT-P for 2026-09-30 (accession 0002071691-26-028385), verbatim and
gzipped under tests/fixtures/funds/nport/tei_2026-09.

Ground truth, read from the XML: 91 of 151 holdings state currencyConditional. The largest
is a Republic of South Africa government bond, balance 312,814,700, valUSD 17,927,812.44,
<currencyConditional curCd="ZAR" exchangeRt="16.43500000"/>.
"""
import gzip
from decimal import Decimal
from pathlib import Path

import pytest

from edgar.funds.reports import FundReport

pytestmark = pytest.mark.fast

FIXTURE = Path(__file__).parents[2] / "fixtures" / "funds" / "nport" / "tei_2026-09" / "primary_doc.xml.gz"


@pytest.fixture(scope="module")
def tei():
    xml = gzip.decompress(FIXTURE.read_bytes()).decode("utf-8")
    return FundReport(**FundReport.parse_fund_xml(xml))


def test_every_holding_has_a_currency(tei):
    df = tei.investment_data()
    assert len(df) == 151
    assert df["currency_code"].notna().all()
    assert sum(1 for i in tei.investments if i.currency_conditional_code) == 91


def test_conditional_currency_and_rate_reach_the_frame(tei):
    df = tei.investment_data()
    bond = df[df["balance"] == Decimal("312814700.00000000")].iloc[0]
    assert bond["name"] == "Republic of South Africa"
    assert bond["value_usd"] == Decimal("17927812.44000000")
    assert bond["currency_code"] == "ZAR"
    assert bond["exchange_rate"] == Decimal("16.43500000")


def test_plain_codes_are_kept_without_a_rate(tei):
    """The other 60 holdings state a plain <curCd>, kept as filed with no exchange rate:
    25 "USD" and 35 "N/A"."""
    df = tei.investment_data()
    plain = df[df["exchange_rate"].isna()]
    assert len(plain) == 151 - 91
    assert plain["currency_code"].value_counts().to_dict() == {"N/A": 35, "USD": 25}
