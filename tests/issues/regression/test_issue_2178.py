"""Regression test for Issue #2178: a row whose label names a rate or margin caused amount
columns in unit-header tables to be typed as percentages (unscaled, unit "pure").

GitHub Issue: https://github.com/dgunning/edgartools/issues/2178

When a table contains at least one non-change column whose header names a unit (such as
"Effective Tax Rate", "Operating Profit Margin", or "Profit per Share"), the column headers
decide the cell type for that table and the other columns are scaled as amounts regardless
of the row label. Tables with no unit-naming column continue to use row-based typing.

Offline: Caterpillar Inc. Q4 2024 earnings 8-K (accession 0000018230-25-000004, EX-99.1,
committed under tests/fixtures/html_gz/cat/8k_2025/cat_exx991x4qx2024xearning.htm.gz) and
Microsoft FY24 Q4 earnings 8-K (0000950170-24-087835, tests/fixtures/html_gz/msft).

Ground truth verified via scripts/ground_truth.py on 0000018230-25-000004:
- Table "Profit Before Taxes | Provision (Benefit) for Income Taxes | Effective Tax Rate"
  (dollars in millions), row "Annual effective tax rate, excluding discrete items":
  $3,089M ($3,089,000,000 USD), $685M ($685,000,000 USD), and 22.2% (pure).
- Row "Decrease in annual effective tax rate": $33M ($33,000,000 USD) and -$33M (-$33,000,000 USD)
  under Provision (Benefit) for Income Taxes.
"""

import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, Scale

pytestmark = pytest.mark.fast

FIXTURES_DIR = Path(__file__).parents[2] / "fixtures" / "html_gz"
CAT_FIXTURE = FIXTURES_DIR / "cat" / "8k_2025" / "cat_exx991x4qx2024xearning.htm.gz"
MSFT_FIXTURE = FIXTURES_DIR / "msft" / "8k_2024" / "msft-ex99_1.htm.gz"


@pytest.fixture(scope="module")
def cat_release():
    html = gzip.decompress(CAT_FIXTURE.read_bytes()).decode("utf-8", errors="replace")
    return EarningsRelease(SimpleNamespace(content=html, document=CAT_FIXTURE.name), "1231")


def test_caterpillar_tax_reconciliation_amount_columns_are_scaled_usd(cat_release):
    """Caterpillar 0000018230-25-000004: $3,089M and $685M must be USD amounts, 22.2% pure."""
    tax_table = cat_release.tables[10]
    assert list(tax_table.dataframe.columns) == [
        "Profit Before Taxes",
        "Provision (Benefit) for Income Taxes",
        "Effective Tax Rate",
    ]

    facts = tax_table.to_facts_dataframe()
    rate_rows = facts[facts["label"] == "Annual effective tax rate, excluding discrete items"]
    by_col = list(zip(rate_rows["numeric_value"], rate_rows["unit"], strict=True))
    assert by_col == [
        (3_089_000_000.0, "USD"),
        (685_000_000.0, "USD"),
        (22.2, "pure"),
    ]

    # "Decrease in annual effective tax rate" under Provision is also a dollar amount (+33M / -33M)
    decrease_rows = facts[(facts["label"] == "Decrease in annual effective tax rate") & (facts["numeric_value"].isin([33_000_000.0, -33_000_000.0]))]
    assert list(zip(decrease_rows["numeric_value"], decrease_rows["unit"], strict=True)) == [
        (33_000_000.0, "USD"),
        (-33_000_000.0, "USD"),
    ]

    # GAAP row's Effective Tax Rate column (14.3%) is now unscaled pure, not $14.3M USD
    gaap_rate = facts[(facts["label"] == "Three Months Ended December 31, 2024 - U.S. GAAP") & (facts["numeric_value"] == 14.3)]
    assert len(gaap_rate) == 1
    assert gaap_rate.iloc[0]["unit"] == "pure"


def test_caterpillar_mixed_margin_and_per_share_table_uses_column_units(cat_release):
    """Caterpillar Table 9: Operating Profit Margin is pure and Profit per Share is USD/shares."""
    table = cat_release.tables[9]
    assert "Operating Profit Margin" in table.dataframe.columns
    assert "Profit per Share" in table.dataframe.columns

    facts = table.to_facts_dataframe()
    # GAAP Operating Profit Margin = 18.0% (pure, not $18M)
    margin_fact = facts[(facts["label"] == "Three Months Ended December 31, 2024 - U.S. GAAP") & (facts["numeric_value"] == 18.0)]
    assert len(margin_fact) == 1
    assert margin_fact.iloc[0]["unit"] == "pure"

    # Tax law change Profit per Share = -0.46 USD/shares (unscaled, not -$460,000 USD)
    pps_fact = facts[(facts["label"] == "Tax law change related to currency translation") & (facts["numeric_value"] == -0.46)]
    assert len(pps_fact) == 2
    assert list(pps_fact["unit"]) == ["USD/shares", "USD/shares"]


