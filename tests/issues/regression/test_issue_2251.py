"""Fund shareholder reports (N-CSR) printed decimal fractions with a percent sign.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2251

Expense ratios, returns and portfolio turnover are stored as decimal fractions, so
0.0094 means 0.94%. ``to_context()`` and the printed report added "%" without
multiplying by 100. The Alger Portfolios N-CSR filed 2026-02-26 (0001133228-26-002293)
states, for Alger Capital Appreciation Portfolio Class I-2:

    portfolio turnover  75.67%   printed as 0.8% and 0.7567%
    expense ratio        0.94%   printed as 0.01%
    one-year return     32.87%   printed as 0.3287 under "Return %"

The stored values are documented as fractions and do not change.
"""
import pytest
import vcr

from tests._offline_filings import offline_filing
from tests.paths import CASSETTES_DIR

ncsr_vcr = vcr.VCR(
    cassette_library_dir=str(CASSETTES_DIR),
    record_mode="none",
    match_on=["method", "scheme", "host", "port", "path", "query"],
    decode_compressed_response=True,
)


@pytest.fixture(scope="module")
def alger():
    with ncsr_vcr.use_cassette("test_ncsr_annual.yaml"):
        return offline_filing("0001133228-26-002293").obj()


def test_to_context_prints_the_filed_percentages(alger):
    lines = alger.to_context('full').splitlines()

    assert "Portfolio Turnover: 75.7%" in lines
    # The filing's seven classes, in the order edgartools lists them
    assert [line.split("ER: ")[1] for line in lines if "ER: " in line] == [
        "0.94%", "0.81%", "0.90%", "0.76%", "1.19%", "0.97%", "0.94%",
    ]


def test_printed_report_shows_the_filed_percentages(alger):
    text = repr(alger)

    assert "75.67%" in text  # portfolio turnover
    assert "1.19%" in text   # Class S expense ratio
    assert "32.87%" in text  # Class I-2 one-year return
    assert "-4.93%" in text  # a negative five-year return


def test_stored_values_stay_decimal_fractions(alger):
    alger.to_context('full')
    repr(alger)

    assert float(alger.portfolio_turnover) == 0.7567
    assert alger.expense_data()["expense_ratio_pct"].max() == 0.0119
    assert alger.performance_data()["return_pct"].max() == 0.3287
