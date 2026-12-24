"""Earnings release facts had no period when a column header was written in a common style.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2076

EarningsRelease.to_facts_dataframe() takes each fact's period from its column header via
_parse_period_header(), which read only "Three Months Ended June 30, 2024", "Year Ended ..."
and a bare month-name date. These headers came back with no period:

- plurals and fiscal years: "Quarters Ended", "Years Ended", "Fiscal Year Ended" (McDonald's,
  Home Depot);
- a footnote marker: "Three Months Ended (1) - February 2, 2025" (Home Depot);
- week counts: "12 Weeks Ended - February 16, 2025" (Costco);
- numeric dates: "11/30/2024" (Nike);
- fiscal labels with no date: "Q4 - 2024", "Full Year - 2024" (Johnson & Johnson), "4Q24"
  (JPMorgan), "Fourth-Quarter - 2024" (Pfizer), "Q4 FY25" (NVIDIA).

Separately, when a table's dates sit in its first data rows, the "Three Months Ended" row above
them was dropped from the column name, so Apple's quarterly sales were reported as instants and
Nike's had no period. That row is now part of the column label.

A fiscal label carries fiscal_year and fiscal_period but no dates: turning "Q4 - 2024" into
dates needs the company's fiscal calendar (GH #2074). Calendar-month fiscal periods are #2074's
too. Starts are pinned where the header or the release gives them exactly: a week count, a
month-end period, or a 52/53-week period anchored by a balance-sheet date (GH #2166).

Ground truth: each release's EX-99.1, committed verbatim under tests/fixtures/html_gz/<ticker>/
8k_2025 (accessions and SHA-256 in that README). Across 19 releases (11,056 numeric facts), no
value changes; income and cash-flow facts with no period fall from 3,688 to 2,370 and wrong
instants from 409 to 0.
"""
import gzip
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar._html_financials import _quarter
from edgar.earnings import EarningsRelease, _extract_clean_dataframe, _parse_period_header, parse_html

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


