"""
Regression test: Prospectus497K.portfolio_turnover reported a new fund's 80% investment
policy as its portfolio turnover rate.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2291

Form N-1A Item 3 states the rate as "the Fund's portfolio turnover rate was __% of the
average value of its portfolio". A fund with no operating history states no rate. The
extractor took the first percentage anywhere after the words "portfolio turnover", so for
those funds it read the next section, usually "invests at least 80% of its net assets".

Offline: verbatim 497K documents in tests/fixtures/prospectus_497k. Each quoted sentence was
read from the document itself.
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from edgar.funds._497k_tables import extract_fund_metadata
from edgar.funds.prospectus497k import Prospectus497K
from tests.paths import REPO_ROOT

pytestmark = pytest.mark.fast

CORPUS = REPO_ROOT / "tests" / "fixtures" / "prospectus_497k"


def _prospectus(name):
    html = (CORPUS / f"{name}.html").read_text(encoding="utf-8", errors="replace")
    return Prospectus497K.from_filing(SimpleNamespace(html=lambda: html))


@pytest.mark.parametrize("name", [
    # AST Bond Portfolio 2028: "No portfolio turnover rate is presented for the Portfolio,
    # because it is new." (was 80)
    "2016q4-814679",
    # Columbia Research Enhanced Real Estate ETF, accession 0001193125-23-087381: "Because the Fund is newly organized,
    # portfolio turnover information is not available ..." (was 80)
    "2023q1-1551950",
    # Bitwise Bitcoin Option Income Strategy ETF: "Because the Fund has not yet commenced
    # operations, portfolio turnover information is unavailable at this time." (was 80)
    "2025q3-1928561",
    # Conestoga Mid Cap Fund: its Portfolio Turnover section states no rate (was 80)
    "2012q1-1175813",
    # Quantified Common Ground Fund: its Portfolio Turnover section states no rate (was 100)
    "2020q2-1556505",
])
def test_no_rate_is_reported_when_the_filing_states_none(name):
    prospectus = _prospectus(name)
    assert prospectus.portfolio_turnover is None
    assert "Portfolio Turnover" not in prospectus.to_context()


@pytest.mark.parametrize("name, rate", [
    ("2012q1-1493113", "72.32"),                 # Cushing MLP Premier Fund
    ("2016q4-3794", "44"),                       # AB High Yield Portfolio
    ("2020q2-880859", "116"),                    # Invesco fund, 497K filed 2020 Q2
    ("2025q3-766285", "21.50"),                  # Amana Participation Fund
    ("known-0000035341-25-000099", "19"),        # Fidelity Equity-Income Fund
    ("known-0001683863-25-002784", "81"),        # Vanguard California Long-Term Tax-Exempt
])
def test_a_stated_rate_is_still_read(name, rate):
    prospectus = _prospectus(name)
    assert prospectus.portfolio_turnover == Decimal(rate)
    assert f"Portfolio Turnover: {rate}%" in prospectus.to_context()


@pytest.mark.parametrize("text, rate", [
    ("During the most recent fiscal year, the portfolio turnover rate of T. Rowe Price Blue Chip "
     "Growth Fund, Inc. was 45.2% of the average value of its portfolio.", Decimal("45.2")),
    ("The Fund's portfolio turnover rate was 1,250% of the average value of its portfolio.", Decimal("1250")),
    ("The Fund's portfolio turnover rate for the fiscal year was 35%.", Decimal("35")),
    ("Portfolio Turnover Rate: 35%", Decimal("35")),
    # The wording of 0000088053-14-001323 and of 0000928816-17-002105
    ("Portfolio turnover rate for fiscal year 2014: 24%.", Decimal("24")),
    ("The fund's turnover rate in the most recent fiscal year was 19%.", Decimal("19")),
    ("The Fund's portfolio turnover rate was 0% of the average value of its portfolio.", Decimal("0")),
    ("A higher portfolio turnover may mean higher costs. The Fund invests at least 80% in bonds.", None),
    ("No portfolio turnover rate is presented because the Fund was organized in 2025 and invests "
     "at least 80% of its net assets in bonds.", None),
    ("A higher portfolio turnover may mean higher costs. The Fund pays a fee of 0.25% of its average "
     "daily net assets.", None),
    ("A portfolio turnover rate of 100% would occur if every security were replaced in a year.", None),
    ("A turnover rate of 100% would occur if every security were replaced in a year.", None),
])
def test_only_a_stated_rate_is_read(text, rate):
    # Invented sentences, for wordings the recorded documents do not use
    metadata = extract_fund_metadata(f"<html><body><p>{text}</p></body></html>")
    assert metadata["portfolio_turnover"] == rate


def test_a_rate_in_a_small_table_is_read():
    # As in 0000933691-25-000062, which has no sentence with the rate
    html = """<html><body>
    <p><b>Portfolio Turnover (% of average value of portfolio).</b></p>
    <p>A higher portfolio turnover rate may indicate higher transaction costs.</p>
    <table><tr><td>Period</td><td></td></tr><tr><td>1/1/2024 - 12/31/2024</td><td>24</td><td>%</td></tr></table>
    <p><b>Principal Investment Strategies.</b> The Fund invests at least 80% of its assets in stocks.</p>
    </body></html>"""
    assert extract_fund_metadata(html)["portfolio_turnover"] == Decimal("24")


def test_a_rate_in_a_table_for_a_share_class_is_read():
    # As in 0000933691-11-000164, whose table names the share class beside "Period"
    html = """<html><body>
    <p><b>Portfolio Turnover (% of average value of portfolio).</b></p>
    <p>A higher portfolio turnover may indicate higher transaction costs.</p>
    <table><tr><td>Period</td><td>Class A</td></tr><tr><td>1/1/2010 &#8211; 12/31/2010</td><td>160%</td></tr></table>
    <table><tr><td>Period</td><td>Class B</td></tr><tr><td>1/1/2010 &#8211; 12/31/2010</td><td>160%</td></tr></table>
    <p><b>Principal Investment Strategies.</b> The Fund invests at least 80% of its assets in sovereign debt.</p>
    </body></html>"""
    assert extract_fund_metadata(html)["portfolio_turnover"] == Decimal("160")


def test_the_rate_of_another_fund_is_not_read():
    # Like 0001445546-26-007718, a new fund that quotes the rate of SPY after its own section
    html = """<html><body>
    <p><b>Portfolio Turnover</b></p><p>The Fund has not yet commenced operations, so it has no portfolio
    turnover rate.</p>
    <p><b>Principal Investment Strategies</b></p><p>The Fund invests at least 80% of its assets in options on SPY.
    SPY's portfolio turnover rate was 3% of the average value of its portfolio.</p>
    </body></html>"""
    assert extract_fund_metadata(html)["portfolio_turnover"] is None


def test_a_rate_of_zero_is_shown_and_not_taken_for_missing():
    html = "<html><body><p>The Fund's portfolio turnover rate was 0% of the average value of its portfolio.</p></body></html>"
    prospectus = Prospectus497K.from_filing(SimpleNamespace(html=lambda: html))
    assert prospectus.portfolio_turnover == Decimal("0")
    assert "Portfolio Turnover: 0%" in prospectus.to_context()
