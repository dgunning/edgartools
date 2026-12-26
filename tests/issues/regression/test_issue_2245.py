"""A quarter header with "Amount" under it lost its fiscal period.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2245

Ground truth: TSM 6-K 0001046179-26-000726, exhibit a3q26e_withguidancexfinal.htm
(2026-10-15), the unedited SEC bytes committed for issue 1824. Net income in NT$ million:
763,064 for 3Q26, 452,302 for 3Q25 and 706,562 for 2Q26.
"""

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from edgar._html_financials import _quarter_column_positions
from edgar.earnings import EarningsRelease, _parse_period_header

EXHIBIT = Path(__file__).parents[2] / "fixtures" / "html" / "issue1824" / "a3q26e_withguidancexfinal.htm"


def test_tsm_facts_name_their_quarter():
    release = EarningsRelease(SimpleNamespace(content=EXHIBIT.read_text(encoding="utf-8"), document=EXHIBIT.name))
    facts = release.to_facts_dataframe()
    net = facts[facts["label"] == "Net income"]
    assert {(r.fiscal_year, r.fiscal_period): r.numeric_value for r in net.itertuples()} == {
        (2026, "Q3"): 763_064_000_000,
        (2025, "Q3"): 452_302_000_000,
        (2026, "Q2"): 706_562_000_000,
    }
    assert set(facts["period_type"]) == {"duration"}
    # The header names no date, so none is made up
    assert facts["period_end"].isna().all()


@pytest.mark.parametrize("header", ["3Q26\nAmounta", "3Q26 Amount", "3Q26 - Amount", "Q3 2026 Amounts"])
def test_amount_under_a_quarter_is_not_part_of_the_period(header):
    period = _parse_period_header(header)
    assert (period["fiscal_year"], period["fiscal_period"]) == (2026, "Q3")


@pytest.mark.parametrize("header", ["Amount", "3Q26 %", "3Q26 Amount %", "3Q26 Guidance", "3Q26 Amortization"])
def test_other_words_still_leave_the_header_unread(header):
    assert _parse_period_header(header)["fiscal_period"] is None


@pytest.mark.parametrize("headers, positions", [
    (["3Q26 Amounta", "3Q25 Amounta", "2Q26 Amounta"], [0, 2, 1]),
    (["3Q26", "3Q25", "2Q26"], [0, 2, 1]),
    # A fiscal label beside a dated quarter still can't be placed without the fiscal year end
    (["3Q26", "Three Months Ended September 30, 2025"], []),
])
def test_a_quarter_without_a_date_is_not_a_dated_column(headers, positions):
    """The 6-K income statement skips tables that mix fiscal labels with dated columns."""
    table = SimpleNamespace(dataframe=pd.DataFrame([range(len(headers))], columns=headers))
    assert _quarter_column_positions(table, 2026) == positions
