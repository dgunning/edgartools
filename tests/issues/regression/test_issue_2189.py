"""
Regression test for GitHub Issue #2189:
`get_filings()` across more than one quarter raised
`TypeError: concat_tables() got an unexpected keyword argument 'mode'` on
pyarrow 27.

Root cause: three call sites passed `mode="default"` to `pa.concat_tables`.
That was never a pyarrow argument. Up to pyarrow 26 the function took
`**kwargs` and dropped it without a word, so the call behaved exactly like
`pa.concat_tables(tables)`. pyarrow 27.0.0 removed `**kwargs`, and the same
call became a TypeError. The sites were the quarterly index join in
`edgar/_filings.py` and the two fund series joins in `edgar/funds/core.py`
(those two are also exercised by the #888 and #1143 series tests).

Fix: drop the argument. Behaviour on older pyarrow is unchanged, because the
argument was already being ignored there.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2189
"""
import inspect
from datetime import date

import pyarrow as pa

import edgar._filings as filings_module
import edgar.funds.core as funds_core
from edgar._filings import get_filings_for_quarters

# Two real NPORT-P filings in different quarters, taken from the browse-edgar
# pages saved under tests/fixtures/funds/browse_edgar_series_forms/.
Q3_ROW = ("NPORT-P", "iSHARES TRUST", 1100663, date(2026, 8, 27), "0000940400-26-034998")
Q4_ROW = ("NPORT-P", "VANGUARD SCOTTSDALE FUNDS", 1021882, date(2026, 10, 29), "0001021882-26-000851")


def _index(row):
    form, company, cik, filing_date, accession = row
    return pa.table({
        "form": pa.array([form], type=pa.string()),
        "company": pa.array([company], type=pa.string()),
        "cik": pa.array([cik], type=pa.int32()),
        "filing_date": pa.array([filing_date], type=pa.date32()),
        "accession_number": pa.array([accession], type=pa.string()),
    })


def test_two_quarters_are_joined_into_one_index(monkeypatch):
    by_quarter = {(2026, 3): _index(Q3_ROW), (2026, 4): _index(Q4_ROW)}
    monkeypatch.setattr(
        filings_module, "fetch_filing_index",
        lambda year_and_quarter, index: (year_and_quarter, by_quarter[year_and_quarter]),
    )

    table = get_filings_for_quarters([(2026, 4), (2026, 3)])

    assert table.num_rows == 2
    # Joined in quarter order, whatever order they were asked for.
    assert table.column("accession_number").to_pylist() == [Q3_ROW[4], Q4_ROW[4]]
    assert table.column("cik").to_pylist() == [1100663, 1021882]
    assert table.column("filing_date").to_pylist() == [date(2026, 8, 27), date(2026, 10, 29)]


def test_no_join_passes_an_argument_pyarrow_does_not_have():
    """`mode=` was silently ignored until pyarrow 27 made it an error."""
    accepted = set(inspect.signature(pa.concat_tables).parameters) - {"kwargs"}

    assert "mode" not in accepted
    for module in (filings_module, funds_core):
        assert "concat_tables(" in inspect.getsource(module)
        assert 'mode="default"' not in inspect.getsource(module), module.__name__
