"""A footnote row inside an earnings table became a fact of -1 and could cost the table its periods.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2185

A row such as "(1) | Includes restructuring charges" was read as a data row: "(1)" counts as a
number, so it became the value -1 and the footnote text became the row label. The marker cell
also sat in the label column, so a period phrase over that column ("Quarters Ended December
31,") no longer joined the year columns and every fact in the table lost its period. A row whose
first cell is a bare "(n)" followed only by text is now a footnote, not a data row.

Ground truth: Plexus Corp. earnings 8-K 0000785786-25-000006 (filed 2025-01-22), EX-99.1
committed verbatim under tests/fixtures/html_gz/plxs/8k_2025. Its Business Segments table
($ in millions) ends with Total Revenue of $976 for the three months ended Dec 28, 2024, followed
by the row "(1) | In the first quarter of fiscal 2025, Plexus changed its internal management
reporting ...", which came back as a fact of -1.
"""
import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest

from edgar.earnings import EarningsRelease

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html_gz"

ISSUE_HTML = """<html><body><p>CONSOLIDATED STATEMENTS OF INCOME</p><p>(In millions)</p><table>
<tr><td>Quarters Ended December 31,</td><td>2024</td><td>2023</td></tr>
<tr><td>Revenues</td><td>6,388</td><td>6,406</td></tr>
<tr><td>Operating income</td><td>2,843</td><td>2,896</td></tr>
<tr><td>(1)</td><td>Includes restructuring charges</td><td></td></tr>
</table></body></html>"""


def test_footnote_row_is_not_a_fact_and_periods_are_kept():
    release = EarningsRelease(SimpleNamespace(content=ISSUE_HTML, document="ex99.htm"), "1231")
    facts = release.to_facts_dataframe()

    assert list(facts["label"]) == ["Revenues", "Operating income", "Revenues", "Operating income"]
    assert list(facts["numeric_value"]) == [6_388e6, 2_843e6, 6_406e6, 2_896e6]
    assert set(facts["period_type"]) == {"duration"}
    assert [str(d) for d in facts["period_end"]] == ["2024-12-31", "2024-12-31", "2023-12-31", "2023-12-31"]


def test_plexus_segment_table_footnote():
    path = FIXTURES / "plxs" / "8k_2025" / "plxsf25q1earningsrelease-e.htm.gz"
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    facts = EarningsRelease(SimpleNamespace(content=html, document=path.name[:-3]), None).to_facts_dataframe()

    assert not facts["label"].str.startswith("In the first quarter of fiscal 2025, Plexus").any()
    total = facts[(facts["label"] == "Total Revenue (1)") & (facts["period_end"].astype(str) == "2024-12-28")]
    assert list(total["numeric_value"]) == [976_000_000]
