"""scripts/ground_truth.py decides whether a contributor is told "found" or "not found", so its matching is pinned here.

Nothing in this file touches the network. The rows below are copied from SEC's company-facts API:

* Tyson Foods FY2020 10-K, 0000100493-20-000132: total assets 34741000000, printed as 34,741 (in millions).
  The 10-K/A, 0000100493-21-000009, restates the same date to 34456000000.
* Spirit AeroSystems FY2024 10-K, 0001628280-25-009088: NetIncomeLoss -2139800000.
"""
import importlib.util
import sys
from decimal import Decimal
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("ground_truth", Path(__file__).resolve().parents[2] / "scripts" / "ground_truth.py")
ground_truth = importlib.util.module_from_spec(_spec)
sys.modules["ground_truth"] = ground_truth
_spec.loader.exec_module(ground_truth)

ACCESSION = "0000100493-20-000132"
COMPANY_FACTS = {"facts": {"us-gaap": {
    "Assets": {"units": {"USD": [
        {"end": "2020-10-03", "val": 34741000000, "accn": ACCESSION, "form": "10-K", "filed": "2020-11-16"},
        {"end": "2020-10-03", "val": 34456000000, "accn": "0000100493-21-000009", "form": "10-K/A"}]}},
}}}
SPIRIT = "0001628280-25-009088"
SPIRIT_FACTS = {"facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": [
    {"start": "2024-01-01", "end": "2024-12-31", "val": -2139800000, "accn": SPIRIT, "form": "10-K", "filed": "2025-02-28"}]}}}}}


@pytest.mark.fast
@pytest.mark.parametrize("raw, number", [
    ("34741000000", "34741000000"), ("34,741", "34741"), ("$34,741", "34741"), ("(2,139.8)", "-2139.8"),
    ("-2139.8", "-2139.8"), ("\u22122,139.8", "-2139.8"), ("0.35", "0.35"),
])
def test_parse_value(raw, number):
    assert ground_truth.parse_value(raw).number == Decimal(number)


@pytest.mark.fast
@pytest.mark.parametrize("raw", ["abc", "", "12abc", "NaN", "inf"])
def test_parse_value_rejects_what_is_not_a_number(raw):
    with pytest.raises(ValueError, match="not a"):
        ground_truth.parse_value(raw)


@pytest.mark.fast
def test_printed_forms_cover_the_scales_a_statement_uses():
    assert [text for _, text in ground_truth.printed_forms(Decimal("34741000000"))] == ["34,741,000,000", "34,741,000", "34,741"]
    assert [text for _, text in ground_truth.printed_forms(Decimal("-2139800000"))] == ["2,139,800,000", "2,139,800", "2,139.8"]
    assert [text for _, text in ground_truth.printed_forms(Decimal("34741"))] == ["34,741"]  # never "34.741"
    assert [text for _, text in ground_truth.printed_forms(Decimal("0.35"))] == ["0.35"]


@pytest.mark.fast
def test_facts_are_limited_to_the_named_filing_and_matched_at_scale():
    facts = ground_truth.facts_for_accession(COMPANY_FACTS, ACCESSION)
    assert [(f["concept"], f["value"], f["period"]) for f in facts] == [("us-gaap:Assets", 34741000000, "at 2020-10-03")]

    exact = ground_truth.match_facts(ground_truth.parse_value("34741000000"), facts, None)
    assert [(h["concept"], h["scale"], h["sign_matches"]) for h in exact] == [("us-gaap:Assets", "as given", True)]
    millions = ground_truth.match_facts(ground_truth.parse_value("34,741"), facts, None)
    assert millions[0]["scale"] == "you gave it in millions"
    # the restated total belongs to the 10-K/A, so it is not found in the original
    assert ground_truth.match_facts(ground_truth.parse_value("34456000000"), facts, None) == []
    assert ground_truth.match_facts(ground_truth.parse_value("34,741"), facts, "Liabilities") == []


@pytest.mark.fast
def test_an_opposite_sign_is_reported_and_not_hidden():
    facts = ground_truth.facts_for_accession(SPIRIT_FACTS, SPIRIT)
    same = ground_truth.match_facts(ground_truth.parse_value("(2,139.8)"), facts, None)
    flipped = ground_truth.match_facts(ground_truth.parse_value("2,139.8"), facts, None)
    assert same[0]["sign_matches"] is True and same[0]["period"] == "2024-01-01 to 2024-12-31"
    assert flipped[0]["sign_matches"] is False


@pytest.mark.fast
def test_a_table_row_stays_on_one_line():
    html = (b"<html><head><title>x</title></head><body><p>Intro</p><table>"
            b"<tr><td><div>Total Assets</div></td><td><div>$</div></td><td><div>34,741</div></td><td><p>33,097</p></td></tr>"
            b"<tr><td>Goodwill</td><td>10,899</td></tr></table><p>After</p><script>34,741</script></body></html>")
    assert ground_truth.to_lines(html, "doc.htm") == ["Intro", "Total Assets | $ | 34,741 | 33,097", "Goodwill | 10,899", "After"]


@pytest.mark.fast
def test_a_number_is_not_matched_inside_a_longer_one():
    pattern = ground_truth.number_pattern("4,741")
    lines = ["Total | 34,741", "Other | 4,741.5", "Units 4,741,000", "Cash | (4,741) | 12", "Net 4,741."]
    hits = ground_truth.search_lines(lines, [("4,741", pattern)], None, 10)
    assert [h["line"] for h in hits] == [4, 5]
    assert hits[0]["printed_negative"] is True and hits[1]["printed_negative"] is False
    assert ground_truth.search_lines(lines, [("4,741", pattern)], "cash", 10)[0]["line"] == 4
    assert ground_truth.search_lines(lines, [("4,741", pattern)], "goodwill", 10) == []


@pytest.mark.fast
def test_bad_input_is_refused_before_any_request(capsys, monkeypatch):
    monkeypatch.setenv("EDGAR_IDENTITY", "Test User test@example.com")
    assert ground_truth.main(["not-an-accession", "1"]) == 2
    assert "is not an accession number" in capsys.readouterr().err
    assert ground_truth.main([ACCESSION]) == 2
    assert "at least one value" in capsys.readouterr().err
    assert ground_truth.main([ACCESSION, "abc"]) == 2
    assert "is not a number" in capsys.readouterr().err
    monkeypatch.delenv("EDGAR_IDENTITY")
    assert ground_truth.main([ACCESSION, "1"]) == 2
    assert "Set EDGAR_IDENTITY first" in capsys.readouterr().err