def _facts(ticker):
    path = next((FIXTURES / ticker / "8k_2025").glob("*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    release = EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]))
    facts = release.to_facts_dataframe()
    return facts[facts["source_statement"] == "income_statement"]


@pytest.fixture(scope="module")
def facts():
    return {ticker: _facts(ticker) for ticker in ("aapl", "cost", "hd", "jnj", "mcd", "nke")}


def _fact(facts, label, value):
    rows = facts[(facts["label"] == label) & (facts["numeric_value"] == value)]
    assert len(rows) == 1, (label, value, len(rows))
    return rows.iloc[0]


# --- headers with a date, from the filings ------------------------------------

@pytest.mark.parametrize("ticker, label, value, period_start, period_end", [
    # Apple 0000320193-25-000007: a 13-week quarter, started the day after the 2024-09-28 balance sheet
    ("aapl", "Total net sales (1)", 124_300_000_000, date(2024, 9, 29), date(2024, 12, 28)),
    # Nike 0000320187-24-000069: "THREE/SIX MONTHS ENDED" above "11/30/2024"
    ("nke", "Revenues", 12_354_000_000, date(2024, 9, 1), date(2024, 11, 30)),
    ("nke", "Revenues", 23_943_000_000, date(2024, 6, 1), date(2024, 11, 30)),
    # Home Depot 0000354950-25-000030: the year started the day after the 2024-01-28 balance sheet
    ("hd", "Net sales", 159_514_000_000, date(2024, 1, 29), date(2025, 2, 2)),
    # Home Depot's 13-week quarter: no 2024-10-27 balance sheet date in the release, so no start is
    # inferred from a calendar month (the start is None, not Nov 1 or Oct 1)
    ("hd", "Net sales", 39_704_000_000, None, date(2025, 2, 2)),
    # McDonald's 0000063908-25-000006: "Quarters Ended December 31,", "Years Ended December 31,"
    ("mcd", "Revenues", 6_388_000_000, date(2024, 10, 1), date(2024, 12, 31)),
    ("mcd", "Revenues", 25_920_000_000, date(2024, 1, 1), date(2024, 12, 31)),
])
def test_dated_headers_give_the_period(facts, ticker, label, value, period_start, period_end):
    fact = _fact(facts[ticker], label, value)
    assert fact["period_type"] == "duration"
    assert fact["period_end"] == period_end
    assert fact["period_start"] == period_start


def test_apple_quarter_is_no_longer_an_instant(facts):
    assert (facts["aapl"]["period_type"] == "instant").sum() == 0
    products = _fact(facts["aapl"], "Products", 97_960_000_000)
    assert products["period_type"] == "duration"


@pytest.mark.parametrize("value, start, end", [
    # Costco 0000909832-25-000012: 12 and 24 weeks ended February 16, 2025
    (62_530_000_000, date(2024, 11, 25), date(2025, 2, 16)),
    (123_515_000_000, date(2024, 9, 2), date(2025, 2, 16)),
])
def test_week_counts_give_exact_start_dates(facts, value, start, end):
    fact = _fact(facts["cost"], "Net sales", value)
    assert (fact["period_type"], fact["period_start"], fact["period_end"]) == ("duration", start, end)


# --- fiscal labels with no date -------------------------------------------------

@pytest.mark.parametrize("value, fiscal_period", [
    # Johnson & Johnson 0000200406-25-000007: "Q4 - 2024" and "Full Year - 2024"
    (22_520_000_000, "Q4"),
    (88_821_000_000, "FY"),
])
def test_fiscal_labels_carry_fiscal_period_without_dates(facts, value, fiscal_period):
    fact = _fact(facts["jnj"], "Reported Sales", value)
    assert fact["period_type"] == "duration"
    assert (fact["fiscal_year"], fact["fiscal_period"]) == (2024, fiscal_period)
    assert fact["period_start"] is None and fact["period_end"] is None


@pytest.mark.parametrize("header, fiscal_year, fiscal_period, months", [
    ("4Q24", 2024, "Q4", 3),                     # JPMorgan
    ("Fourth-Quarter - 2024", 2024, "Q4", 3),    # Pfizer
    ("Full-Year - 2024", 2024, "FY", 12),        # Pfizer
    ("Fourth Quarter 2024", 2024, "Q4", 3),      # Caterpillar
    ("First Quarter - 2025", 2025, "Q1", 3),     # Deere
    ("Q4 FY25", 2025, "Q4", 3),                  # NVIDIA
    ("Fiscal 2025 - Q2", 2025, "Q2", 3),         # Oracle
])
def test_fiscal_label_headers(header, fiscal_year, fiscal_period, months):
    info = _parse_period_header(header)
    assert info == {"period_type": "duration", "period_start": None, "period_end": None,
                    "fiscal_year": fiscal_year, "fiscal_period": fiscal_period, "duration_months": months}


@pytest.mark.parametrize("header", [
    "4Q23 - O/(U) %",                            # JPMorgan's change columns
    "3Q24 - $ O/(U)",
    "Q4 - % Change",                             # Johnson & Johnson
    "Fiscal 2025 - TOTAL",                       # Oracle: year to date, not a year
    "Quarters Ended December 31, - Inc/ (Dec)",  # McDonald's
    "WORLDWIDE - 2023(a)",                       # Pfizer: a segment and a year, no period
    "11/31/2024",                                # no such date
])
def test_headers_that_are_not_a_period_stay_unparsed(header):
    assert _parse_period_header(header)["period_type"] is None


def test_numeric_bare_date_is_an_instant():
    info = _parse_period_header("11/30/2024")
    assert (info["period_type"], info["period_end"]) == ("instant", date(2024, 11, 30))


def test_compact_quarter_key_is_unchanged():
    # _quarter() reads "4Q24" with its own pattern; a header with no dates must not reach the
    # date arithmetic it uses for dated quarters.
    assert _quarter("4Q24", 2025) == (2024, 4)
    assert _quarter("3Q24", 2025) == (2024, 3)


# --- the row above a date row --------------------------------------------------

def _columns(html):
    return list(_extract_clean_dataframe(parse_html(html).tables[0]).columns)


def test_span_row_in_the_body_joins_the_column_label():
    """Nike's layout: the period-length row and the date row are both data rows."""
    html = """<html><body><table>
    <tr><td colspan="3">CONSOLIDATED STATEMENTS OF INCOME</td></tr>
    <tr><td></td><td colspan="2">THREE MONTHS ENDED</td><td>%</td></tr>
    <tr><td>(In millions)</td><td>11/30/2024</td><td>11/30/2023</td><td>Change</td></tr>
    <tr><td>Revenues</td><td>12,354</td><td>13,388</td><td>-8</td></tr>
    </table></body></html>"""
    assert _columns(html) == ["THREE MONTHS ENDED - 11/30/2024", "THREE MONTHS ENDED - 11/30/2023", "% - Change"]


def test_a_title_row_above_the_dates_is_not_a_span_row():
    html = """<html><body><table>
    <tr><td></td><td colspan="2">CONSOLIDATED BALANCE SHEETS</td></tr>
    <tr><td></td><td>December 31, 2024</td><td>December 31, 2023</td></tr>
    <tr><td>Cash</td><td>1,000</td><td>900</td></tr>
    </table></body></html>"""
    assert _columns(html) == ["December 31, 2024", "December 31, 2023"]
