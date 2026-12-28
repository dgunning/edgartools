"""N-CSR returns with a common end date need distinct period labels.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2252
"""

from unittest.mock import Mock

import vcr

from edgar.funds.ncsr import _parse_annual_returns, _parse_annual_returns_undimensioned
from tests._offline_filings import offline_filing
from tests.paths import CASSETTES_DIR


def test_alger_return_periods():
    """Alger Capital Appreciation Portfolio Class S, year ended December 31, 2025."""
    with vcr.use_cassette(str(CASSETTES_DIR / "test_ncsr_annual.yaml"), record_mode="none"):
        report = offline_filing("0001133228-26-002293").obj()

    returns = report.performance_data()
    assert returns["period"].value_counts().to_dict() == {"1-Year": 7, "5-Year": 7, "10-Year": 7}
    class_s = returns[returns["class_name"] == "Class S"]
    assert class_s.set_index("period")["return_pct"].to_dict() == {
        "1-Year": 0.3251,
        "5-Year": 0.1604,
        "10-Year": 0.1786,
    }


def test_undimensioned_returns_use_complete_fiscal_years():
    facts = Mock()
    facts.query().by_concept().execute.return_value = [
        {"period_start": "2023-07-01", "period_end": "2024-06-30", "value": "0.15"},
        {"period_start": "2023-08-01", "period_end": "2024-06-30", "value": "0.12"},
        {"period_end": "2024-06-30", "value": "0.13"},
    ]
    returns = _parse_annual_returns_undimensioned(facts)
    assert [r.period_label for r in returns] == ["1-Year", "2024-06-30", "2024-06-30"]


def test_explicit_column_label_takes_precedence():
    facts = Mock()
    facts.query().by_concept().by_dimension().execute.return_value = [
        {
            "dim_oef_ColumnAxis": "Since Inception",
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
            "value": "0.15",
        }
    ]
    returns = _parse_annual_returns(facts, "ClassMember")
    assert [r.period_label for r in returns] == ["Since Inception"]
