"""Earnings release facts had no period when the period sat beside the year columns or in a row of fiscal labels.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2082

EarningsRelease.to_facts_dataframe() takes each fact's period from its column header only.

Shape 3 of the issue: McDonald's writes its period phrase in the header row, left of the year
columns: "Quarters Ended December 31, | 2024 | 2023 | Inc/ (Dec)" over the income statement,
"In millions | Years ended December 31, | 2024 | 2023" over the cash flow statement and
"In millions | December 31, | 2024 | 2023" over the balance sheet. The phrase never joined the
years, and "2024" alone is not a period, so 132 of 148 income-statement and cash-flow facts had
no period_type. A dated phrase now labels the bare years that directly follow it in its row
("Quarters Ended December 31, - 2024"). The "Inc/ (Dec)" change columns of the summary table
and its non-GAAP reconciliation give no facts (as "% Change" columns do; GH #2182), so no fact is
left without a period: the 16 undated facts this PR found on the summary table are gone.

Shape 1: a row of fiscal labels ("1Q24 | 2Q24 | 3Q24 | 4Q24 | FY24", "Q4 FY25 | Q3 FY25 |
Q4 FY24 | Q/Q | Y/Y") under a row the HTML parser does not take as a header was read as data,
so the columns were Col_0, Col_1, ... and the first label became a row. Such a row is now a
header row, like a row of dates. "FY24" and "FY25" parse as fiscal years (fiscal_period FY, no
dates, as for the other fiscal labels in GH #2076). The shape-1 tests are synthetic: the
Coca-Cola and NVIDIA exhibits named in the issue are not committed fixtures.

Ground truth: McDonald's earnings 8-K 0000063908-25-000006 (quarter ended December 31, 2024),
EX-99.1 committed verbatim under tests/fixtures/html_gz/mcd/8k_2025 (SHA-256 in that README).
Across the committed earnings fixtures no fact that already had a period gets a different one,
and the only facts removed are those from "Inc/ (Dec)" change columns (GH #2182).
"""
import gzip
import math
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import (
    EarningsRelease,
    _dated_phrase,
    _extract_clean_dataframe,
    _parse_period_header,
    _value_columns,
    parse_html,
)

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


