"""Statements read point-in-time by filing date: ``as_of`` / ``filed_by`` cutoffs.

Offline: facts are built in memory, no network. A period that a later filing
restated must show its first-reported value under a cutoff, and the restated one
without it.
"""
import json
from datetime import date
from pathlib import Path

import pytest

from edgar.entity.entity_facts import EntityFacts
from edgar.entity.models import FinancialFact
from edgar.entity.parser import EntityFactsParser

KHC_COMPANY_FACTS = (Path(__file__).resolve().parents[1] / "fixtures" / "entity"
                     / "statements_as_of" / "khc_income_companyfacts.json")

# Kraft Heinz FY2017 NetIncomeLoss as reported in the 10-K filed 2018-02-16 (0001637459-18-000015)
# and as restated in the 10-K filed 2019-06-07 (0001637459-19-000049).
ORIGINAL, RESTATED = 10_999_000_000.0, 10_941_000_000.0


def _fact(concept, value, *, filed, statement_type, start=None, end=date(2017, 12, 31),
          fy=2017, fp="FY", period_type="duration"):
    return FinancialFact(
        concept=concept, taxonomy="us-gaap", label=concept.split(":")[-1],
        value=value, numeric_value=value, unit="USD",
        period_start=start, period_end=end, period_type=period_type,
        fiscal_year=fy, fiscal_period=fp, filing_date=filed,
        form_type="10-K", accession="0000000000-00-000000", statement_type=statement_type,
    )


INCOME = ["Revenues", "CostOfRevenue", "GrossProfit", "OperatingIncomeLoss",
          "IncomeTaxExpenseBenefit", "NetIncomeLoss"]
CASH = ["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInInvestingActivities",
        "NetCashProvidedByUsedInFinancingActivities", "DepreciationDepletionAndAmortization",
        "ShareBasedCompensation", "PaymentsToAcquirePropertyPlantAndEquipment"]
BALANCE = ["Assets", "AssetsCurrent", "Liabilities", "LiabilitiesCurrent", "StockholdersEquity",
           "CashAndCashEquivalentsAtCarryingValue"]


def _facts():
    """FY2017 first reported in a 10-K filed Feb 2018, then restated by a 10-K/A filed Jun 2019.

    The restating filing is modelled as an amendment with the same fiscal-year label, the
    case where the statement builder keeps the later filing for a period. (SEC company facts
    usually label a later filing's comparatives with that filing's own fiscal year.)

    Both carry the same fiscal year, so a builder that takes each line from the latest filing
    shows the restated value unless the cutoff removes the amendment first.
    The first concept of each statement is the one the tests read; the others are
    there because the builder ignores a period with fewer than five facts.
    """
    facts = []
    for names, st, ptype, start in [
        (INCOME, "IncomeStatement", "duration", date(2017, 1, 1)),
        (CASH, "CashFlowStatement", "duration", date(2017, 1, 1)),
        (BALANCE, "BalanceSheet", "instant", None),
    ]:
        for i, name in enumerate(names):
            tracked = name in ("NetIncomeLoss", "NetCashProvidedByUsedInOperatingActivities", "Assets")
            for filed, form, value in [(date(2018, 2, 16), "10-K", ORIGINAL),
                                       (date(2019, 6, 7), "10-K/A", RESTATED)]:
                v = value if tracked else 10.0 + i
                f = _fact("us-gaap:" + name, v, filed=filed, statement_type=st,
                          start=start, period_type=ptype)
                f.form_type = form
                facts.append(f)
    return EntityFacts(cik=1, name="Test Co", facts=facts)


def _value(df, concept):
    row = df.loc[concept]
    col = [c for c in df.columns if str(c).startswith("FY")][0]
    return float(row[col])