def test_microsoft_mixed_amount_and_eps_table_keeps_percent_marked_rows():
    """Microsoft FY24 Q4 (0000950170-24-087835): EPS column is USD/shares while rows whose
    every cell carries '%' (Percentage Change Y/Y) stay pure rather than becoming millions."""
    html = gzip.decompress(MSFT_FIXTURE.read_bytes()).decode("utf-8", errors="replace")
    release = EarningsRelease(SimpleNamespace(content=html, document=MSFT_FIXTURE.name), "0630")
    table = release.tables[0]

    facts = table.to_facts_dataframe()
    severance_eps = facts[
        (facts["label"] == "Severance, hardware-related impairment, and lease consolidation costs") & (facts["numeric_value"] == 0.13)
    ]
    assert len(severance_eps) == 1
    assert severance_eps.iloc[0]["unit"] == "USD/shares"

    # "Percentage Change Y/Y (GAAP)" has 16% | 24% | 22% | 22% — all cells must stay pure
    pct_rows = facts[facts["label"] == "Percentage Change Y/Y (GAAP)"]
    assert list(pct_rows["unit"]) == ["pure", "pure", "pure", "pure"]
    assert list(pct_rows["numeric_value"]) == [16.0, 24.0, 22.0, 22.0]


def test_table_without_unit_columns_keeps_row_typing():
    """A plain amount-column table keeps classifying rows by label (e.g. Effective tax rate)."""
    html = """<html><body><p>CONSOLIDATED STATEMENTS OF INCOME</p><p>(In millions)</p><table>
<tr><td></td><td>Three Months Ended December 31, 2024</td><td>Three Months Ended December 31, 2023</td></tr>
<tr><td>Revenue</td><td>100</td><td>90</td></tr>
<tr><td>Effective tax rate</td><td>21.5%</td><td>20.0%</td></tr>
</table></body></html>"""
    release = EarningsRelease(SimpleNamespace(content=html, document="ex99.htm"), "1231")
    facts = release.to_facts_dataframe()
    tax = facts[facts["label"] == "Effective tax rate"]
    assert list(tax["unit"]) == ["pure", "pure"]
    assert list(tax["numeric_value"]) == [21.5, 20.0]

    # Synthetic column-override check including Shares column and tax-rate row
    mixed_html = """<html><body><p>CONSOLIDATED STATEMENTS OF INCOME</p><p>(Dollars in millions, except per share data)</p><table>
<tr><td></td><td>Net Income</td><td>Diluted Shares</td><td>Diluted EPS</td><td>Effective Tax Rate</td></tr>
<tr><td>Annual effective tax rate, excluding discrete items</td><td>3,089</td><td>500</td><td>6.18</td><td>22.2</td></tr>
<tr><td>Prior-year effective tax rate item</td><td>2,900</td><td>495</td><td>5.86</td><td>21.0</td></tr>
<tr><td>Three-year effective tax rate item</td><td>2,750</td><td>490</td><td>5.61</td><td>20.5</td></tr>
</table></body></html>"""
    mixed = EarningsRelease(SimpleNamespace(content=mixed_html, document="ex99.htm"), "1231")
    assert mixed.tables[0].scale == Scale.MILLIONS
    mfacts = mixed.tables[0].to_facts_dataframe()
    first_row = mfacts[mfacts["label"] == "Annual effective tax rate, excluding discrete items"]
    assert list(zip(first_row["numeric_value"], first_row["unit"], strict=True)) == [
        (3_089_000_000.0, "USD"),
        (500.0, "shares"),
        (6.18, "USD/shares"),
        (22.2, "pure"),
    ]


