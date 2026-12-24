"""A breakdown error only suggests views that `by=` accepts.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2154

`breakdown(by="geography")` on Accenture's FY2026 10-K (0001467373-26-000049) said facts exist on
us-gaap:EquitySecuritiesByIndustryAxis, and `by=` then rejected that name. The axis is now
by="industry", and axes a breakdown does not cover are no longer suggested.

The filings are verbatim SEC files under tests/fixtures/xbrl_gz (see its README).
"""
import gzip
import re
from pathlib import Path

import pytest

from edgar.exceptions import SegmentDataNotFoundError, ValidationError
from edgar.financials import Financials
from edgar.xbrl import XBRL

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parents[2] / "fixtures" / "xbrl_gz"


def _financials(directory, dest):
    for gz in (FIXTURES / directory).glob("*.gz"):
        (dest / gz.name[:-3]).write_bytes(gzip.decompress(gz.read_bytes()))
    return Financials(XBRL.from_directory(dest))


@pytest.fixture(scope="module")
def acn(tmp_path_factory):
    return _financials("acn/10k_2026", tmp_path_factory.mktemp("acn"))


@pytest.fixture(scope="module")
def unh(tmp_path_factory):
    return _financials("unh/10k_2025", tmp_path_factory.mktemp("unh"))


def test_every_suggested_view_works(acn):
    with pytest.raises(SegmentDataNotFoundError) as err:
        acn.breakdown("Revenue", by="geography")
    assert err.value.suggestions == ["Revenue facts exist for by='segment' and by='product' and by='industry'"]
    for by in re.findall(r"by='(\w+)'", err.value.suggestions[0]):
        assert acn.breakdown("Revenue", by=by).total("FY2026") == 74_183_445_000


def test_uncovered_axes_are_not_suggested(unh):
    """UNH also tags revenue by major customer and by consolidated entity, which `by=` does not
    take, and by product without a consolidated total, which fails too."""
    with pytest.raises(SegmentDataNotFoundError):
        unh.breakdown("Revenue", by="product")
    with pytest.raises(SegmentDataNotFoundError, match="industry axis") as err:
        unh.breakdown("Revenue", by="industry")
    assert err.value.suggestions == ["Revenue facts exist for by='segment'"]
    assert "srt:ConsolidatedEntitiesAxis" in err.value.views     # still listed as a fact about the filing


def test_statement_line_keeps_the_suggestion(unh):
    with pytest.raises(SegmentDataNotFoundError) as err:
        unh.income_statement()["Total revenues"].breakdown("industry")
    assert err.value.suggestions == ["us-gaap:Revenues facts exist for by='segment'"]


def test_unknown_axis_names_what_is_accepted(acn):
    with pytest.raises(ValidationError, match="'segment', 'geography', 'product' or 'industry'") as err:
        acn.breakdown("Revenue", by="industy")
    assert err.value.suggestions[0] == "industry"


def test_views_name_the_industry_axis(acn):
    assert "industry" in acn.segments().views


def test_segments_suggestions_name_the_call_that_takes_by(acn):
    """`segments()` takes no `by=`, so its errors suggest the `breakdown` call to run."""
    from edgar.xbrl.segments.axes import SEGMENT_AXIS
    from edgar.xbrl.segments.discovery import suggest_views

    xbrl = acn.xb
    frame = xbrl.facts.query().with_dimensions().to_dataframe()
    suggestions = suggest_views(xbrl, frame, "Revenue", SEGMENT_AXIS, call="Financials.breakdown")
    assert suggestions == ["Financials.breakdown('Revenue', by='product')",
                           "Financials.breakdown('Revenue', by='industry')"]
    for suggestion in suggestions:
        by = re.search(r"by='(\w+)'", suggestion).group(1)
        assert acn.breakdown("Revenue", by=by).total("FY2026") == 74_183_445_000


def test_empty_by_names_the_choices_once(acn):
    with pytest.raises(ValidationError) as err:
        acn.breakdown("Revenue", by="")
    assert err.value.args[0] == "by must be an axis alias: by='segment', 'geography', 'product' or 'industry'."
