"""Oracle's percent-change columns were read as amounts, so 9% revenue growth became $9,000,000 (GH #2176).

GitHub Issue: https://github.com/dgunning/edgartools/issues/2176

Oracle's earnings release marks no header row in its tables, so the HTML parser takes
"2024 GAAP | Adj. | 2024 Non-GAAP | 2023 GAAP | Adj. | 2023 Non-GAAP | GAAP | Non-GAAP | GAAP |
Non-GAAP" as the header and leaves the row above it in the body: "Three Months Ended November
30, | % Increase (Decrease) in US $ | % Increase (Decrease) in Constant Currency (2)". Without
that row the last four columns were labelled "GAAP" and "Non-GAAP", not change columns, so
EarningsRelease.to_facts_dataframe() read "9%" as an amount and scaled it to millions: TOTAL
REVENUES had four facts of 9,000,000 beside the filed 14,059 million, and DILUTED WEIGHTED
AVERAGE COMMON SHARES OUTSTANDING had facts of 2 shares. 72 facts in all.

A body row of header text above the first value row, with nothing in the label column and no
number in it, is now read as a header row too. The change columns become "% Increase
(Decrease) in US $ - GAAP" and so on, and stay out of the facts. The period columns take
"Three Months Ended November 30," and "Six Months Ended November 30,", so 104 facts that had
no period now have one.

Ground truth: Oracle's earnings 8-K 0000950170-24-134537 (second quarter of fiscal 2025, ended
November 30, 2024), EX-99.1 committed verbatim under tests/fixtures/html_gz/orcl. Across the
other earnings fixtures no fact changes.
"""
import gzip
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