def test_caterpillar_scaled_dataframe_uses_column_units(cat_release):
    """Caterpillar scaled_dataframe scales $3,089M/$685M and leaves 22.2% and 14.3% unscaled."""
    tax_table = cat_release.tables[10]
    scaled = tax_table.scaled_dataframe

    discrete = scaled.loc["Annual effective tax rate, excluding discrete items"]
    assert list(discrete.values) == [3_089_000_000.0, 685_000_000.0, 22.2]

    # GAAP Effective Tax Rate 14.3% stays 14.3 (not 14,300,000)
    gaap_row = scaled.loc["Three Months Ended December 31, 2024 - U.S. GAAP"]
    assert gaap_row["Effective Tax Rate"] == 14.3

    # Table 9: GAAP Operating Profit Margin 18.0% stays 18.0 (not 18,000,000)
    margin_table = cat_release.tables[9]
    margin_scaled = margin_table.scaled_dataframe
    assert margin_scaled.loc["Three Months Ended December 31, 2024 - U.S. GAAP", "Operating Profit Margin"] == 18.0


def test_shares_column_with_amount_or_currency_header_is_amount():
    """A header like 'Common Shares - Amount' or 'Common Shares (USD)' holds dollars, not share counts."""
    html = """<html><body><p>CONSOLIDATED STATEMENTS OF INCOME</p><p>(Dollars in millions, except per share data)</p><table>
<tr><td></td><td>Common Shares - Amount</td><td>Common Shares (USD)</td><td>Diluted Shares</td><td>Effective Tax Rate</td></tr>
<tr><td>Annual effective tax rate, excluding discrete items</td><td>3,089</td><td>685</td><td>500</td><td>22.2</td></tr>
<tr><td>Prior-year effective tax rate item</td><td>2,900</td><td>620</td><td>495</td><td>21.0</td></tr>
<tr><td>Three-year effective tax rate item</td><td>2,750</td><td>580</td><td>490</td><td>20.5</td></tr>
</table></body></html>"""
    release = EarningsRelease(SimpleNamespace(content=html, document="ex99.htm"), "1231")
    table = release.tables[0]
    assert table.scale == Scale.MILLIONS

    facts = table.to_facts_dataframe()
    first = facts[facts["label"] == "Annual effective tax rate, excluding discrete items"]
    assert list(zip(first["numeric_value"], first["unit"], strict=True)) == [
        (3_089_000_000.0, "USD"),
        (685_000_000.0, "USD"),
        (500.0, "shares"),
        (22.2, "pure"),
    ]

    scaled = table.scaled_dataframe
    row = scaled.loc["Annual effective tax rate, excluding discrete items"]
    assert row["Common Shares - Amount"] == 3_089_000_000.0
    assert row["Common Shares (USD)"] == 685_000_000.0
    assert row["Diluted Shares"] == 500.0
    assert row["Effective Tax Rate"] == 22.2


def test_except_eps_and_except_per_share_headers_are_not_per_share_columns():
    """Headers like 'First Quarter ($ billions, except EPS) - 2027' (P&G 0000080424-26-000250)
    or '(in millions, except per share data)' must not be typed as PER_SHARE columns."""
    html = """<html><body><p>CONSOLIDATED STATEMENTS OF EARNINGS</p><p>($ billions, except EPS)</p><table>
<tr><td></td><td>First Quarter ($ billions, except EPS) - 2027</td><td>First Quarter ($ billions, except EPS) - 2026</td><td>First Quarter ($ billions, except EPS) - % Change</td></tr>
<tr><td>Net Sales</td><td>23.3</td><td>22.4</td><td>4%</td></tr>
<tr><td>Net Earnings</td><td>5.2</td><td>4.9</td><td>6%</td></tr>
<tr><td>Diluted EPS</td><td>2.18</td><td>2.03</td><td>7%</td></tr>
</table></body></html>"""
    release = EarningsRelease(SimpleNamespace(content=html, document="ex99.htm"), "0930")
    table = release.tables[0]
    assert table.scale == Scale.BILLIONS
    assert table._column_unit_types() == {}

    facts = table.to_facts_dataframe()
    net_sales = facts[facts["label"] == "Net Sales"]
    assert list(zip(net_sales["numeric_value"], net_sales["unit"], strict=True)) == [
        (23_300_000_000.0, "USD"),
        (22_400_000_000.0, "USD"),
    ]

    scaled = table.scaled_dataframe
    assert scaled.loc["Net Sales", "First Quarter ($ billions, except EPS) - 2027"] == 23_300_000_000.0
    assert scaled.loc["Diluted EPS", "First Quarter ($ billions, except EPS) - 2027"] == 2.18


