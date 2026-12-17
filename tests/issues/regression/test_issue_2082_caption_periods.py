"""Earnings release facts had no period when the period was written in the caption above the table.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2082

Shape 2 of the issue: Deere's statements carry the period in a caption line above the table,
"For the Three Months Ended January 26, 2025 and January 28, 2024", and label their columns
"2025" and "2024" only, so 565 of 599 income-statement and cash-flow facts had no period_type.
Pfizer's revenue table is captioned "FOURTH-QUARTER 2024 and 2023 - (UNAUDITED)" over columns
such as "WORLDWIDE - 2024" and "WORLDWIDE - 2023(a)".

A year column whose own label gives no period now takes one from the nearest caption line
above its table, matched by year: a span and a date give a dated period, a fiscal label gives
fiscal_year and fiscal_period with no dates, as a fiscal-label header does (GH #2076). The
caption is looked for in the four blocks above the table, stopping at another table. Only a
whole line that is a caption counts, and one naming two period lengths ("Three and Twelve
Months Ended") gives nothing. Column labels are unchanged.

Not covered here: Pfizer's "TWELVE MONTHS 2024 and 2023" table, whose caption is not a period
the header parser reads, and Caterpillar's segment tables, whose header row is not read at all
(their columns are Col_N), so the values have no year to pair with a caption.

Ground truth: Deere's earnings 8-K 0001558370-25-000892 (quarter ended January 26, 2025) and
Pfizer's 0000078003-25-000017 (fourth quarter of 2024), EX-99.1 committed verbatim under
tests/fixtures/html_gz/de and pfe (SHA-256 in that README). Across the eight earlier earnings
fixtures and Caterpillar's 0000018230-25-000004, no fact changes. In Deere and Pfizer only the
period fields of facts that had no period change.
"""
import gzip
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, _caption_period_headers

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


