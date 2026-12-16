"""Regression: a 10-K/A's restated net loss is read as restated, not as the original.

Issue 2143 (dated restatement example). Integrated Electrical Services (CIK
1048268) filed its FY2011 10-K as 0001193125-11-346104 with a net loss of
(37,693) thousand. Its 10-K/A (Amendment No. 1), 0001193125-12-143671, filed
2012-03-30, restates FY2011 to (37,823) thousand and FY2010 from (32,147) to
(31,155) thousand. Each filing's own XBRL must carry its own figures, so a
reader asking either filing gets the figures it printed.
"""
import pytest

from edgar import get_by_accession_number

pytestmark = pytest.mark.fast

ORIGINAL_10K = "0001193125-11-346104"
AMENDED_10KA = "0001193125-12-143671"


def _net_loss_by_year(accession: str) -> dict:
    xbrl = get_by_accession_number(accession).xbrl()
    df = xbrl.statements.income_statement().to_dataframe()
    row = df[(df["concept"] == "us-gaap_NetIncomeLoss") & (df["label"] == "Net loss")].iloc[0]
    return {"FY2011": row["2011-09-30 (FY)"], "FY2010": row["2010-09-30 (FY)"]}


@pytest.mark.vcr
def test_original_10k_keeps_the_figures_it_printed():
    values = _net_loss_by_year(ORIGINAL_10K)
    assert values == {"FY2011": -37693000.0, "FY2010": -32147000.0}


@pytest.mark.vcr
def test_10ka_reads_the_restated_figures():
    values = _net_loss_by_year(AMENDED_10KA)
    assert values == {"FY2011": -37823000.0, "FY2010": -31155000.0}
