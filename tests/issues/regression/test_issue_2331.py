"""A table that continues the one before it, after a page break, lost its column headers.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2331

Caterpillar prints its reconciliation of the effective tax rate as four tables: the fourth quarter
of 2024, of 2023, and the full years 2024 and 2023. Only the first has header rows ("Profit Before
Taxes | Provision (Benefit) for Income Taxes | Effective Tax Rate"). The other three follow it
with nothing in between but "(more)" and a page number, on the same column grid, and their
columns were read as "Col_0" to "Col_3", with the "%" after each rate in a column of its own.
Without headers nothing said which amount was the profit and which the tax.

A table with no header rows of its own now takes the header rows of the table before it when it
is the next block in the same container, only page furniture lies between them, both span the
same number of grid columns and its values line up under those headers. Across the committed
earnings fixtures only these three Caterpillar tables change.

Ground truth: Caterpillar's earnings 8-K 0000018230-25-000004 (fourth quarter of 2024), EX-99.1
committed verbatim under tests/fixtures/html_gz/cat/8k_2025 (SHA-256 in that README). On the
page, "Annual effective tax rate, excluding discrete items" reads $3,152 | $676 | 21.4% for the
fourth quarter of 2023, $13,383 | $2,968 | 22.2% for 2024 and $13,539 | $2,900 | 21.4% for 2023.
"""
import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, Scale, StatementType

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"

HEADERS = ["Profit Before Taxes", "Provision (Benefit) for Income Taxes", "Effective Tax Rate"]
ROW = "Annual effective tax rate, excluding discrete items"


def _release(html, name="ex99.htm"):
    return EarningsRelease(SimpleNamespace(content=html, document=name), "1231")


@pytest.fixture(scope="module")
def tax_tables():
    path = next((FIXTURES / "cat" / "8k_2025").glob("*.htm.gz"))
    release = _release(gzip.decompress(path.read_bytes()).decode("utf-8"), path.name[:-3])
    return [t for t in release.tables if ROW in t.dataframe.index]


def test_tables_continued_over_a_page_break_take_the_headers(tax_tables):
    first_rows = [t.dataframe.index[0] for t in tax_tables]
    assert first_rows == ["Three Months Ended December 31, 2024 - U.S. GAAP",
                          "Three Months Ended December 31, 2023 - U.S. GAAP",
                          "Twelve Months Ended December 31, 2024 - U.S. GAAP",
                          "Twelve Months Ended December 31, 2023 - U.S. GAAP"]
    for table in tax_tables:
        assert [" ".join(str(c).split()) for c in table.dataframe.columns] == HEADERS


@pytest.mark.parametrize("position, profit, provision, rate", [
    (1, 3152.0, 676.0, 21.4),     # fourth quarter of 2023
    (2, 13383.0, 2968.0, 22.2),   # full year 2024
    (3, 13539.0, 2900.0, 21.4),   # full year 2023
])
def test_the_continued_values_sit_under_their_headers(tax_tables, position, profit, provision, rate):
    # On main these were Col_0 | Col_1 | Col_2 | Col_3 = 3152 | 676 | 21.4 | "%"
    assert list(tax_tables[position].dataframe.loc[ROW]) == [profit, provision, rate]


_TABLE = """<table>{header}
<tr><td>Profit before taxes</td><td>$</td><td>{a}</td><td></td><td>$</td><td>{b}</td></tr>
<tr><td>Provision for income taxes</td><td></td><td>{c}</td><td></td><td></td><td>{d}</td></tr>
</table>"""
_HEADER = "<thead><tr><td>(Dollars in millions)</td><td colspan=\"2\">2024</td><td></td><td colspan=\"2\">2023</td></tr></thead>"


def _columns(between):
    html = ("<html><body><p>Reconciliation</p><div>"
            + _TABLE.format(header=_HEADER, a="3,243", b="3,249", c="463", d="587")
            + between
            + _TABLE.format(header="", a="13,373", b="13,050", c="2,629", d="2,781")
            + "</div></body></html>")
    return [[str(c) for c in t.dataframe.columns] for t in _release(html).tables]


def test_only_page_furniture_may_sit_between_the_tables():
    assert _columns("<div>(more)</div><div>16</div>") == [["2024", "2023"], ["2024", "2023"]]
    # A heading between them starts another table, which keeps columns of its own
    assert _columns("<p>Segment information</p>")[1] == ["Col_0", "Col_1"]


def test_a_table_with_a_caption_of_its_own_does_not_continue():
    second = _TABLE.format(header="", a="13,373", b="13,050", c="2,629", d="2,781")
    second = second.replace("<table>", "<table><caption>Segment information</caption>", 1)
    html = ("<html><body><div>"
            + _TABLE.format(header=_HEADER, a="3,243", b="3,249", c="463", d="587")
            + second + "</div></body></html>")
    assert [str(c) for c in _release(html).tables[1].dataframe.columns] == ["Col_0", "Col_1"]


