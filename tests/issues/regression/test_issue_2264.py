"""Regression tests for GH issue #2264: 13F TXT value column drops leading digits.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2264

On pre-2013 multiline TXT 13F-HR infotables, ``colspecs[VALUE_COL][0]`` from the
``<S>/<C>`` marker line can land inside a value that starts left of the marker.
Slicing ``raw_line[value_start:]`` then silently drops the leading digits of the
value (for example, Ryanair's ``484242253.8`` in GGH 2008-Q4 was parsed as
``4242253``).
"""

import pathlib

import pytest

from edgar.thirteenf.parsers.infotable_txt.format_multiline import (
    _cusip_end_in_line,
    _parse_table_with_columns,
    _value_start_for_marker,
    parse_multiline_format,
)

FIXTURES = pathlib.Path(__file__).parent.parent.parent / "fixtures" / "issues" / "regression" / "issue_1072"


def _parse(name: str):
    return parse_multiline_format((FIXTURES / name).read_text(encoding="utf-8", errors="replace"))


@pytest.mark.fast
class TestValueStartForMarker:
    def test_rewinds_when_marker_lands_inside_numeric_token(self):
        line = "783513104000  484242253.8 16652072"
        # Marker lands on '4' inside '484242253.8' (index 16)
        start = _value_start_for_marker(line, 16)
        assert line[start:].startswith("484242253.8")

    def test_rewinds_across_commas_and_decimals(self):
        line = "025816109    1,234,567.89    1000"
        # Marker lands on ',' before 567 (index 18)
        start = _value_start_for_marker(line, 18)
        assert line[start:].startswith("1,234,567.89")

    def test_does_not_rewind_when_marker_is_on_whitespace(self):
        line = "025816109       12345    1000"
        assert _value_start_for_marker(line, 12) == 12

    def test_out_of_bounds_or_zero_marker_unchanged(self):
        line = "12345"
        assert _value_start_for_marker(line, 0) == 0
        assert _value_start_for_marker(line, 10) == 10
        assert _value_start_for_marker(line, -1) == -1

    def test_does_not_rewind_into_adjacent_cusip(self):
        # All-digit CUSIP touching the value column with no whitespace
        line = "APPLE INC          COM     037833100532,173    1000"
        cusip_end = _cusip_end_in_line(line, "037833100", 27, 36)
        assert cusip_end == 36
        # Marker right at start of value ('5') or inside value ('3')
        assert line[_value_start_for_marker(line, 36, min_start=cusip_end):].startswith("532,173")
        cusip_end_mid = _cusip_end_in_line(line, "037833100", 27, 37)
        assert line[_value_start_for_marker(line, 37, min_start=cusip_end_mid):].startswith("532,173")

    def test_does_not_rewind_into_spaced_alphanumeric_cusip(self):
        line = "ACME CORP          COM     G3922B 10 7532,173    1000"
        cusip_end = _cusip_end_in_line(line, "G3922B107", 27, 39)
        assert line[_value_start_for_marker(line, 39, min_start=cusip_end):].startswith("532,173")

    def test_parse_multiline_cusip_touching_value_does_not_absorb_cusip(self):
        table = "\n".join([
            "<S>                <C>     <C>      <C>        <C>     <C>",
            "APPLE INC          COM     037833100532,173    1000    SOLE",
        ])
        rows = _parse_table_with_columns(table)
        assert len(rows) == 1
        assert rows[0]["Cusip"] == "037833100"
        assert int(rows[0]["Value"]) == 532_173
        assert int(rows[0]["SharesPrnAmount"]) == 1000


@pytest.mark.fast
class TestMultilineValueTruncation:
    def test_ggh_2008q4_ryanair_value_not_truncated(self):
        df = _parse("ggh_2008Q4.txt")
        ryanair = df[df["Issuer"].str.contains("RYANAIR", case=False, na=False)]
        assert len(ryanair) == 1
        row = ryanair.iloc[0]
        assert row["Cusip"] == "783513104"
        assert int(row["Value"]) == 484_242_253
        assert int(row["SharesPrnAmount"]) == 16_652_072

    def test_advances_past_cusip_when_marker_lands_inside_cusip(self):
        """Accession 0000783827-04-000006: marker inside CUSIP 002824100 must not rewind into it."""
        line = "ABBOTT LABS                   COM      002824100     807     20,000 SH       SOLE"
        cusip_start = line.index("002824100")
        marker_inside = cusip_start + 3  # lands inside '002824100'
        cusip_end = _cusip_end_in_line(line, "002824100", cusip_start, marker_inside)
        assert cusip_end == cusip_start + 9
        value_start = _value_start_for_marker(line, marker_inside, min_start=cusip_end)
        assert line[value_start:].strip().startswith("807")

    def test_ggh_2008q4_total_value_preserved(self):
        """Accession 0000922423-09-000197: parsed total is 3,374,399,200 across 216 rows.

        The cover page declares 3,411,305,621 (217 entries); the difference is
        Tencent, which the multiline parser currently drops (MGT Capital is
        included after #2294).
        """
        df = _parse("ggh_2008Q4.txt")
        assert len(df) == 216
        assert int(df["Value"].sum()) == 3_374_399_200

    def test_tab_separated_table_keeps_all_its_rows(self):
        """Accession 0001300522-10-000016: five of its rows, with tabs between the fields.

        Rewinding on the 3M line made it the only row the column parser could read,
        so the fallback that reads the whole table never ran: 1 holding instead of 197.
        """
        table = "\n".join([
            "<TABLE>",
            "Form 13F Information Table",
            "\t<C>" * 11,
            "\tValue \tInvestment Discretion\tVoting Authority",
            "\tISSUER\tClass\tCusip\t(x1000)\tShares\tSole\tNone\tShared Other\tSole\tShared\tNone",
            "AFLAC INC\tCommon\t001055102\t1626\t31444\t30704\t740\t30840\t350\t254",
            "AT&T INC\tCommon\t00206R102\t7385\t258212\t195433\t62779\t216914\t41298",
            "ABBOTT LABS\tCommon\t002824100\t7968\t152528\t119137\t33391\t124592\t27586\t350",
            "3M CO\tCommon\t88579Y101\t7538\t86934\t43922\t43012\t47325\t39609",
            "TRANSCANADA CORP\tCommon\t89353D107\t524\t14127\t8070\t6057\t10970\t3157",
            "</TABLE>",
        ])
        df = parse_multiline_format(table)
        assert list(df["Cusip"]) == ["001055102", "00206R102", "002824100", "88579Y101", "89353D107"]
        assert [int(v) for v in df["Value"]] == [1626, 7385, 7968, 7538, 524]
        assert [int(v) for v in df["SharesPrnAmount"]] == [31444, 258212, 152528, 86934, 14127]