@pytest.fixture(scope="module")
def mcd():
    path = next((FIXTURES / "mcd" / "8k_2025").glob("*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    return EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]), "1231")


@pytest.fixture(scope="module")
def mcd_facts(mcd):
    return mcd.to_facts_dataframe()


@pytest.mark.parametrize("statement, label, value, period_start, period_end, fiscal_year, fiscal_period", [
    # "Quarters Ended December 31," over the label column of the quarterly income statement
    ("income_statement", "Revenues from franchised restaurants", 3_958_000_000,
     date(2024, 10, 1), date(2024, 12, 31), 2024, "Q4"),
    ("income_statement", "Revenues from franchised restaurants", 3_869_000_000,
     date(2023, 10, 1), date(2023, 12, 31), 2023, "Q4"),
    # "Years Ended December 31," over the annual one
    ("income_statement", "Revenues from franchised restaurants", 15_715_000_000,
     date(2024, 1, 1), date(2024, 12, 31), 2024, "FY"),
    ("income_statement", "Revenues from franchised restaurants", 15_437_000_000,
     date(2023, 1, 1), date(2023, 12, 31), 2023, "FY"),
    # "Years ended December 31," in a spacer column of the cash flow statement
    ("cash_flow", "Net income", 8_223_000_000, date(2024, 1, 1), date(2024, 12, 31), 2024, "FY"),
    ("cash_flow", "Net income", 8_469_000_000, date(2023, 1, 1), date(2023, 12, 31), 2023, "FY"),
])
def test_mcd_duration_facts_take_the_phrase_beside_their_year(mcd_facts, statement, label, value,
                                                              period_start, period_end, fiscal_year, fiscal_period):
    rows = mcd_facts[(mcd_facts["source_statement"] == statement) & (mcd_facts["label"] == label)
                     & (mcd_facts["numeric_value"] == value)]
    assert len(rows) == 1
    row = rows.iloc[0]
    assert row["period_type"] == "duration"  # was None
    assert (row["period_start"], row["period_end"]) == (period_start, period_end)
    assert (row["fiscal_year"], row["fiscal_period"]) == (fiscal_year, fiscal_period)


@pytest.mark.parametrize("value, period_end", [
    (1_085_000_000, date(2024, 12, 31)),
    (4_579_000_000, date(2023, 12, 31)),
])
def test_mcd_balance_sheet_takes_the_date_beside_its_year(mcd_facts, value, period_end):
    """"December 31," beside the years, and a row of dashes under them that labels nothing."""
    rows = mcd_facts[(mcd_facts["source_statement"] == "balance_sheet")
                     & (mcd_facts["label"] == "Cash and equivalents") & (mcd_facts["numeric_value"] == value)]
    assert len(rows) == 1
    assert (rows.iloc[0]["period_type"], rows.iloc[0]["period_end"]) == ("instant", period_end)


def test_mcd_change_columns_give_no_facts(mcd, mcd_facts):
    # GH #2182: "Inc/ (Dec)" columns give no facts, as "% Change" columns do. Before this change
    # the 16 facts of the summary table's four change columns were the only undated ones
    # (and the 32 of the reconciliation table's two Inc/ (Dec) columns were undated "unknown"
    # facts). Now 16 + 32 = 48 facts fewer; the rest is unchanged.
    assert mcd_facts["source_statement"].value_counts().to_dict() == {
        "income_statement": 92, "unknown": 38, "cash_flow": 40, "balance_sheet": 30}
    core = mcd_facts[mcd_facts["source_statement"].isin(["income_statement", "cash_flow"])]
    assert len(core[core["period_type"].isna()]) == 0  # was 16, and 132 before GH #2082

    # The change percentages stay in the table's DataFrame, under their "Inc/ (Dec)" headers
    summary = next(t for t in mcd.financial_tables if "Quarters Ended December 31, - Inc/ (Dec)" in t.dataframe.columns)
    change_columns = [c for c in summary.dataframe.columns if "Inc/ (Dec)" in c]
    assert len(change_columns) == 4
    assert not any(_parse_period_header(str(c))["period_type"] is None for c in summary.dataframe.columns
                   if c not in change_columns)

    # EPS is an amount in USD/shares, unscaled (GH #2182)
    eps = core[core["label"].str.lower() == "earnings per share-diluted"]
    assert set(eps["unit"]) == {"USD/shares"}
    by_period = {(r.fiscal_period, int(r.fiscal_year)): round(r.numeric_value, 2) for r in eps.itertuples()}
    assert by_period == {("Q4", 2024): 2.8, ("Q4", 2023): 2.8,
                         ("FY", 2024): 11.39, ("FY", 2023): 11.56}


# --- shape 3: the phrase beside the years -----------------------------------------------

def _table(html):
    df = _extract_clean_dataframe(parse_html(f"<html><body>{html}</body></html>").tables[0])
    return list(df.columns), [list(row) for row in df.itertuples(index=False)]


def test_phrase_over_the_label_column_labels_the_years_beside_it():
    columns, rows = _table("""<table>
    <thead><tr><td>Quarters Ended December 31,</td><td>2024</td><td>2023</td><td>Inc/ (Dec)</td></tr></thead>
    <tr><td>Revenues</td><td>6,388</td><td>6,406</td><td>(1)</td></tr>
    <tr><td>Operating income</td><td>2,868</td><td>2,802</td><td>2</td></tr></table>""")
    assert columns == ["Quarters Ended December 31, - 2024", "Quarters Ended December 31, - 2023", "Inc/ (Dec)"]
    assert rows[0] == [6388.0, 6406.0, -1.0]
    period = _parse_period_header(columns[0])
    assert (period["period_end"], period["duration_months"]) == (date(2024, 12, 31), 3)


def test_a_cell_between_the_phrase_and_the_years_ends_the_run():
    """Only the bare years directly after the phrase take it: here they may be another period."""
    columns, rows = _table("""<table>
    <thead><tr><td>Quarters Ended December 31,</td><td>Segment</td><td>2024</td><td>2023</td></tr></thead>
    <tr><td>Revenues</td><td>US</td><td>6,388</td><td>6,406</td></tr>
    <tr><td>Operating income</td><td>US</td><td>2,868</td><td>2,802</td></tr></table>""")
    assert columns == ["Segment", "2024", "2023"]
    assert rows[0] == ["US", 6388.0, 6406.0]


def test_a_phrase_above_the_years_still_heads_them():
    """Stacked headers (McDonald's summary table) keep working: the phrase is in the row above."""
    columns, rows = _table("""<table><thead>
    <tr><td></td><td colspan="2">Quarters Ended December 31,</td><td colspan="2">Years Ended December 31,</td></tr>
    <tr><td></td><td>2024</td><td>2023</td><td>2024</td><td>2023</td></tr></thead>
    <tr><td>Revenues</td><td>6,388</td><td>6,406</td><td>25,920</td><td>25,494</td></tr>
    <tr><td>Operating income</td><td>2,868</td><td>2,802</td><td>11,712</td><td>11,647</td></tr></table>""")
    assert columns == ["Quarters Ended December 31, - 2024", "Quarters Ended December 31, - 2023",
                       "Years Ended December 31, - 2024", "Years Ended December 31, - 2023"]
    assert rows[0] == [6388.0, 6406.0, 25920.0, 25494.0]


@pytest.mark.parametrize("phrase_cell, value_cell, value", [
    ('<td>December 31,</td>', '<td>11</td>', 11.0),
    ('<td>December 31,</td>', '<td>-</td>', None),  # a placeholder still occupies the column
    ('<td colspan="2">December 31,</td>', '<td colspan="2">N/A</td>', "N/A"),
])
def test_a_phrase_with_a_value_under_it_is_a_column_of_its_own(phrase_cell, value_cell, value):
    columns, rows = _table(f"""<table>
    <thead><tr><td>Header</td>{phrase_cell}<td>2024</td><td>2023</td></tr></thead>
    <tr><td>Sales</td>{value_cell}<td>22</td><td>33</td></tr>
    <tr><td>Cost</td>{value_cell}<td>2</td><td>3</td></tr></table>""")
    assert columns == ["December 31,", "2024", "2023"]
    assert rows[0] == [value, 22.0, 33.0]


@pytest.mark.parametrize("second_header_row, columns", [
    ("<td>-</td><td>Adjusted</td><td>-</td><td>Adjusted</td>",
     ["2024 - -", "2024 - Adjusted", "2023 - -", "2023 - Adjusted"]),
    ("<td>-</td><td>-</td><td>-</td><td>-</td>",
     ["2024 - -", "2024 - -", "2023 - -", "2023 - -"]),
])
def test_a_dash_that_is_not_alone_under_its_year_stays_a_column(second_header_row, columns):
    found, rows = _table(f"""<table><thead>
    <tr><td></td><td colspan="2">2024</td><td colspan="2">2023</td></tr>
    <tr><td></td>{second_header_row}</tr></thead>
    <tr><td>Sales</td><td>11</td><td></td><td>33</td><td>44</td></tr>
    <tr><td>Income</td><td>10</td><td>20</td><td>30</td><td>40</td></tr></table>""")
    assert found == columns
    assert rows[0][0] == 11.0 and math.isnan(rows[0][1]) and rows[0][2:] == [33.0, 44.0]


def test_a_dated_stub_does_not_override_the_phrase_above_the_years():
    """Stacked headers name each year's period already; the stub's own "December 31," stays out."""
    columns, _ = _table("""<table><thead>
    <tr><td></td><td colspan="2">Three Months Ended June 30,</td><td colspan="2">Year Ended December 31,</td></tr>
    <tr><td>December 31,</td><td>2024</td><td>2023</td><td>2024</td><td>2023</td></tr></thead>
    <tr><td>Revenue</td><td>10</td><td>20</td><td>30</td><td>40</td></tr>
    <tr><td>Cost</td><td>1</td><td>2</td><td>3</td><td>4</td></tr></table>""")
    assert columns == ["Three Months Ended June 30, - 2024", "Three Months Ended June 30, - 2023",
                       "Year Ended December 31, - 2024", "Year Ended December 31, - 2023"]
    assert _parse_period_header(columns[0])["period_end"] == date(2024, 6, 30)


def test_a_dated_phrase_above_full_dates_leaves_them_alone():
    columns, _ = _table("""<table>
    <tr><td>Sales and costs</td><td></td><td></td></tr>
    <tr><td></td><td colspan="2">December 31,</td></tr>
    <tr><td></td><td>June 30, 2024</td><td>June 30, 2023</td></tr>
    <tr><td>Sales</td><td>22</td><td>33</td></tr>
    <tr><td>Cost</td><td>2</td><td>3</td></tr></table>""")
    assert columns == ["June 30, 2024", "June 30, 2023"]
    assert _parse_period_header(columns[0])["period_end"] == date(2024, 6, 30)


def test_a_phrase_with_no_valid_period_is_ignored_without_raising():
    columns, _ = _table("""<table>
    <thead><tr><td>0 Months Ended December 31,</td><td>2024</td><td>2023</td></tr></thead>
    <tr><td>Sales</td><td>22</td><td>33</td></tr>
    <tr><td>Cost</td><td>2</td><td>3</td></tr></table>""")
    assert columns == ["2024", "2023"]


# --- shape 1: a row of fiscal labels --------------------------------------------------------

def test_a_row_of_fiscal_labels_under_a_name_row_is_the_header():
    columns, rows = _table("""<table>
    <tr><td>The Coca-Cola Company</td><td></td><td></td><td></td><td></td><td></td></tr>
    <tr><td></td><td>1Q24</td><td>2Q24</td><td>3Q24</td><td>4Q24</td><td>FY24</td></tr>
    <tr><td>Net revenues</td><td>11,300</td><td>12,363</td><td>11,854</td><td>11,544</td><td>47,061</td></tr>
    <tr><td>Operating income</td><td>2,141</td><td>2,515</td><td>2,529</td><td>2,035</td><td>9,992</td></tr>
    </table>""")
    assert columns == ["1Q24", "2Q24", "3Q24", "4Q24", "FY24"]  # was Col_0 .. Col_4
    assert rows[0] == [11300.0, 12363.0, 11854.0, 11544.0, 47061.0]  # was the labels "2Q24" .. "FY24"
    assert [_parse_period_header(c)["fiscal_period"] for c in columns] == ["Q1", "Q2", "Q3", "Q4", "FY"]


def test_comparison_columns_beside_fiscal_labels_keep_their_place():
    columns, rows = _table("""<table>
    <tr><td>NVIDIA Corporation</td><td></td><td></td><td></td><td></td><td></td></tr>
    <tr><td></td><td>Q4 FY25</td><td>Q3 FY25</td><td>Q4 FY24</td><td>Q/Q</td><td>Y/Y</td></tr>
    <tr><td>Revenue</td><td>$39,331</td><td>$35,082</td><td>$22,103</td><td>12%</td><td>78%</td></tr>
    <tr><td>Operating income</td><td>$24,034</td><td>$21,869</td><td>$13,615</td><td>10%</td><td>77%</td></tr>
    </table>""")
    assert columns == ["Q4 FY25", "Q3 FY25", "Q4 FY24", "Q/Q", "Y/Y"]
    assert rows[0] == [39331.0, 35082.0, 22103.0, 12.0, 78.0]
    assert _parse_period_header("Q/Q")["period_type"] is None


@pytest.mark.parametrize("second_row, label, values", [
    ("<tr><td></td><td>Q1</td><td>Q2</td><td>Q3</td></tr>", "Q1", ["Q2", "Q3"]),  # no year
    ("<tr><td>Units</td><td>FY24</td><td>FY23</td><td>1,234</td></tr>", "Units", ["FY24", "FY23", 1234.0]),  # a figure
    ("<tr><td>North America</td><td>1Q24</td><td>2Q24</td><td>3Q24</td></tr>", "North America",
     ["1Q24", "2Q24", "3Q24"]),  # a label of its own
    ("<tr><td>Next rate change</td><td>1Q25</td><td>2Q25</td><td>3Q25</td></tr>", "Next rate change",
     ["1Q25", "2Q25", "3Q25"]),  # a label that only sounds like a change column
])
def test_rows_that_are_not_fiscal_headers_stay_data(second_row, label, values):
    table = parse_html(f"""<html><body><table>
    <tr><td>Acme Corp</td><td></td><td></td><td></td></tr>
    {second_row}
    <tr><td>Revenue</td><td>1,100</td><td>1,200</td><td>1,300</td></tr>
    <tr><td>Cost</td><td>500</td><td>600</td><td>700</td></tr></table></body></html>""").tables[0]
    df = _extract_clean_dataframe(table)
    assert list(df.columns) == ["Col_0", "Col_1", "Col_2"]
    assert list(df.index) == [label, "Revenue", "Cost"]
    assert list(df.loc[label])[:len(values)] == values


def test_fiscal_labels_after_the_figures_are_data():
    """A header comes before the data: "Maturity | FY27 | FY29" under the principal is a row."""
    table = parse_html("""<html><body><table>
    <tr><td>Debt outstanding</td><td></td><td></td></tr>
    <tr><td>Instrument</td><td>Term loan</td><td>Notes</td></tr>
    <tr><td>Principal</td><td>100</td><td>200</td></tr>
    <tr><td>Maturity</td><td>FY27</td><td>FY29</td></tr>
    <tr><td>Interest expense</td><td>5</td><td>12</td></tr></table></body></html>""").tables[0]
    df = _extract_clean_dataframe(table)
    assert list(df.columns) == ["Col_0", "Col_1"]
    assert list(df.index) == ["Instrument", "Principal", "Maturity", "Interest expense"]
    assert list(df.loc["Maturity"]) == ["FY27", "FY29"]


def test_fiscal_labels_that_do_not_line_up_with_the_values_are_not_a_header():
    """ "FY24" spanning "Low | High" cannot be zipped onto the values left to right: FY24 High
    would land under FY25. The table reads as it did before, with no fiscal-label header."""
    columns, rows = _table("""<table>
    <tr><td>Guidance</td><td></td><td></td><td></td><td></td></tr>
    <tr><td></td><td colspan="2">FY24</td><td colspan="2">FY25</td></tr>
    <tr><td></td><td>Low</td><td>High</td><td>Low</td><td>High</td></tr>
    <tr><td>Revenue</td><td>100</td><td>110</td><td>120</td><td>130</td></tr>
    <tr><td>EPS</td><td>1.00</td><td>1.10</td><td>1.20</td><td>1.30</td></tr></table>""")
    assert columns == ["Col_0", "Col_1", "Col_2", "Col_3"]
    assert [100.0, 110.0, 120.0, 130.0] in rows


def test_a_row_of_dates_below_fiscal_labels_still_wins():
    """The fiscal-label row is only a fallback: a row of dates says more."""
    quarters = "".join(f"<td>Three Months Ended {end}, 2024</td>"
                       for end in ("March 31", "June 30", "September 30", "December 31"))
    columns, _ = _table(f"""<table>
    <tr><td>Acme Corp</td><td></td><td></td><td></td><td></td></tr>
    <tr><td></td><td>1Q24</td><td>2Q24</td><td>3Q24</td><td>4Q24</td></tr>
    <tr><td></td>{quarters}</tr>
    <tr><td>Sales</td><td>22</td><td>33</td><td>44</td><td>55</td></tr>
    <tr><td>Cost</td><td>2</td><td>3</td><td>4</td><td>5</td></tr></table>""")
    assert columns == ["Three Months Ended March 31, 2024", "Three Months Ended June 30, 2024",
                       "Three Months Ended September 30, 2024", "Three Months Ended December 31, 2024"]

    columns, _ = _table("""<table>
    <tr><td>Acme Corp</td><td></td><td></td></tr>
    <tr><td></td><td>FY24</td><td>FY23</td></tr>
    <tr><td></td><td>December 31, 2024</td><td>December 31, 2023</td></tr>
    <tr><td>Revenue</td><td>100</td><td>90</td></tr>
    <tr><td>Cost</td><td>10</td><td>9</td></tr></table>""")
    assert columns == ["December 31, 2024", "December 31, 2023"]


@pytest.mark.parametrize("header, fiscal_year", [("FY24", 2024), ("FY2025", 2025), ("FY 25", 2025), ("FY-24", 2024)])
def test_fy_labels_parse_as_fiscal_years(header, fiscal_year):
    period = _parse_period_header(header)
    assert (period["period_type"], period["fiscal_year"], period["fiscal_period"]) == ("duration", fiscal_year, "FY")
    assert period["duration_months"] == 12
    assert period["period_end"] is None  # no fiscal calendar, no dates (GH #2074)


@pytest.mark.parametrize("header", [
    "FYI",
    "FY245",
    # Oracle's "TOTAL" under "Fiscal 2025" is two quarters so far (0000950170-24-134537), not a year
    "Fiscal 2025 - TOTAL",
])
def test_other_fy_like_headers_stay_unparsed(header):
    assert _parse_period_header(header)["period_type"] is None


# --- from review ----------------------------------------------------------------------------

def test_a_data_row_of_years_under_fiscal_labels_stays():
    """The date-only-row filter is for a header read from a row of dates. Under fiscal labels
    (no date or year) a row whose cells all hold years is data and must not be dropped."""
    figures = "".join(f"<tr><td>Line {i}</td><td>1,{i}00</td><td>1,{i}10</td><td>1,{i}20</td></tr>"
                      for i in range(1, 9))
    columns, rows = _table(f"""<table>
    <tr><td>Acme Corp</td><td></td><td></td><td></td></tr>
    <tr><td></td><td>FY24</td><td>FY25</td><td>FY26</td></tr>
    {figures}
    <tr><td>Notes due 2030</td><td>2030</td><td>2030</td><td>2030</td></tr>
    </table>""")
    assert columns == ["FY24", "FY25", "FY26"]
    assert len(rows) == 9  # was 8: the last row was dropped
    assert rows[-1] == [2030.0, 2030.0, 2030.0]


def test_a_banner_over_the_table_does_not_stop_the_phrase_labelling_the_years():
    columns, rows = _table("""<table><thead>
    <tr><td colspan="4">(Unaudited)</td></tr>
    <tr><td>Quarters Ended December 31,</td><td>2024</td><td>2023</td><td>Inc/ (Dec)</td></tr></thead>
    <tr><td>Revenues</td><td>6,388</td><td>6,406</td><td>(1)</td></tr>
    <tr><td>Operating income</td><td>2,868</td><td>2,802</td><td>2</td></tr></table>""")
    assert rows[0] == [6388.0, 6406.0, -1.0]
    period = _parse_period_header(columns[0])
    assert (period["period_end"], period["duration_months"]) == (date(2024, 12, 31), 3)
    assert _parse_period_header(columns[1])["period_end"] == date(2023, 12, 31)


@pytest.mark.parametrize("banner", ["Three and Twelve Months Ended December 31,",
                                    "Quarter and Year Ended December 31,"])
def test_a_banner_naming_two_periods_leaves_the_years_to_the_phrase(banner):
    """A Q4 release's banner names both of its periods. It cannot say which one a column is, so
    the phrase beside the years does; read from the banner the quarter parsed as a full year."""
    columns, rows = _table(f"""<table><thead>
    <tr><td colspan="4">{banner}</td></tr>
    <tr><td>Quarters Ended December 31,</td><td>2024</td><td>2023</td><td>Inc/ (Dec)</td></tr></thead>
    <tr><td>Revenues</td><td>6,388</td><td>6,406</td><td>(1)</td></tr>
    <tr><td>Operating income</td><td>2,868</td><td>2,802</td><td>2</td></tr></table>""")
    assert rows[0] == [6388.0, 6406.0, -1.0]
    period = _parse_period_header(columns[0])
    assert (period["period_end"], period["duration_months"]) == (date(2024, 12, 31), 3)
    assert period["fiscal_period"] != "FY"
    assert _parse_period_header(columns[1])["period_end"] == date(2023, 12, 31)


@pytest.mark.parametrize("phrase", ["200000 Weeks Ended December 31,", "99999999 Months Ended December 31,"])
def test_an_absurd_span_is_ignored_without_raising(phrase):
    assert _dated_phrase(phrase) is None
    columns, _ = _table(f"""<table>
    <thead><tr><td>{phrase}</td><td>2024</td><td>2023</td></tr></thead>
    <tr><td>Sales</td><td>22</td><td>33</td></tr>
    <tr><td>Cost</td><td>2</td><td>3</td></tr></table>""")
    assert columns == ["2024", "2023"]


@pytest.mark.parametrize("upper, lower, fiscal_period, period_end", [
    # A heading the parser reads once a year follows it keeps the years below it
    ("Q4", "December 31,", "Q4", None),
    ("Full Year", "Quarters Ended December 31,", "FY", None),  # not the quarter beside the years
    ("Three Months Ended Jun. 30,", "Quarters Ended December 31,", "Q2", date(2024, 6, 30)),
    # A period split over two rows above: "For the Six Months Ended" over "Jun. 30,"
    ("For the Six Months Ended</td></tr><tr><td></td><td colspan=\"2\">Jun. 30,",
     "Quarters Ended December 31,", "H1", date(2024, 6, 30)),
])
def test_a_period_heading_above_keeps_its_years(upper, lower, fiscal_period, period_end):
    columns, _ = _table(f"""<table><thead>
    <tr><td></td><td colspan="2">{upper}</td></tr>
    <tr><td>{lower}</td><td>2024</td><td>2023</td></tr></thead>
    <tr><td>Sales</td><td>22</td><td>33</td></tr>
    <tr><td>Cost</td><td>2</td><td>3</td></tr></table>""")
    period = _parse_period_header(columns[0])
    assert (period["fiscal_period"], period["period_end"]) == (fiscal_period, period_end)


@pytest.mark.parametrize("header", [
    "200000 Weeks Ended December 31, 2024", "999999999999 Months Ended December 31, 2024",
    "0 Months Ended December 31, 2024", "9" * 5000 + " Weeks Ended December 31, 2024",
])
def test_a_full_header_with_an_absurd_count_has_no_period(header):
    assert _parse_period_header(header)["period_type"] is None


def test_a_long_but_computable_count_still_parses():
    period = _parse_period_header("1000 Months Ended December 31, 2024")
    assert (period["period_start"], period["duration_months"]) == (date(1941, 9, 1), 1000)


@pytest.mark.parametrize("upper", ["Jun. 30,", "As of December 31,", "Dec. 31, 2024"])
def test_a_date_above_the_years_is_not_overridden_by_the_phrase_beside_them(upper):
    """A month and day above the years names their period, even where the parser cannot read
    it, so the phrase in the label column does not label them instead."""
    columns, _ = _table(f"""<table><thead>
    <tr><td></td><td colspan="2">{upper}</td></tr>
    <tr><td>Quarters Ended December 31,</td><td>2024</td><td>2023</td></tr></thead>
    <tr><td>Sales</td><td>22</td><td>33</td></tr>
    <tr><td>Cost</td><td>2</td><td>3</td></tr></table>""")
    assert not any("Quarters Ended" in c for c in columns)


# --- follow-up: one placement of value cells for both header paths -------------------------

# A fourth value with no header over it makes the position alignment fail, so the table is
# read through the single-header-row path (_single_row_date_columns)
_UNALIGNED = """<tr><td>Revenues</td><td>6,388</td><td>6,406</td><td>1</td></tr>
<tr><td>Operating income</td><td>2,868</td><td>2,802</td><td>2</td></tr>"""


@pytest.mark.parametrize("extra_rows", [
    # A row with no label: it is not a data row, so it says nothing about the phrase's column
    "<tr><td>12</td><td>14</td><td>16</td></tr>",
    # The row under a rowspan="2" label: its values start after the label it takes (GH #2186)
    """<tr><td rowspan="2">Cost of sales</td><td>3,000</td><td>3,100</td><td>3</td></tr>
    <tr><td>2,900</td><td>3,000</td><td>4</td></tr>""",
])
def test_the_single_header_row_path_reads_value_columns_as_the_table_keeps_them(extra_rows):
    columns, _ = _table(f"""<table>
    <thead><tr><td>Quarters Ended December 31,</td><td>2024</td><td>2023</td></tr></thead>
    {_UNALIGNED}{extra_rows}</table>""")
    assert columns[:2] == ["Quarters Ended December 31, - 2024", "Quarters Ended December 31, - 2023"]  # were "2024", "2023"


def test_value_columns_count_only_rows_the_table_keeps():
    """The row under a rowspan="2" label takes that label, with its values placed after it
    (GH #2186), and a row with no label at all is not kept, so its values do not count."""
    table = parse_html("""<html><body><table>
    <tr><td rowspan="2">Revenues</td><td>6,388</td><td>6,406</td></tr>
    <tr><td>6,000</td><td>6,100</td></tr>
    <tr><td>7</td><td>8</td><td>9</td></tr></table></body></html>""").tables[0]
    assert _value_columns(table.rows) == frozenset({1, 2})  # was {0, 1, 2}