def test_percent_row_with_blank_cells_stays_percentage_in_unit_header_table():
    """Baxter (0000010456-26-000004) Table 1: blank cells in a '%'-marked row must not reach
    _row_marks as 'nan' and turn 24.5% into $24.5M in a unit-header table."""
    html = """<html><body><p>CONSOLIDATED STATEMENTS OF INCOME</p><p>(in millions, except per share data)</p><table>
<tr><td></td><th>Three Months Ended September 30, 2026 - Gross Margin</th><th>Three Months Ended September 30, 2026 - SG&amp;A</th><th>Three Months Ended September 30, 2026 - Net Income</th><th>Three Months Ended September 30, 2026 - Diluted Earnings Per Share</th></tr>
<tr><td>GAAP Operating Results</td><td>995</td><td>729</td><td>295</td><td>0.58</td></tr>
<tr><td>Reported percent of net sales</td><td>33.4%</td><td>24.5%</td><td>9.9%</td><td></td></tr>
<tr><td>Adjusted percent of net sales</td><td>38.3%</td><td>21.4%</td><td>11.2%</td><td></td></tr>
</table></body></html>"""
    release = EarningsRelease(SimpleNamespace(content=html, document="ex99.htm"), "0930")
    table = release.tables[0]
    assert table.scale == Scale.MILLIONS
    assert table.dataframe.attrs["_row_marks"][1] == "percent"
    assert table.dataframe.attrs["_row_marks"][2] == "percent"

    facts = table.to_facts_dataframe()
    reported = facts[facts["label"] == "Reported percent of net sales"]
    assert (reported["unit"] == "pure").all()
    reported_num = reported[reported["numeric_value"].notna()]
    assert list(zip(reported_num["numeric_value"], reported_num["unit"], strict=True)) == [
        (33.4, "pure"),
        (24.5, "pure"),
        (9.9, "pure"),
    ]

    scaled = table.scaled_dataframe
    assert scaled.loc["Reported percent of net sales", "Three Months Ended September 30, 2026 - SG&A"] == 24.5
    assert scaled.loc["GAAP Operating Results", "Three Months Ended September 30, 2026 - SG&A"] == 729_000_000.0
    assert scaled.loc["GAAP Operating Results", "Three Months Ended September 30, 2026 - Gross Margin"] == 995.0
    assert scaled.loc["GAAP Operating Results", "Three Months Ended September 30, 2026 - Diluted Earnings Per Share"] == 0.58


def test_share_count_rows_stay_shares_in_non_unit_columns():
    """Baxter (0000010456-26-000004) Table 2: share-count rows stay SHARES in columns that
    do not name a unit (514 shares, not $514M), while dollar rows still scale as amounts."""
    html = """<html><body><p>CONSOLIDATED STATEMENTS OF INCOME</p><p>(in millions, except per share data)</p><table>
<tr><td></td><th>Three Months Ended September 30, 2026 - Gross Margin</th><th>Three Months Ended September 30, 2026 - Income From Continuing Operations</th><th>Three Months Ended September 30, 2026 - Diluted Earnings Per Share</th></tr>
<tr><td>GAAP Operating Results</td><td>1,000</td><td>295</td><td>0.58</td></tr>
<tr><td>Weighted-average diluted shares as reported</td><td></td><td>514</td><td></td></tr>
<tr><td>Weighted-average diluted shares as adjusted</td><td></td><td>515</td><td></td></tr>
</table></body></html>"""
    release = EarningsRelease(SimpleNamespace(content=html, document="ex99.htm"), "0930")
    table = release.tables[0]
    assert table.scale == Scale.MILLIONS

    facts = table.to_facts_dataframe()
    shares_reported = facts[facts["label"] == "Weighted-average diluted shares as reported"]
    shares_num = shares_reported[shares_reported["numeric_value"].notna()]
    assert list(zip(shares_num["numeric_value"], shares_num["unit"], strict=True)) == [
        (514.0, "shares"),
    ]
    dollar_row = facts[facts["label"] == "GAAP Operating Results"]
    assert list(zip(dollar_row["numeric_value"], dollar_row["unit"], strict=True)) == [
        (1000.0, "pure"),
        (295_000_000.0, "USD"),
        (0.58, "USD/shares"),
    ]

    scaled = table.scaled_dataframe
    assert scaled.loc["Weighted-average diluted shares as reported", "Three Months Ended September 30, 2026 - Income From Continuing Operations"] == 514.0
    assert scaled.loc["Weighted-average diluted shares as adjusted", "Three Months Ended September 30, 2026 - Income From Continuing Operations"] == 515.0
    assert scaled.loc["GAAP Operating Results", "Three Months Ended September 30, 2026 - Income From Continuing Operations"] == 295_000_000.0
    assert scaled.loc["GAAP Operating Results", "Three Months Ended September 30, 2026 - Diluted Earnings Per Share"] == 0.58

