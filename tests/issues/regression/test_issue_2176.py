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