@pytest.fixture(scope="module")
def oracle_facts():
    path = next((FIXTURES / "orcl").glob("8k_*/*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    release = EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]), "0531")
    return release.to_facts_dataframe()


def test_percent_change_is_not_revenue(oracle_facts):
    revenues = oracle_facts[oracle_facts.label == "TOTAL REVENUES"].numeric_value.dropna()
    # 14,059 and 12,941 for the quarter, 27,366 and 25,394 for the six months
    assert set(revenues) == {14_059_000_000, 12_941_000_000, 27_366_000_000, 25_394_000_000}


def test_percent_change_is_not_a_share_count(oracle_facts):
    shares = oracle_facts[oracle_facts.label == "DILUTED WEIGHTED AVERAGE COMMON SHARES OUTSTANDING"]
    assert set(shares.numeric_value.dropna()) == {2_869, 2_817, 2_860, 2_820}


@pytest.mark.parametrize("value, period_start, period_end, fiscal_year, fiscal_period", [
    (14_059_000_000, date(2024, 9, 1), date(2024, 11, 30), 2025, "Q2"),
    (12_941_000_000, date(2023, 9, 1), date(2023, 11, 30), 2024, "Q2"),
    (27_366_000_000, date(2024, 6, 1), date(2024, 11, 30), 2025, "H1"),
    (25_394_000_000, date(2023, 6, 1), date(2023, 11, 30), 2024, "H1"),
])
def test_revenue_takes_the_period_in_the_recovered_header_row(oracle_facts, value, period_start,
                                                                 period_end, fiscal_year, fiscal_period):
    rows = oracle_facts[(oracle_facts.label == "TOTAL REVENUES") & (oracle_facts.numeric_value == value)]
    assert not rows.empty
    for _, fact in rows.iterrows():
        assert fact.period_type == "duration"
        assert (fact.period_start, fact.period_end) == (period_start, period_end)
        assert (fact.fiscal_year, fact.fiscal_period) == (fiscal_year, fiscal_period)


# Rows of the body that are not headers (review of the fix for GH #2176). Each table is small and
# synthetic; none of these shapes appears in the committed fixtures, so each case is pinned to
# what main reads from it.

def _page(rows: str, header: tuple) -> str:
    head = "<thead><tr>" + "".join(f"<th>{c}</th>" for c in header) + "</tr></thead>"
    return f"<html><body><p>Results</p><table>{head}<tbody>{rows}</tbody></table></body></html>"


def _row(*cells) -> str:
    return "<tr>" + "".join(
        f'<td colspan="{c[1]}">{c[0]}</td>' if isinstance(c, tuple) else f"<td>{c}</td>" for c in cells
    ) + "</tr>"


_BALANCE_ROWS = (_row("Cash and cash equivalents", "100", "90")
                 + _row("Total assets", "900", "880")
                 + _row("Total liabilities", "500", "490"))


def _facts(html: str):
    release = EarningsRelease(SimpleNamespace(content=html, document="synthetic.htm"), "1231")
    facts = release.to_facts_dataframe()
    return facts[facts.numeric_value.notna()]


def test_a_note_spanning_the_value_columns_is_not_a_header():
    # The "%" in the note made both columns change columns, and every fact went
    html = _page(_row("", ("(Unaudited, in millions, except % data)", 2)) + _BALANCE_ROWS,
                 ("", "June 30, 2025", "December 31, 2024"))
    facts = _facts(html)
    assert len(facts) == 6
    assert set(facts.period_end) == {date(2025, 6, 30), date(2024, 12, 31)}
    assert set(facts[facts.label == "Total assets"].numeric_value) == {900_000_000, 880_000_000}


@pytest.mark.parametrize("note", [("(Unaudited)", 2), ("(Unaudited)", 1)])
def test_an_unaudited_row_leaves_the_dates_alone(note):
    # "(Unaudited) - June 30, 2025" no longer read as a date, so the facts lost their period_end
    html = _page(_row("", note) + _BALANCE_ROWS, ("", "June 30, 2025", "December 31, 2024"))
    facts = _facts(html)
    assert len(facts) == 6
    assert set(facts.period_end) == {date(2025, 6, 30), date(2024, 12, 31)}


def test_the_first_block_period_is_not_given_to_the_blocks_below():
    # The full-year 25,920 came back as 2024-10-01 to 2024-12-31. With no period for the whole
    # table, no period is better than the first block's.
    html = _page(_row("Sales:", "", "")
                 + _row("", ("Three Months Ended December 31,", 2))
                 + _row("Revenues", "6,388", "6,406")
                 + _row("Operating income", "2,843", "2,896")
                 + _row("Net income", "2,017", "2,039")
                 + _row("", ("Year Ended December 31,", 2))
                 + _row("Revenues", "25,920", "25,494")
                 + _row("Net income", "8,223", "8,469"),
                 ("", "2024", "2023"))
    facts = _facts(html)
    full_year = facts[facts.numeric_value.isin([25_920, 25_494, 8_223, 8_469])]
    assert len(full_year) == 4
    assert full_year.period_start.isna().all()
    assert not (facts.period_start == date(2024, 10, 1)).any()


@pytest.mark.parametrize("later_header", [
    ("", ("Year Ended December 31,", 2), "% Change"),   # laid out like the first block's
    ("", ("Year Ended December 31,", 3)),               # one cell over all the value columns
    ("Year Ended December 31,", "", "", ""),            # in the label column
    (("Year Ended December 31,", 4),),                  # across the whole table
])
def test_a_later_period_counts_wherever_its_row_puts_it(later_header):
    # The first block's header row has a change column beside the period, so it is a header row
    first_block = (_row("Sales:", "", "", "")
                   + _row("", ("Three Months Ended December 31,", 2), "% Change")
                   + _row("Revenues", "6,388", "6,406", "1%")
                   + _row("Net income", "2,017", "2,039", "2%"))
    header = ("", "2024", "2023", "GAAP")
    # On its own the first block takes its period, so the rows below are what withdraws it
    assert set(_facts(_page(first_block, header)).period_start) == {date(2024, 10, 1), date(2023, 10, 1)}

    facts = _facts(_page(first_block + _row(*later_header)
                         + _row("Revenues", "25,920", "25,494", "3%")
                         + _row("Net income", "8,223", "8,469", "4%"), header))
    assert {25_920, 25_494, 8_223, 8_469} <= set(facts.numeric_value)
    assert facts.period_start.isna().all()
