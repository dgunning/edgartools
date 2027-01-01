"""
Regression test: Deal.net_proceeds returned the selling stockholders' proceeds as the
company's.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2298

When existing holders sell in the same offering, the cover table has two proceeds rows:
"Proceeds to us, before expenses" and "Proceeds to selling stockholders, before expenses".
The reader kept the last one, so for Airbnb's IPO it reported $88 million raised, not $3.3
billion.

Offline: Airbnb's 424B4 (0001193125-20-315318) from tests/fixtures. Its cover states
50,000,000 shares sold by the company at $66.5584 after the discount: $3,327,920,000.
"""
from types import SimpleNamespace

import pytest

from edgar.documents.config import ParserConfig
from edgar.documents.parser import HTMLParser
from edgar.documents.table_nodes import Cell, Row
from edgar.offerings.prospectus import CoverPageData, OfferingType, Prospectus424B
from edgar.offerings.prospectus._424b_tables import extract_pricing_data
from tests.paths import REPO_ROOT

pytestmark = pytest.mark.fast

AIRBNB_424B4 = REPO_ROOT / "tests" / "fixtures" / "html" / "abnb" / "424b4" / "abnb-424b4-2020-12-09.html"


def _total_proceeds(rows):
    table = SimpleNamespace(headers=[], rows=[
        Row(cells=[Cell(content=c) for c in cells]) for cells in rows
    ])
    return extract_pricing_data(table).columns[-1].proceeds


def test_airbnb_ipo_net_proceeds():
    document = HTMLParser(ParserConfig(form="424B4")).parse(AIRBNB_424B4.read_text(encoding="utf-8"))
    prospectus = Prospectus424B(
        filing=SimpleNamespace(form="424B4", company="Airbnb, Inc.", attachments=[]),
        cover_page=CoverPageData(company_name="Airbnb, Inc."),
        offering_type=OfferingType.IPO,
        confidence="high",
        document=document,
    )
    deal = prospectus.deal
    assert deal.net_proceeds == 3_327_920_000    # was 88,092,106
    assert deal.net_proceeds == pytest.approx(50_000_000 * 66.5584)
    # The other figures of the table are unchanged.
    assert deal.gross_proceeds == 3_490_000_108
    assert deal.total_fees == 73_988_002
    assert "Net Proceeds: $3,327,920,000.00" in deal.to_context()


US = ["Proceeds, before expenses, to us", "$", "9.30", "$", "93,000,000"]
TO_COMPANY = ["Proceeds, before expenses, to the company", "$", "9.30", "$", "93,000,000"]
TO_ISSUER = ["Proceeds, before expenses, to the issuer", "$", "9.30", "$", "93,000,000"]
HOLDERS = ["Proceeds, before expenses, to the selling shareholders", "$", "9.30", "$", "18,600,000"]
SELLING_HOLDERS = ["Proceeds, before expenses, to the selling holders", "$", "9.30", "$", "18,600,000"]
NAMED_HOLDER = ["Proceeds, before expenses, to Acme Holdings, L.P.", "$", "9.30", "$", "18,600,000"]
TOP = [["Public offering price", "$", "10.00", "$", "120,000,000"],
       ["Underwriting discount", "$", "0.70", "$", "8,400,000"]]


# AppLovin's 424B4 (0001193125-21-117730) has a column for each instead: 22,500,000 shares
# sold by the company and 2,500,000 by a holder, at $77.904 after the discount.
PRICE = ("Price to Public", "80.00", "2,000,000,000")
DISCOUNT = ("Underwriting Discounts and Commissions", "2.096", "52,400,000")
US_COLUMN = ("Proceeds to Company", "77.904", "1,752,840,000")
TO_US_COLUMN = ("Proceeds to Us", "77.904", "1,752,840,000")
TO_ISSUER_COLUMN = ("Proceeds to the Issuer", "77.904", "1,752,840,000")
HOLDERS_COLUMN = ("Proceeds to Selling Stockholder", "77.904", "194,760,000")
NAMED_HOLDER_COLUMN = ("Proceeds to Acme Holdings, L.P.", "77.904", "194,760,000")


@pytest.mark.parametrize("columns, expected", [
    ((PRICE, DISCOUNT, US_COLUMN, HOLDERS_COLUMN), "$1,752,840,000"),
    ((PRICE, DISCOUNT, HOLDERS_COLUMN, US_COLUMN), "$1,752,840,000"),
    ((PRICE, DISCOUNT, US_COLUMN, NAMED_HOLDER_COLUMN), "$1,752,840,000"),
    ((PRICE, DISCOUNT, NAMED_HOLDER_COLUMN, US_COLUMN), "$1,752,840,000"),
    ((PRICE, DISCOUNT, TO_US_COLUMN, NAMED_HOLDER_COLUMN), "$1,752,840,000"),
    ((PRICE, DISCOUNT, NAMED_HOLDER_COLUMN, TO_ISSUER_COLUMN), "$1,752,840,000"),
    ((PRICE, DISCOUNT, HOLDERS_COLUMN), "$194,760,000"),
    ((PRICE, DISCOUNT, NAMED_HOLDER_COLUMN), "$194,760,000"),
])
def test_the_company_column_is_kept_whatever_the_order(columns, expected):
    headers, per_share, total = zip(*columns, strict=True)
    rows = [["", *headers], ["Per Share", *per_share], ["Total", *total]]
    assert _total_proceeds(rows) == expected


@pytest.mark.parametrize("rows, expected", [
    (TOP + [US, HOLDERS], "$93,000,000"),
    (TOP + [HOLDERS, US], "$93,000,000"),
    (TOP + [US, SELLING_HOLDERS], "$93,000,000"),
    (TOP + [US, NAMED_HOLDER], "$93,000,000"),
    (TOP + [NAMED_HOLDER, US], "$93,000,000"),
    (TOP + [TO_COMPANY, NAMED_HOLDER], "$93,000,000"),
    (TOP + [TO_ISSUER, NAMED_HOLDER], "$93,000,000"),
    (TOP + [US], "$93,000,000"),
    # Only holders sell: their row is the only one there is.
    (TOP + [HOLDERS], "$18,600,000"),
    (TOP + [NAMED_HOLDER], "$18,600,000"),
])
def test_the_company_row_is_kept_whatever_the_order(rows, expected):
    assert _total_proceeds(rows) == expected