@pytest.mark.parametrize("method,concept", [
    ("income_statement", "NetIncomeLoss"),
    ("cash_flow_statement", "NetCashProvidedByUsedInOperatingActivities"),
])
def test_statement_as_of_shows_value_as_first_reported(method, concept):
    ef = _facts()
    fn = getattr(ef, method)
    assert _value(fn(periods=1, as_dataframe=True), concept) == RESTATED  # unchanged default
    assert _value(fn(periods=1, as_dataframe=True, filed_by=date(2019, 5, 31)), concept) == ORIGINAL
    assert _value(fn(periods=1, as_dataframe=True, filed_by="2019-05-31"), concept) == ORIGINAL
    assert _value(fn(periods=1, as_dataframe=True, filed_by="2019-06-07"), concept) == RESTATED  # inclusive


def test_kraft_heinz_q3_2018_net_income_as_first_reported():
    """Kraft Heinz Q3 2018 net income: $630M as first reported in the 10-Q filed 2018-11-02
    (0001637459-18-000124), $619M as restated in the 10-K filed 2019-06-07 (0001637459-19-000049).

    Read from SEC company facts (trimmed, facts copied verbatim; see the fixture README).
    """
    facts = EntityFactsParser.parse_company_facts(json.loads(KHC_COMPANY_FACTS.read_text("utf-8")))
    restated = facts.income_statement(periods=40, period="quarterly", as_dataframe=True)
    assert restated.loc["NetIncomeLoss", "Q3 2018"] == 619_000_000
    first = facts.income_statement(periods=40, period="quarterly", as_dataframe=True, filed_by="2019-05-31")
    assert first.loc["NetIncomeLoss", "Q3 2018"] == 630_000_000


def test_balance_sheet_multi_period_filed_by():
    ef = _facts()
    assert _value(ef.balance_sheet(periods=1, as_dataframe=True), "Assets") == RESTATED
    assert _value(ef.balance_sheet(periods=1, as_dataframe=True, filed_by="2019-05-31"), "Assets") == ORIGINAL


def test_balance_sheet_as_of_keeps_snapshot_meaning():
    ef = _facts()
    df = ef.balance_sheet(as_of=date(2019, 5, 31), as_dataframe=True)
    assets = df[df["concept"] == "us-gaap:Assets"]
    assert list(assets["raw_value"]) == [ORIGINAL]


def test_cutoff_before_any_filing_is_empty_not_an_error():
    ef = _facts()
    df = ef.income_statement(periods=1, as_dataframe=True, filed_by="2017-01-01")
    assert len(df) == 0 or df.drop(columns=[c for c in df.columns if not str(c).startswith("FY")]).empty


def test_as_of_does_not_mutate_the_original_facts():
    ef = _facts()
    ef.income_statement(periods=1, as_dataframe=True, filed_by="2019-05-31")
    assert len(ef._facts) == 36
    assert _value(ef.income_statement(periods=1, as_dataframe=True), "NetIncomeLoss") == RESTATED


@pytest.mark.parametrize("bad", ["2019-13-45", "05/31/2019", "2019-Q2", "yesterday"])
def test_bad_date_raises_clear_error(bad):
    ef = _facts()
    with pytest.raises(ValueError, match="as_of|filed_by"):
        ef.income_statement(filed_by=bad)
    with pytest.raises(ValueError):
        ef.cash_flow_statement(filed_by=bad)
    with pytest.raises(ValueError):
        ef.balance_sheet(filed_by=bad)


# --- MCP tool ---------------------------------------------------------------

class _FakeCompany:
    name = "Test Co"
    cik = 1

    def get_facts(self):
        return _facts()


def test_mcp_build_financials_passes_cutoff():
    from edgar.ai.mcp.tools.company import _build_financials

    now = _build_financials(_FakeCompany(), 1, "annual")
    then = _build_financials(_FakeCompany(), 1, "annual", date(2019, 5, 31))
    assert "as_of" not in now
    assert then["as_of"] == "2019-05-31"
    for key in ("income_statement", "balance_sheet", "cash_flow"):
        assert "error" not in str(then[key])[:40]
    assert str(then["income_statement"]) != str(now["income_statement"])
    assert str(then["balance_sheet"]) != str(now["balance_sheet"])
    assert str(then["cash_flow"]) != str(now["cash_flow"])