_RATE_HEADER = ('<thead><tr><td>(Dollars in millions)</td><td colspan="2">Profit Before Taxes</td>'
                '<td colspan="3">Effective Tax Rate</td></tr></thead>')


def _rate_row(label, profit, rate, percent):
    return f"<tr><td>{label}</td><td>$</td><td>{profit}</td><td></td><td>{rate}</td><td>{percent}</td></tr>"


def _rate_tables(second_percent):
    first = ("<table>" + _RATE_HEADER + _rate_row("Fourth quarter", "3,243", "14.3", "%")
             + _rate_row("Excluding discrete items", "3,126", "20.9", "%") + "</table>")
    second = ("<table>" + _rate_row("Prior year", "3,249", "18.1", second_percent)
              + _rate_row("Prior year excluding discrete items", "3,152", "21.4", second_percent) + "</table>")
    html = f"<html><body><div>{first}<div>(more)</div>{second}</div></body></html>"
    return [[str(c) for c in t.dataframe.columns] for t in _release(html).tables]


def test_figures_under_a_percent_column_need_the_percent_sign():
    """Plain amounts where the table above prints rates with a "%" are laid out differently, so
    they are not read as rates under its headers."""
    assert _rate_tables("%")[1] == ["Profit Before Taxes", "Effective Tax Rate"]
    assert _rate_tables("")[1] != ["Profit Before Taxes", "Effective Tax Rate"]


def test_a_continued_table_keeps_the_scale_currency_and_statement_type():
    """"(euros in thousands)" and the statement title are printed only above the first part;
    the part after the page break holds amounts in the same unit, of the same statement."""
    header = ('<thead><tr><td></td><td colspan="2">Three Months Ended March 31, 2024</td>'
              '<td colspan="2">Three Months Ended March 31, 2023</td></tr></thead>')

    def line(label, this_year, last_year):
        return f"<tr><td>{label}</td><td></td><td>{this_year}</td><td></td><td>{last_year}</td></tr>"

    html = ("<html><body><div><p>CONSOLIDATED STATEMENTS OF OPERATIONS</p><p>(euros in thousands)</p>"
            "<table>" + header + line("Net sales", "9,000", "8,000") + line("Cost of sales", "5,000", "4,500")
            + line("Gross profit", "4,000", "3,500") + line("Operating income", "2,000", "1,500") + "</table>"
            "<div>(more)</div><div>5</div>"
            "<table>" + line("Other items", "1,020", "1,010") + line("Remaining items", "1,030", "1,040")
            + "</table></div></body></html>")
    first, second = _release(html).tables

    assert list(second.dataframe.columns) == list(first.dataframe.columns)
    assert (second.scale, second.currency) == (first.scale, first.currency) == (Scale.THOUSANDS, "EUR")
    assert second.statement_type == first.statement_type == StatementType.INCOME_STATEMENT
    fact = second.to_facts_dataframe().iloc[0]
    assert (fact["numeric_value"], fact["unit"]) == (1_020_000.0, "EUR")


def test_a_continued_table_that_states_its_own_unit_keeps_it():
    """A part that says "(euros in thousands)" over its figures is not in the millions of
    dollars of the part above it."""
    header = ('<thead><tr><td></td><td colspan="2">2024</td><td colspan="2">2023</td></tr></thead>')

    def line(label, this_year="", last_year=""):
        return f"<tr><td>{label}</td><td></td><td>{this_year}</td><td></td><td>{last_year}</td></tr>"

    html = ("<html><body><div><p>CONSOLIDATED STATEMENTS OF OPERATIONS</p><p>(In millions)</p>"
            "<table>" + header + line("Net sales", "9,000", "8,000") + line("Cost of sales", "5,000", "4,500")
            + line("Operating income", "2,000", "1,500") + "</table><div>(more)</div><div>5</div>"
            "<table>" + line("(euros in thousands)") + line("North America", "41,020", "31,010")
            + line("Europe", "21,030", "11,040") + "</table></div></body></html>")
    first, second = _release(html).tables

    assert list(second.dataframe.columns) == list(first.dataframe.columns) == ["2024", "2023"]
    assert (first.scale, first.currency) == (Scale.MILLIONS, "USD")
    assert (second.scale, second.currency) == (Scale.THOUSANDS, "EUR")
    fact = second.to_facts_dataframe().iloc[0]
    assert (fact["numeric_value"], fact["unit"]) == (41_020_000.0, "EUR")
