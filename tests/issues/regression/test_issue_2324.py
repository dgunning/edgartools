"""Regression test for Issue #2324: N-PORT derivatives table printed foreign-currency
notionals with a dollar sign and derivatives_data() had no notional_currency column.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2324

Offline: Templeton Emerging Markets Income Fund (TEI) NPORT-P for 2026-09-30
(accession 0002071691-26-028385), committed verbatim under
tests/fixtures/funds/nport/tei_2026-09/primary_doc.xml.gz.

Ground truth read directly from the XML:
- All 41 derivative notionals (35 forwards, 6 swaps) are in foreign currencies.
- Forward 109060: sells 1,625,826.53 USD and buys 20,900,000,000 UZS
  (unrealizedAppr 122,855.57 USD, curCd N/A).
- Forward (THB/USD): sells 180,887,000 THB and buys 5,540,947.45 USD.
- Swap 714738 (NDIRS): notionalAmt 130,500,000,000 COP
  (unrealizedAppr -2,173,281.55 USD, currencyConditional curCd="COP").
"""

import gzip
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from rich.console import Console

from edgar.funds.reports import FundReport

pytestmark = pytest.mark.fast

FIXTURE = Path(__file__).parents[2] / "fixtures" / "funds" / "nport" / "tei_2026-09" / "primary_doc.xml.gz"


def _render_table(table) -> str:
    console = Console(width=220)
    with console.capture() as capture:
        console.print(table)
    return capture.get()


@pytest.fixture(scope="module")
def tei():
    xml = gzip.decompress(FIXTURE.read_bytes()).decode("utf-8")
    return FundReport(**FundReport.parse_fund_xml(xml))


def test_tei_derivatives_data_keeps_currency_and_adds_notional_currency(tei):
    df = tei.derivatives_data()
    assert len(df) == 41

    # notional_currency sits next to notional_amount; existing currency column is unchanged
    notional_idx = df.columns.get_loc("notional_amount")
    assert df.columns[notional_idx + 1] == "notional_currency"

    forwards = df[df["derivative_type"] == "FWD"]
    swaps = df[df["derivative_type"] == "SWP"]
    assert len(forwards) == 35
    assert len(swaps) == 6

    # Holding currency stays N/A for all 35 forwards and keeps the swap currencies
    assert (forwards["currency"] == "N/A").all()
    assert swaps["currency"].value_counts().to_dict() == {"BRL": 4, "COP": 1, "MXN": 1}

    # Every derivative notional in TEI carries its real foreign currency
    assert df["notional_currency"].notna().all()
    assert "USD" not in set(df["notional_currency"])

    # Ground truth: Forward 109060 (bought 20,900,000,000 UZS for 1,625,826.53 USD)
    uzs_fwd = df[(df["derivative_type"] == "FWD") & (df["unrealized_pnl"] == Decimal("122855.57000000"))].iloc[0]
    assert uzs_fwd["notional_amount"] == Decimal("20900000000.00000000")
    assert uzs_fwd["notional_currency"] == "UZS"
    assert uzs_fwd["currency"] == "N/A"

    # Ground truth: Swap 714738 (130,500,000,000 COP)
    cop_swap = df[(df["derivative_type"] == "SWP") & (df["unrealized_pnl"] == Decimal("-2173281.55000000"))].iloc[0]
    assert cop_swap["notional_amount"] == Decimal("130500000000.00000000")
    assert cop_swap["notional_currency"] == "COP"
    assert cop_swap["currency"] == "COP"


def test_tei_derivatives_table_prints_real_currency_not_dollars(tei):
    rendered = _render_table(tei.derivatives_table)

    assert "UZS 20,900,000,000" in rendered
    assert "COP 130,500,000,000" in rendered
    assert "THB 180,887,000" in rendered
    assert "$20,900,000,000" not in rendered
    assert "$130,500,000,000" not in rendered

    # investment_data() also exposes notional_currency beside notional_amount
    inv_df = tei.investment_data()
    assert inv_df.columns.get_loc("notional_currency") == inv_df.columns.get_loc("notional_amount") + 1
    uzs_row = inv_df[(inv_df["derivative_type"] == "FWD") & (inv_df["value_usd"] == Decimal("122855.57000000"))].iloc[0]
    assert uzs_row["notional_amount"] == Decimal("20900000000.00000000")
    assert uzs_row["notional_currency"] == "UZS"