def _release(ticker, fiscal_year_end):
    path = next((FIXTURES / ticker / "8k_2025").glob("*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    return EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]), fiscal_year_end)


@pytest.fixture(scope="module")
def deere_facts():
    return _release("de", "1102").to_facts_dataframe()


@pytest.fixture(scope="module")
def pfizer_facts():
    return _release("pfe", "1231").to_facts_dataframe()


# period_start is not pinned: the header parser counts back whole calendar months from the end
# date (November 1 here, where Deere's quarter began October 28), for headers and captions alike.
@pytest.mark.parametrize("statement, label, value, period_end, fiscal_year", [
    # The statement of consolidated income, not the summary table above it, which has full headers
    ("income_statement", "Net Income Attributable to Deere & Company", 869_000_000,
     date(2025, 1, 26), 2025),
    ("income_statement", "Net Income Attributable to Deere & Company", 1_751_000_000,
     date(2024, 1, 28), 2024),
    ("cash_flow", "Net cash used for operating activities", -1_132_000_000,
     date(2025, 1, 26), 2025),
    ("cash_flow", "Net cash used for operating activities", -908_000_000,
     date(2024, 1, 28), 2024),
])
def test_deere_year_columns_take_the_period_in_the_caption(deere_facts, statement, label, value,
                                                          period_end, fiscal_year):
    rows = deere_facts[(deere_facts.source_statement == statement) & (deere_facts.label == label)
                       & (deere_facts.numeric_value == value)]
    assert not rows.empty
    for _, fact in rows.iterrows():
        assert fact.period_type == "duration"
        assert fact.period_end == period_end
        assert (fact.fiscal_year, fact.fiscal_period) == (fiscal_year, "Q1")


def test_deere_only_the_footnote_columns_keep_no_period(deere_facts):
    core = deere_facts[deere_facts.source_statement.isin(["income_statement", "cash_flow"])]
    missing = core[core.period_type.isna()]
    # Was 565 of 599. The six left are footnote numbers read as a value column (Col_8),
    # scaled to millions like the amounts beside them.
    assert len(core) == 599
    assert len(missing) == 6
    assert set(missing.numeric_value / 1_000_000) <= {1.0, 4.0, 11.0, 13.0, 16.0}


@pytest.mark.parametrize("value, fiscal_year", [(17_763_000_000, 2024), (14_570_000_000, 2023)])
def test_pfizer_revenue_columns_take_the_fiscal_quarter_in_the_caption(pfizer_facts, value, fiscal_year):
    rows = pfizer_facts[(pfizer_facts.label == "TOTAL REVENUES") & (pfizer_facts.numeric_value == value)]
    assert not rows.empty
    for _, fact in rows.iterrows():
        assert fact.period_type == "duration"
        assert (fact.fiscal_year, fact.fiscal_period) == (fiscal_year, "Q4")
        assert fact.period_start is None and fact.period_end is None


def test_pfizer_twelve_month_revenue_table_is_left_alone(pfizer_facts):
    # "TWELVE MONTHS 2024 and 2023" is not a period the header parser reads
    # The reconciliation tables carry the same total with an FY period of their own
    rows = pfizer_facts[(pfizer_facts.label == "TOTAL REVENUES") & pfizer_facts.period_type.isna()]
    assert set(rows.numeric_value) == {63_627e6, 59_553e6, 38_691e6, 28_145e6, 24_936e6, 31_408e6}


@pytest.mark.parametrize("caption, expected", [
    ("For the Three Months Ended January 26, 2025 and January 28, 2024",
     {2025: "For the Three Months Ended January 26 - 2025", 2024: "For the Three Months Ended January 28 - 2024"}),
    ("Three Months Ended December 31, 2024 and 2023",
     {2024: "Three Months Ended December 31 - 2024", 2023: "Three Months Ended December 31 - 2023"}),
    ("Years Ended December 31, 2024, 2023 and 2022 (Unaudited)",
     {2024: "Years Ended December 31 - 2024", 2023: "Years Ended December 31 - 2023",
      2022: "Years Ended December 31 - 2022"}),
    ("FOURTH-QUARTER 2024 and 2023 - (UNAUDITED)", {2024: "FOURTH-QUARTER 2024", 2023: "FOURTH-QUARTER 2023"}),
    ("Three Months Ended Dec. 31, 2024 and 2023",
     {2024: "Three Months Ended December 31 - 2024", 2023: "Three Months Ended December 31 - 2023"}),
])
def test_a_caption_names_a_period_for_each_year(caption, expected):
    assert _caption_period_headers(caption) == expected


@pytest.mark.parametrize("caption", [
    "Three and Twelve Months Ended December 31, 2024 and 2023",  # two period lengths
    "Total sales and revenues for the fourth quarter of 2024 were $16.215 billion",  # a sentence
    "MOLINE, Illinois (February 13, 2025)",  # a dateline
    "Three Months Ended March 31, 2024 and December 31, 2024",  # one year, two dates
    "TWELVE MONTHS 2024 and 2023",  # not a period the parser reads
    "December 31, 2024 and 2023",  # no span: may be the second line of a split caption
    "FİRST QUARTER 2024",  # a case-insensitive match that lowers to no known word
    "12 Weeks Ended February 1, 2025 and 2024",  # a week-based end date differs each year
    "Three Months Ended September 28, 2024 and 2023",  # not a month end, so 2023 has no date
    "Fiscal 2025 Outlook",
    "2024 and 2023",
    "",
])
def test_other_lines_are_not_captions(caption):
    assert _caption_period_headers(caption) == {}


def _facts(html):
    return EarningsRelease(SimpleNamespace(content=html, document="x.htm"), "1231").to_facts_dataframe()


_ROWS = ("<tr><td>Revenue</td><td>100</td><td>90</td></tr>"
         "<tr><td>Cost of sales</td><td>60</td><td>50</td></tr>"
         "<tr><td>Net income</td><td>40</td><td>40</td></tr>")


def _table(header):
    return f"<table><tr><td></td>{header}</tr>{_ROWS}</table>"


def test_a_caption_above_year_columns_gives_them_its_period():
    facts = _facts(f"<html><body><p>STATEMENTS OF INCOME</p>"
                   f"<p>For the Three Months Ended December 31, 2024 and 2023</p>"
                   f"{_table('<td>2024</td><td>2023</td>')}</body></html>")
    revenue = facts[facts.label == "Revenue"].set_index("numeric_value")
    assert revenue.loc[100.0, "period_end"] == date(2024, 12, 31)
    assert revenue.loc[90.0, "period_end"] == date(2023, 12, 31)
    assert (revenue.fiscal_period == "Q4").all()


def test_a_caption_above_another_table_does_not_reach_past_it():
    facts = _facts(f"<html><body><p>For the Three Months Ended December 31, 2024 and 2023</p>"
                   f"{_table('<td>Three Months Ended December 31, 2024</td><td>Three Months Ended December 31, 2023</td>')}"
                   f"{_table('<td>2024</td><td>2023</td>')}</body></html>")
    # The second table's years get nothing from the caption over the first
    assert facts.period_type.isna().sum() == 6


@pytest.mark.parametrize("header", [
    "<td>Twelve Months - 2024</td><td>Twelve Months - 2023</td>",  # the group names a period
    "<td>2025</td><td>2026</td>",  # years the caption does not name
])
def test_year_columns_the_caption_does_not_fit_keep_no_period(header):
    facts = _facts(f"<html><body><p>For the Three Months Ended December 31, 2024 and 2023</p>"
                   f"{_table(header)}</body></html>")
    assert facts.period_type.isna().all()


def test_a_column_with_its_own_period_keeps_it():
    facts = _facts(f"<html><body><p>For the Three Months Ended December 31, 2024 and 2023</p>"
                   f"{_table('<td>Year Ended December 31, 2024</td><td>2023</td>')}</body></html>")
    revenue = facts[facts.label == "Revenue"].set_index("numeric_value")
    assert revenue.loc[100.0, "fiscal_period"] == "FY"
    assert revenue.loc[90.0, "fiscal_period"] == "Q4"


def test_caterpillar_segment_columns_take_no_period_from_the_caption():
    # The tables under "For the Three Months Ended December 31, 2024" have a segment header row
    # (Consolidated, Machinery, Energy & Transportation, ...) the builder doesn't read, so their
    # columns are Col_N, and a fifth column holds footnote markers read as values. The columns
    # are segments, not years, so the caption gives them nothing.
    facts = _release("cat", "1231").to_facts_dataframe()
    core = facts[facts.source_statement.isin(["income_statement", "cash_flow"])]
    assert (len(core), int(core.period_type.isna().sum())) == (904, 719)


@pytest.mark.parametrize("captions", [
    # A caption split over two lines: the date line alone is not read as balance dates
    ["Three Months Ended", "December 31, 2024 and 2023"],
    ["For the Three and Twelve Months Ended", "December 31, 2024 and 2023"],
    ["For the Three and", "Twelve Months Ended December 31, 2024 and 2023"],
    # A nearer line that names a period this does not read stops the search
    ["Q4 2024 and 2023", "ANNUAL RESULTS"],
    ["Q4 2024 and 2023", "TWELVE MONTHS 2024 and 2023"],
    ["Q4 2024 and 2023", "Q1 2024 and 2023 (Unaudited) (1)"],
    ["Q4 2024 and 2023", "1Q24 and 1Q23"],
    ["Q4 2024 and 2023", "H1 RESULTS"],
    ["Q4 2024 and 2023", "Q1FY24 and Q1FY23"],
    ["Q4 2024 and 2023", "First Qtr."],
    ["Fourth Quarter and the", "Full Year 2024 and 2023"],
    # The line above the caption is read even when the caption is the fourth block up
    ["For the Three and", "Twelve Months Ended December 31, 2024 and 2023", "(Unaudited)", "Note 1",
     "Consolidated"],
    ["Q4 2024 and 2023", "As of 9/30/24"],
])
def test_an_unread_or_split_caption_gives_no_period(captions):
    lines = "".join(f"<p>{line}</p>" for line in captions)
    facts = _facts(f"<html><body>{lines}{_table('<td>2024</td><td>2023</td>')}</body></html>")
    assert facts.period_type.isna().all()


@pytest.mark.parametrize("caption, group", [
    ("Q4 2024 and 2023", group)
    for group in ["Annual", "TTM", "Trailing", "Year to date", "H1", "Yearly", "Y.T.D.", "Y-T-D", "First Qtr.",
                  "Yr", "Nine Mo.", "Jan-Mar"]
] + [("Years Ended December 31, 2024 and 2023", group) for group in ["QTD", "Qtr", "Mos"]])
def test_a_column_group_that_names_a_period_keeps_no_period(caption, group):
    facts = _facts(f"<html><body><p>{caption}</p>"
                   f"{_table(f'<td>{group} - 2024</td><td>{group} - 2023</td>')}</body></html>")
    assert facts.period_type.isna().all()


@pytest.mark.parametrize("line_above", ["Schedule 2", "Note 1", "12", "DEERE & COMPANY"])
def test_an_ordinary_line_above_the_caption_does_not_block_it(line_above):
    facts = _facts(f"<html><body><p>{line_above}</p><p>Three Months Ended December 31, 2024 and 2023</p>"
                   f"{_table('<td>2024</td><td>2023</td>')}</body></html>")
    assert (facts.fiscal_period == "Q4").all()


@pytest.mark.parametrize("header", [
    "<td>Predecessor - 2024</td><td>Successor - 2024</td>",  # groups that name a slice of the year
    "<td>Total - 2024</td><td>Total - 2024</td>",  # one group, the same year twice
])
def test_columns_that_split_a_year_keep_no_period(header):
    facts = _facts(f"<html><body><p>For the Three Months Ended December 31, 2024 and 2023</p>"
                   f"{_table(header)}</body></html>")
    assert facts.period_type.isna().all()


def test_a_deeply_nested_table_still_ends_the_search():
    inner = "<table><tr><td></td><td>Q1</td></tr><tr><td>Units</td><td>5</td></tr><tr><td>Stores</td><td>7</td></tr></table>"
    nested = "<div>" * 12 + inner + "</div>" * 12
    facts = _facts(f"<html><body><p>For the Year Ended December 31, 2024 and 2023</p>{nested}"
                   f"<p>(Unaudited)</p>{_table('<td>2024</td><td>2023</td>')}</body></html>")
    assert facts[facts.label == "Revenue"].period_type.isna().all()
