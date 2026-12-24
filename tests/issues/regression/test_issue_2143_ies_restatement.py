"""Regression: a 10-K/A's restated net loss is read as restated, not as the original.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2143

Integrated Electrical Services (CIK 1048268) filed its FY2011 10-K as
0001193125-11-346104 with a net loss of (37,693) thousand. Its 10-K/A
(Amendment No. 1), 0001193125-12-143671, filed 2012-03-30, restates FY2011 to
(37,823) thousand and FY2010 from (32,147) to (31,155) thousand. Each filing's
own XBRL must carry its own figures, so a reader asking either filing gets the
figures it printed.

The XBRL instance, schema and linkbases for both filings are verbatim SEC files
in tests/fixtures/xbrl_gz/ies (gzipped, as described in its README), so this
test needs no network and no cassette.
"""
import gzip
from pathlib import Path

import pytest

from edgar.xbrl import XBRL

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "xbrl_gz" / "ies"


def _net_loss_by_year(tmp_path: Path, directory: str) -> dict:
    target = tmp_path / directory
    target.mkdir()
    for gz in (FIXTURES / directory).glob("*.gz"):
        (target / gz.name[: -len(".gz")]).write_bytes(gzip.decompress(gz.read_bytes()))
    xbrl = XBRL.from_directory(str(target))
    df = xbrl.statements.income_statement().to_dataframe()
    row = df[(df["concept"] == "us-gaap_NetIncomeLoss") & (df["label"] == "Net loss")].iloc[0]
    return {"FY2011": row["2011-09-30 (FY)"], "FY2010": row["2010-09-30 (FY)"]}


def test_original_10k_keeps_the_figures_it_printed(tmp_path):
    values = _net_loss_by_year(tmp_path, "10k_fy2011")
    assert values == {"FY2011": -37693000.0, "FY2010": -32147000.0}


def test_10ka_reads_the_restated_figures(tmp_path):
    values = _net_loss_by_year(tmp_path, "10ka_fy2011")
    assert values == {"FY2011": -37823000.0, "FY2010": -31155000.0}
