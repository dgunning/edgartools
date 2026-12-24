"""
Regression test for GitHub Issue #2226.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2226

A caption that declares dollars in thousands and shares in millions was read as
millions, so dollar rows were scaled by a million. The caption must resolve to
thousands.

Real filing used as the source of the caption wording:
IAC/InterActiveCorp, Form 8-K Exhibit 99.1 (supplemental information, dated 2005),
accession number 0001104659-05-032034, CIK 891103. The table caption reads
"($ in thousands, shares in millions, rounding differences may exist)".
This asserts the scale of that caption wording only; it does not check a
financial value from the filing.
"""

from edgar.earnings import Scale


def test_real_filing_caption_scales_dollars_in_thousands():
    caption = "($ in thousands, shares in millions, rounding differences may exist)"
    assert Scale.detect(caption) == Scale.THOUSANDS