def test_forward_notional_currency_follows_larger_leg_in_each_direction():
    """Covers purchased-leg larger, sold-leg larger, EUR/USD where USD leg is larger,
    swaption nested swap, option without notional, and missing currency."""
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<edgarSubmission xmlns="http://www.sec.gov/edgar/nport">
  <headerData>
    <submissionType>NPORT-P</submissionType>
    <filerInfo>
      <issuerCredentials>
        <cik>0000000001</cik>
        <ccc>TEST</ccc>
      </issuerCredentials>
      <seriesClassInfo>
        <seriesId>S000000001</seriesId>
      </seriesClassInfo>
    </filerInfo>
  </headerData>
  <formData>
    <genInfo>
      <repPdDate>2026-09-30</repPdDate>
      <repPdEnd>2026-09-30</repPdEnd>
      <regName>Test Trust</regName>
      <regCik>0000000001</regCik>
      <regFileNumber>811-00001</regFileNumber>
      <regStreet1>100 Main St</regStreet1>
      <seriesName>Test Fund</seriesName>
      <seriesId>S000000001</seriesId>
    </genInfo>
    <fundInfo>
      <totAssets>1000000</totAssets>
      <totLiabs>100000</totLiabs>
      <netAssets>900000</netAssets>
      <assetsAttrMiscSec>0</assetsAttrMiscSec>
      <assetsInvested>900000</assetsInvested>
      <amtPayOneYrBanksBorr>0</amtPayOneYrBanksBorr>
      <amtPayOneYrCtrldComp>0</amtPayOneYrCtrldComp>
      <amtPayOneYrOthAffil>0</amtPayOneYrOthAffil>
      <amtPayOneYrOther>0</amtPayOneYrOther>
      <isNonCashCollateral>N</isNonCashCollateral>
      <returnInfo>
        <monthlyTotReturns>
          <monthlyTotReturn rtn1="0.01" rtn2="0.02" rtn3="0.03" classId="C000000001"/>
        </monthlyTotReturns>
        <othMon1 flow="salesFlow" val="0"/>
        <othMon2 flow="salesFlow" val="0"/>
        <othMon3 flow="salesFlow" val="0"/>
      </returnInfo>
      <mon1Flow sales="0" reinvest="0" redemp="0"/>
      <mon2Flow sales="0" reinvest="0" redemp="0"/>
      <mon3Flow sales="0" reinvest="0" redemp="0"/>
    </fundInfo>
    <invstOrSecs>
      <invstOrSec>
        <name>Forward Purchased EUR Larger</name>
        <lei>N/A</lei>
        <title>EUR/USD Forward</title>
        <cusip>N/A</cusip>
        <identifiers><ticker value="FWD1"/></identifiers>
        <balance>1</balance>
        <units>NC</units>
        <curCd>N/A</curCd>
        <valUSD>1000</valUSD>
        <assetCat>DFE</assetCat>
        <invCountry>US</invCountry>
        <isRestrictedSec>N</isRestrictedSec>
        <fairValLevel>2</fairValLevel>
        <derivativeInfo>
          <fwdDeriv derivCat="FWD">
            <amtCurSold>1000000</amtCurSold>
            <curSold>USD</curSold>
            <amtCurPur>1200000</amtCurPur>
            <curPur>EUR</curPur>
            <unrealizedAppr>1000</unrealizedAppr>
          </fwdDeriv>
        </derivativeInfo>
      </invstOrSec>
      <invstOrSec>
        <name>Forward Sold EUR Larger</name>
        <lei>N/A</lei>
        <title>EUR/USD Forward</title>
        <cusip>N/A</cusip>
        <identifiers><ticker value="FWD2"/></identifiers>
        <balance>1</balance>
        <units>NC</units>
        <curCd>N/A</curCd>
        <valUSD>2000</valUSD>
        <assetCat>DFE</assetCat>
        <invCountry>US</invCountry>
        <isRestrictedSec>N</isRestrictedSec>
        <fairValLevel>2</fairValLevel>
        <derivativeInfo>
          <fwdDeriv derivCat="FWD">
            <amtCurSold>1200000</amtCurSold>
            <curSold>EUR</curSold>
            <amtCurPur>1000000</amtCurPur>
            <curPur>USD</curPur>
            <unrealizedAppr>2000</unrealizedAppr>
          </fwdDeriv>
        </derivativeInfo>
      </invstOrSec>
      <invstOrSec>
        <name>Forward Purchased USD Larger</name>
        <lei>N/A</lei>
        <title>EUR/USD Forward</title>
        <cusip>N/A</cusip>
        <identifiers><ticker value="FWD3"/></identifiers>
        <balance>1</balance>
        <units>NC</units>
        <curCd>N/A</curCd>
        <valUSD>3000</valUSD>
        <assetCat>DFE</assetCat>
        <invCountry>US</invCountry>
        <isRestrictedSec>N</isRestrictedSec>
        <fairValLevel>2</fairValLevel>
        <derivativeInfo>
          <fwdDeriv derivCat="FWD">
            <amtCurSold>1000000</amtCurSold>
            <curSold>EUR</curSold>
            <amtCurPur>1150000</amtCurPur>
            <curPur>USD</curPur>
            <unrealizedAppr>3000</unrealizedAppr>
          </fwdDeriv>
        </derivativeInfo>
      </invstOrSec>
      <invstOrSec>
        <name>Forward Sold USD Larger</name>
        <lei>N/A</lei>
        <title>EUR/USD Forward</title>
        <cusip>N/A</cusip>
        <identifiers><ticker value="FWD4"/></identifiers>
        <balance>1</balance>
        <units>NC</units>
        <curCd>N/A</curCd>
        <valUSD>4000</valUSD>
        <assetCat>DFE</assetCat>
        <invCountry>US</invCountry>
        <isRestrictedSec>N</isRestrictedSec>
        <fairValLevel>2</fairValLevel>
        <derivativeInfo>
          <fwdDeriv derivCat="FWD">
            <amtCurSold>1150000</amtCurSold>
            <curSold>USD</curSold>
            <amtCurPur>1000000</amtCurPur>
            <curPur>EUR</curPur>
            <unrealizedAppr>4000</unrealizedAppr>
          </fwdDeriv>
        </derivativeInfo>
      </invstOrSec>
      <invstOrSec>
        <name>Swap Missing Currency</name>
        <lei>N/A</lei>
        <title>Rate Swap</title>
        <cusip>N/A</cusip>
        <identifiers><ticker value="SWP1"/></identifiers>
        <balance>500000</balance>
        <units>PA</units>
        <curCd>N/A</curCd>
        <valUSD>500</valUSD>
        <assetCat>DIR</assetCat>
        <invCountry>US</invCountry>
        <isRestrictedSec>N</isRestrictedSec>
        <fairValLevel>2</fairValLevel>
        <derivativeInfo>
          <swapDeriv derivCat="SWP">
            <notionalAmt>500000</notionalAmt>
            <curCd>N/A</curCd>
            <unrealizedAppr>500</unrealizedAppr>
          </swapDeriv>
        </derivativeInfo>
      </invstOrSec>
      <invstOrSec>
        <name>Swaption JPY Nested Swap</name>
        <lei>N/A</lei>
        <title>JPY Swaption</title>
        <cusip>N/A</cusip>
        <identifiers><ticker value="SWO1"/></identifiers>
        <balance>1</balance>
        <units>NC</units>
        <curCd>N/A</curCd>
        <valUSD>600</valUSD>
        <assetCat>DIR</assetCat>
        <invCountry>US</invCountry>
        <isRestrictedSec>N</isRestrictedSec>
        <fairValLevel>2</fairValLevel>
        <derivativeInfo>
          <optionSwaptionWarrantDeriv derivCat="SWO">
            <descRefInstrmnt>
              <nestedDerivInfo>
                <swapDeriv derivCat="SWP">
                  <notionalAmt>50000000</notionalAmt>
                  <curCd>JPY</curCd>
                </swapDeriv>
              </nestedDerivInfo>
            </descRefInstrmnt>
            <unrealizedAppr>600</unrealizedAppr>
          </optionSwaptionWarrantDeriv>
        </derivativeInfo>
      </invstOrSec>
      <invstOrSec>
        <name>Equity Option Without Notional</name>
        <lei>N/A</lei>
        <title>Call Option</title>
        <cusip>N/A</cusip>
        <identifiers><ticker value="OPT1"/></identifiers>
        <balance>100</balance>
        <units>NS</units>
        <curCd>USD</curCd>
        <valUSD>700</valUSD>
        <assetCat>EC</assetCat>
        <invCountry>US</invCountry>
        <isRestrictedSec>N</isRestrictedSec>
        <fairValLevel>2</fairValLevel>
        <derivativeInfo>
          <optionSwaptionWarrantDeriv derivCat="OPT">
            <putOrCall>Call</putOrCall>
            <writtenOrPur>Purchased</writtenOrPur>
            <shareNo>100</shareNo>
            <exercisePrice>50</exercisePrice>
            <exercisePriceCurCd>USD</exercisePriceCurCd>
            <unrealizedAppr>700</unrealizedAppr>
          </optionSwaptionWarrantDeriv>
        </derivativeInfo>
      </invstOrSec>
    </invstOrSecs>
  </formData>
