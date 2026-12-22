"""A header row printed again partway down a table was read as a row of values (GH #2177).

GitHub Issue: https://github.com/dgunning/edgartools/issues/2177

J&J's earnings release repeats a table's header over its second block. In the summary table,
"Q4 | Full Year" and "Non-GAAP* ($ in Millions, except EPS) | 2024 | 2023 | % Change | 2024 |
2023 | % Change" head the non-GAAP block, and in the sales tables "Full Year | % Change" and
"($ in Millions) | 2024 | 2023 | Reported | ..." head the full-year block.
EarningsRelease.to_facts_dataframe() read the years in those rows as values: the label "Non-GAAP*
($ in Millions, except EPS)" carries "EPS", so 2024 and 2023 became per-share facts of $2,024 and
$2,023, and "($ in Millions)" gave amount facts of $2,024,000,000 and $2,023,000,000.

A body row whose cells after the label are a header row's cells after its first, or whose whole
row is a header row, is skipped. A single repeated cell counts only when it is a change heading
("% Change"). A row of years that copies no header row ("Maturity | 2027 | 2029") is still data.
So is a row that copies a data row the parser read as a header ("Current assets | — | —"), and a
scale stated only in a skipped row's label still applies to the table.

Ground truth: J&J's earnings 8-K 0000200406-25-000007 (fourth quarter of 2024), EX-99.1 committed verbatim under
tests/fixtures/html_gz/jnj. Adjusted diluted EPS is $2.04 for the quarter and $9.98 for the year.
Across the other earnings fixtures no fact changes.
"""
import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease, _extract_clean_dataframe, _repeats_header_row

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"


@pytest.fixture(scope="module")
def jnj_facts():
    path = next((FIXTURES / "jnj").glob("8k_*/*.htm.gz"))
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    return EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]), "1231").to_facts_dataframe()


def test_a_repeated_header_gives_no_facts(jnj_facts):
    labels = set(jnj_facts.label)
    assert "Non-GAAP* ($ in Millions, except EPS)" not in labels
    assert "($ in Millions)" not in labels
    per_share = jnj_facts[jnj_facts.unit == "USD/shares"].numeric_value.dropna()
    assert per_share.max() < 100


def test_the_block_under_it_is_still_read(jnj_facts):
    adjusted = jnj_facts[jnj_facts.label.str.startswith("Adjusted EPS (diluted)")]
    assert {2.04, 9.98} <= set(adjusted.numeric_value)


@pytest.mark.parametrize("label, values, expected", [
    ("Non-GAAP* ($ in Millions, except EPS)", ["2024", "2023", "% Change", "2024", "2023", "% Change"], True),
    ("Q4", ["Full Year"], True),
    ("Full Year", ["% Change"], True),
    ("Maturity", ["2027", "2029"], False),
    ("Revenue", ["2024"], False),
    ("Goodwill", ["—", "—"], False),
    ("Earnings growth", ["5%"], False),
])
def test_repeats_header_row(label, values, expected):
    headers = [["Q4", "Full Year"], ["Q4", "% Change"],
               ["($ in Millions, expect EPS)", "2024", "2023", "% Change", "2024", "2023", "% Change"],
               ["($ in Millions)", "2024"], ["Current assets", "—", "—"], ["Sales growth", "5%"]]
    assert _repeats_header_row(label, values, headers) is expected


def _release(rows):
    html = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return EarningsRelease(
        SimpleNamespace(content=f"<html><body><table>{html}</table></body></html>", document="ex99.htm"), "1231")


def test_the_scale_in_a_repeated_header_still_applies():
    """Synthetic: the skipped row's label is the only place the table states its scale."""
    facts = _release([
        ["GAAP", "2024", "2023"],
        ["Net sales", "100", "90"],
        ["Net earnings", "20", "18"],
        ["Diluted EPS", "1.10", "1.00"],
        ["Non-GAAP ($ in Millions)", "2024", "2023"],
        ["Adjusted net earnings", "25", "21"],
    ]).to_facts_dataframe()
    assert "Non-GAAP ($ in Millions)" not in set(facts.label)
    assert list(facts[facts.label == "Net sales"].numeric_value) == [100_000_000, 90_000_000]
    assert list(facts[facts.label == "Adjusted net earnings"].numeric_value) == [25_000_000, 21_000_000]
    assert list(facts[facts.label == "Diluted EPS"].numeric_value) == [1.10, 1.00]


def test_a_row_of_dashes_is_not_a_repeated_header():
    """Synthetic: the parser reads "Current assets | — | —" as a second header row, and
    "Goodwill | — | —" has the same values."""
    release = _release([
        ["", "June 30, 2025", "December 31, 2024"],
        ["Current assets", "—", "—"],
        ["Cash and cash equivalents", "100", "90"],
        ["Goodwill", "—", "—"],
        ["Total assets", "900", "880"],
        ["Total liabilities", "500", "490"],
    ])
    assert ["Current assets", "—", "—"] in [[c.content for c in h] for h in release.document.tables[0].headers]
    assert list(_extract_clean_dataframe(release.document.tables[0]).index) == [
        "Cash and cash equivalents", "Goodwill", "Total assets", "Total liabilities"]
