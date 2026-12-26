"""
Regression test: EarningsRelease.balance_sheet returned the first table typed as a balance sheet.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2216

Plexus' earnings release 0000785786-25-000006 has a working-capital "Cash Cycle Days" table
typed as a balance sheet before the statement, so balance_sheet returned 6 rows. Home Bancorp's
0001436425-25-000016 has a non-GAAP tangible-assets reconciliation before its balance sheet.
balance_sheet now ranks candidates the way income_statement does: not a reconciliation first,
then the tables with total assets and total liabilities rows; ties keep their order.
"""

import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar import find
from edgar.earnings import EarningsRelease

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"
PLXS_FIXTURE = FIXTURES / "plxs" / "8k_2025" / "plxsf25q1earningsrelease-e.htm.gz"


@pytest.fixture
def vcr_cassette_name():
    # Reuse the cassette recorded for #1780: same filing, same EX-99.1 statement.
    return "test_issue_1780_home_bancorp_year_ago_column"


@pytest.mark.regression
def test_plexus_balance_sheet_is_the_statement_not_cash_cycle_days():
    # Plexus 0000785786-25-000006, Q1 FY2025 earnings release (fixture from the filing).
    html = gzip.decompress(PLXS_FIXTURE.read_bytes()).decode("utf-8")
    release = EarningsRelease(SimpleNamespace(content=html, document=PLXS_FIXTURE.name[:-3]), None)
    bs = release.balance_sheet
    assert len(bs.dataframe) == 34
    assert bs.dataframe.loc["Total assets"].iloc[0] == 3071317.0
    assert bs.dataframe.loc["Total liabilities"].iloc[0] == 1752248.0


@pytest.mark.regression
@pytest.mark.vcr
def test_home_bancorp_balance_sheet_is_the_statement_not_tangible_assets():
    # Home Bancorp 0001436425-25-000016, condensed consolidated balance sheet (thousands).
    bs = find("0001436425-25-000016").obj().earnings.balance_sheet
    assert len(bs.dataframe) == 25
    assert list(bs.dataframe.index)[0] == "Cash and cash equivalents"
    assert bs.dataframe.loc["Total Assets"].iloc[0] == 3485453.0
    assert bs.dataframe.loc["Total Liabilities"].iloc[0] == 3082622.0


ARCC_FIXTURE = FIXTURES / "arcc" / "8k_2026" / "arccq3-2026exhibit991.htm.gz"


@pytest.mark.regression
def test_arcc_balance_sheet_is_the_statement_not_the_nav_kpi_table():
    # Ares Capital 0001628280-26-067382, Q3 2026 earnings release (fixture from the filing).
    # The release also has a KPI table typed as a balance sheet (Portfolio investments,
    # Total assets, NAV per share: 6 rows). The statement is the first table with 26 rows.
    html = gzip.decompress(ARCC_FIXTURE.read_bytes()).decode("utf-8")
    release = EarningsRelease(SimpleNamespace(content=html, document=ARCC_FIXTURE.name[:-3]), "1231")
    bs = release.balance_sheet
    assert len(bs.dataframe) == 26
    assert list(bs.dataframe.index)[0] == "Total investments at fair value (amortized cost of $29,478 and $29,250, respectively)"
    assert bs.dataframe.loc["Total assets"].iloc[0] == 30596.0
    assert bs.dataframe.loc["Total liabilities"].iloc[0] == 16650.0