</edgarSubmission>"""

    report = FundReport(**FundReport.parse_fund_xml(xml))
    df = report.derivatives_data().set_index("name")

    assert df.loc["Forward Purchased EUR Larger", "notional_amount"] == Decimal("1200000")
    assert df.loc["Forward Purchased EUR Larger", "notional_currency"] == "EUR"
    assert df.loc["Forward Purchased EUR Larger", "currency"] == "N/A"

    assert df.loc["Forward Sold EUR Larger", "notional_amount"] == Decimal("1200000")
    assert df.loc["Forward Sold EUR Larger", "notional_currency"] == "EUR"
    assert df.loc["Forward Sold EUR Larger", "currency"] == "N/A"

    assert df.loc["Forward Purchased USD Larger", "notional_amount"] == Decimal("1150000")
    assert df.loc["Forward Purchased USD Larger", "notional_currency"] == "USD"
    assert df.loc["Forward Purchased USD Larger", "currency"] == "N/A"

    assert df.loc["Forward Sold USD Larger", "notional_amount"] == Decimal("1150000")
    assert df.loc["Forward Sold USD Larger", "notional_currency"] == "USD"
    assert df.loc["Forward Sold USD Larger", "currency"] == "N/A"

    assert df.loc["Swap Missing Currency", "notional_amount"] == Decimal("500000")
    assert pd.isna(df.loc["Swap Missing Currency", "notional_currency"])

    assert df.loc["Swaption JPY Nested Swap", "notional_amount"] == Decimal("50000000")
    assert df.loc["Swaption JPY Nested Swap", "notional_currency"] == "JPY"

    assert pd.isna(df.loc["Equity Option Without Notional", "notional_amount"])
    assert pd.isna(df.loc["Equity Option Without Notional", "notional_currency"])

    rendered = _render_table(report.derivatives_table)
    assert "EUR 1,200,000" in rendered
    assert "$1,150,000" in rendered
    assert "JPY 50,000,000" in rendered
    assert "500,000" in rendered
    assert "$500,000" not in rendered
