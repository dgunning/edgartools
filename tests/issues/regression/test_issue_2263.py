"""Old 13F text tables lost holdings whose line contains "Investment" or "Principal".

GitHub Issue: https://github.com/dgunning/edgartools/issues/2263

Both words occur in the headings of these tables ("Investment Discretion", "Principal Amount") and in company names.
The parser skipped every line with one of them as a heading, so MGT Capital Investments, Principal Financial Group and
SEI Investments were missing. A name split over two lines lost its first line the same way: Washington Real Estate
Investment Trust came back as "Trust".

A line with one of the two words is now a heading only if it has no CUSIP and has text to the right of the name column.

The lines come from these 13F-HR filings:

- Gilder Gagnon Howe & Co, 2008-12-31, accession 0000922423-09-000197 (the fixture of #1072)
- Bridgewater Associates, 2009-03-31, accession 0000914121-09-000832
- Bridgewater Associates, 2007-06-30, accession 0000914121-07-001854
"""
import pytest

from edgar.thirteenf.parsers.infotable_txt import parse_infotable_txt
from tests.paths import FIXTURES_DIR

pytestmark = [pytest.mark.fast, pytest.mark.regression]

GILDER_2008Q4 = FIXTURES_DIR / "issues" / "regression" / "issue_1072" / "ggh_2008Q4.txt"

BRIDGEWATER_2009Q1 = """\
<S>                                  <C>               <C>        <C>       <C>      <C>  <C>   <C>         <C>       <C>
Principal Financial Group Inc        COM               74251V102   1,989    243164   SH         SOLE        N/A       SOLE
PROGRESS ENERGY INC                  COM               743263105     650     17914   SH         SOLE        N/A       SOLE
SEI Investments Co                   COM               784117103   2,163    177113   SH         SOLE        N/A       SOLE
"""

BRIDGEWATER_2007Q2 = """\
<S>                                    <C>               <C>        <C>       <C>        <C>  <C>   <C>         <C>       <C>
WASHINGTON MUTUAL INC                  COM               939322103     2,187     51,300  SH         SOLE        N/A       SOLE
Washington Real Estate Investment
  Trust                                SH BEN INT        939653101     5,056    148,700  SH         SOLE        N/A       SOLE
"""


def _parse_rows(rows):
    return parse_infotable_txt(f"FORM 13F INFORMATION TABLE\n<TABLE>\n{rows}</TABLE>")


def test_mgt_capital_investments_is_in_the_table():
    table = parse_infotable_txt(GILDER_2008Q4.read_text(encoding="utf-8"))
    mgt = table[table["Cusip"] == "55302P103"]
    assert mgt["Issuer"].tolist() == ["MGT CAPITAL INVESTMENTS INC"]
    # The filing prints the value as 195400.56
    assert mgt[["Value", "SharesPrnAmount", "SoleVoting", "NonVoting"]].values.tolist() == [[195_400, 342_808, 81_287, 261_521]]


def test_principal_financial_and_sei_investments_are_in_the_table():
    table = _parse_rows(BRIDGEWATER_2009Q1)
    assert table[["Issuer", "Cusip", "Value", "SharesPrnAmount"]].values.tolist() == [
        ["Principal Financial Group Inc", "74251V102", 1_989, 243_164],
        ["PROGRESS ENERGY INC", "743263105", 650, 17_914],
        ["SEI Investments Co", "784117103", 2_163, 177_113],
    ]


def test_a_call_option_on_principal_financial_is_in_the_table():
    """A made-up line. Some filers list options under codes such as 594918904, calls on Microsoft. Most fail the check digit."""
    call = BRIDGEWATER_2009Q1.replace("COM               74251V102", "CALL              74251V902")
    table = _parse_rows(call)
    assert table[["Issuer", "Cusip", "Value"]].values.tolist()[0] == ["Principal Financial Group Inc", "74251V902", 1_989]


def test_a_name_split_over_two_lines_keeps_its_first_line():
    table = _parse_rows(BRIDGEWATER_2007Q2)
    assert table[["Issuer", "Cusip"]].values.tolist() == [
        ["WASHINGTON MUTUAL INC", "939322103"],
        ["Washington Real Estate Investment Trust", "939653101"],
    ]


@pytest.mark.parametrize("heading", [
    "Issuer                               Class             Cusip      Value     Principal",
    "Issuer                               Class             Cusip      Value     Investment",
    "                                                                  -----     Principal",
])
def test_a_repeated_heading_is_still_skipped(heading):
    """Made-up headings, as after a page break. They must not end the table or become part of the next name."""
    marker, _, progress_energy, _ = BRIDGEWATER_2009Q1.splitlines(keepends=True)
    table = _parse_rows(marker + progress_energy + heading + "\n" + progress_energy)
    assert table["Issuer"].tolist() == ["PROGRESS ENERGY INC", "PROGRESS ENERGY INC"]
