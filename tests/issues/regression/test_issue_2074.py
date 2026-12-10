"""Earnings release facts labelled fiscal periods by calendar quarter.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2074

_parse_period_header() set fiscal_year to the calendar year of a column's period end and
fiscal_period to the calendar quarter of its end month, so every company whose year does
not end in December got the wrong labels. Microsoft's quarter ended June 30, 2024 came back
as 2024 Q2 (it is FY2024 Q4), and Oracle's quarter ended November 30, 2024 as 2024 Q4 (FY2025
Q2), with its six months as H2 (FY2025 H1).

EarningsRelease now takes the company's fiscal year end ("MMDD"), and from_filing() reads it
from the filing's SGML header ("FISCAL YEAR END: 0531" for Oracle), which costs no request. The
quarter comes from the days since the prior year end, not the end month, so 52/53-week
calendars still line up: Apple's quarter ended December 28, 2024 is FY2025 Q1. Without a
fiscal year end, both labels are None for dated columns rather than a calendar guess.

Ground truth: Oracle's earnings 8-K 0000950170-24-134537 and Microsoft's 0000950170-24-087835,
each EX-99.1 committed verbatim under tests/fixtures/html_gz/<ticker>/8k_2024 (SHA-256 in that
README). Fiscal year ends from the filing headers: Oracle 0531, Microsoft 0630, Apple 0927,
Deere 1102, Costco 0831, Johnson & Johnson 1229.
"""
import gzip
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, _filing_fiscal_year_end, _fiscal_labels
from edgar.exceptions import ValidationError

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


def _facts(ticker, fiscal_year_end):
    path = next((FIXTURES / ticker / "8k_2024").glob("*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    release = EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]), fiscal_year_end)
    facts = release.to_facts_dataframe()
    return facts[facts["source_statement"] == "income_statement"]


@pytest.fixture(scope="module")
def oracle():
    return _facts("orcl", "0531")


@pytest.fixture(scope="module")
def microsoft():
    return _facts("msft", "0630")


def _labels(facts, label, value):
    rows = facts[(facts["label"] == label) & (facts["numeric_value"] == value) & facts["period_end"].notna()]
    assert len(rows) == 1, (label, value, len(rows))
    row = rows.iloc[0]
    return row["period_end"], row["fiscal_year"], row["fiscal_period"]


@pytest.mark.parametrize("value, period_end, fiscal_year, fiscal_period", [
    (14_059_000_000, date(2024, 11, 30), 2025, "Q2"),   # three months; was 2024 Q4
    (12_941_000_000, date(2023, 11, 30), 2024, "Q2"),
    (27_366_000_000, date(2024, 11, 30), 2025, "H1"),   # six months; was 2024 H2
])
def test_oracle_revenue_follows_its_may_year(oracle, value, period_end, fiscal_year, fiscal_period):
    assert _labels(oracle, "Total revenues", value) == (period_end, fiscal_year, fiscal_period)


@pytest.mark.parametrize("value, period_end, fiscal_year, fiscal_period", [
    (64_727_000_000, date(2024, 6, 30), 2024, "Q4"),    # was 2024 Q2
    (245_122_000_000, date(2024, 6, 30), 2024, "FY"),
])
def test_microsoft_revenue_follows_its_june_year(microsoft, value, period_end, fiscal_year, fiscal_period):
    assert _labels(microsoft, "Total revenue", value) == (period_end, fiscal_year, fiscal_period)


def test_without_a_fiscal_year_end_the_labels_are_none():
    facts = _facts("orcl", None)
    dated = facts[facts["period_end"].notna()]
    assert len(dated) > 0
    assert dated["fiscal_year"].isna().all() and dated["fiscal_period"].isna().all()


# --- the fiscal year end comes from the filing header ---------------------------

def _filing(*fiscal_year_ends):
    filers = [SimpleNamespace(company_information=SimpleNamespace(fiscal_year_end=f)) for f in fiscal_year_ends]
    return SimpleNamespace(header=SimpleNamespace(filers=filers), accession_no="0000950170-24-134537")


def test_fiscal_year_end_is_read_from_the_header():
    assert _filing_fiscal_year_end(_filing("0531")) == "0531"
    assert _filing_fiscal_year_end(_filing("", "0630")) == "0630"
    assert _filing_fiscal_year_end(_filing()) is None


@pytest.mark.parametrize("bad", ["June", "1332", "0631x", 630])
def test_a_malformed_fiscal_year_end_raises(bad):
    with pytest.raises(ValidationError, match="MMDD") as raised:
        EarningsRelease(SimpleNamespace(content="", document="x"), bad)
    assert raised.value.parameter == "fiscal_year_end"


# --- 52/53-week calendars, by days from the year end -----------------------------

@pytest.mark.parametrize("fiscal_year_end, period_end, months, expected", [
    ("0927", date(2024, 12, 28), 3, (2025, "Q1")),   # Apple: Q1 FY2025
    ("0927", date(2024, 9, 28), 12, (2024, "FY")),   # Apple: FY2024 closed a day after "0927"
    ("1102", date(2025, 1, 26), 3, (2025, "Q1")),    # Deere: first quarter 2025
    ("1102", date(2024, 10, 27), 12, (2024, "FY")),  # Deere: FY2024 closed six days before "1102"
    ("0831", date(2023, 9, 3), 12, (2023, "FY")),    # Costco: FY2023 closed three days after "0831"
    ("0831", date(2025, 2, 16), 6, (2025, "H1")),    # Costco: 24 weeks
    ("0831", date(2025, 5, 11), 3, (2025, "Q3")),    # Costco: a 12-week third quarter
    ("1229", date(2023, 12, 31), 12, (2023, "FY")),  # Johnson & Johnson
    ("0531", date(2025, 2, 28), 9, (2025, "9M")),    # FedEx: nine months
    ("1231", date(2024, 3, 29), 3, (2024, "Q1")),    # Coca-Cola: quarter ended March 29
])
def test_fiscal_labels_by_days_from_the_year_end(fiscal_year_end, period_end, months, expected):
    assert _fiscal_labels(period_end, months, fiscal_year_end) == expected


def test_a_period_off_the_fiscal_calendar_keeps_only_its_year():
    # Twelve months ended December 31 for a June year: a trailing twelve months, not a fiscal year
    assert _fiscal_labels(date(2024, 12, 31), 12, "0630") == (2025, None)
    # An instant at a quarter end has a fiscal year and no fiscal period, as before
    assert _fiscal_labels(date(2024, 11, 30), None, "0531") == (2025, None)