def test_mcp_parse_as_of():
    from edgar.ai.mcp.tools.company import _parse_as_of

    assert _parse_as_of(None) is None
    assert _parse_as_of("2019-05-31") == date(2019, 5, 31)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        _parse_as_of("31/05/2019")


@pytest.mark.asyncio
async def test_mcp_edgar_company_bad_as_of_is_a_clear_error(monkeypatch):
    from edgar.ai.mcp.tools import company as company_tool

    def boom(_):
        raise AssertionError("must reject the date before any lookup")

    monkeypatch.setattr(company_tool, "resolve_company", boom)
    result = await company_tool.edgar_company(identifier="KHC", include=["financials"], as_of="not-a-date")
    assert result.success is False
    assert "YYYY-MM-DD" in result.error


@pytest.mark.asyncio
async def test_mcp_edgar_company_as_of_end_to_end(monkeypatch):
    from edgar.ai.mcp.tools import company as company_tool

    monkeypatch.setattr(company_tool, "resolve_company", lambda _: _FakeCompany())
    result = await company_tool.edgar_company(identifier="X", include=["financials"], periods=1, as_of="2019-05-31")
    assert result.success is True
    assert result.data["financials"]["as_of"] == "2019-05-31"


# --- Restated comparatives: a later 10-K replaces the same concept for the same period,
# line by line. Lines the later filing does not repeat keep their original values.
# (Maintainer's rule, dgunning/edgartools#2184.)

KHC_FY2017_OPERATING_INCOME_ORIGINAL = 6_773_000_000   # 10-K filed 2018-02-16
KHC_FY2017_OPERATING_INCOME_RESTATED = 6_057_000_000   # 10-K filed 2019-06-07, fy=2018


def _khc_income(**kwargs):
    facts = EntityFactsParser.parse_company_facts(json.loads(KHC_COMPANY_FACTS.read_text("utf-8")))
    return facts.income_statement(periods=10, as_dataframe=True, **kwargs)


def test_restated_fy2017_operating_income_is_original_before_the_restating_filing():
    df = _khc_income(filed_by="2019-06-06")
    assert df.loc["OperatingIncomeLoss", "FY 2017"] == KHC_FY2017_OPERATING_INCOME_ORIGINAL


def test_restated_fy2017_operating_income_replaces_original_once_restating_filing_is_known():
    df = _khc_income(filed_by="2019-06-08")
    assert df.loc["OperatingIncomeLoss", "FY 2017"] == KHC_FY2017_OPERATING_INCOME_RESTATED


def test_restated_fy2017_operating_income_is_latest_without_a_cutoff():
    df = _khc_income()
    assert df.loc["OperatingIncomeLoss", "FY 2017"] == KHC_FY2017_OPERATING_INCOME_RESTATED


def test_partial_comparative_replaces_only_the_lines_it_repeats():
    # Original 10-K (fy=2017) reports six income lines for the period ending 2017-12-30
    # (the 52/53-week year-end the SEC uses for this company). The 2019 filing restates
    # only OperatingIncomeLoss, labelled fy=2018 for the same period end.
    facts = []
    for i, name in enumerate(INCOME):
        facts.append(_fact("us-gaap:" + name, 10.0 + i, filed=date(2018, 2, 16),
                           statement_type="IncomeStatement", start=date(2017, 1, 1),
                           end=date(2017, 12, 30)))
    restated = _fact("us-gaap:OperatingIncomeLoss", 99.0, filed=date(2019, 6, 7),
                     statement_type="IncomeStatement", start=date(2017, 1, 1),
                     end=date(2017, 12, 30), fy=2018)
    facts.append(restated)
    ef = EntityFacts(cik=1, name="Test Co", facts=facts)
    df = ef.income_statement(periods=1, as_dataframe=True)
    col = [c for c in df.columns if str(c).startswith("FY")][0]
    assert df.loc["OperatingIncomeLoss", col] == 99.0        # the restated line
    assert df.loc["Revenues", col] == 10.0                    # not repeated: original kept
    assert df.loc["CostOfGoodsAndServicesSold", col] == 11.0  # not repeated: original kept
