"""Regression: point-in-time reads of a restated net loss name the filing that was known on the date.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2143

Integrated Electrical Services (CIK 1048268), FY2011 (period 2010-10-01 to 2011-09-30):

- 10-K filed 2011-12-20, accession 0001193125-11-346104, net loss (37,693) thousand;
- 10-K/A filed 2012-03-30, accession 0001193125-12-143671, restated to (37,823) thousand.

The economic period stays fixed; only the source changes with the as-of date. As known on
2012-03-29 the answer must cite the original 10-K only. As known on 2012-03-30 the amendment
is also known and must be among the rows, and the one filed latest carries the restated value.
The test does not pin whether `as_of` should collapse the two rows into one (open in the issue).

Offline: the fixture is SEC's company facts for CIK 1048268, trimmed to NetIncomeLoss,
copied verbatim (see tests/fixtures/entity/README.md).
"""

import json
from datetime import date
from pathlib import Path

import pytest

from edgar.entity.parser import EntityFactsParser

pytestmark = pytest.mark.fast

IES_COMPANY_FACTS = Path(__file__).resolve().parents[2] / "fixtures" / "entity" / "ies_netincome_companyfacts.json"
FY2011 = dict(period_start=date(2010, 10, 1), period_end=date(2011, 9, 30))


def _ies_facts():
    return EntityFactsParser.parse_company_facts(json.loads(IES_COMPANY_FACTS.read_text("utf-8")))


def _fy2011_rows(result):
    df = result.to_dataframe()
    rows = df[(df["period_start"] == FY2011["period_start"]) & (df["period_end"] == FY2011["period_end"])]
    return rows


def test_as_known_on_2012_03_29_cites_the_original_10k_only():
    ef = _ies_facts()
    rows = _fy2011_rows(ef.query().by_concept("NetIncomeLoss", exact=True).as_of(date(2012, 3, 29)))
    assert list(rows["accession"]) == ["0001193125-11-346104"]
    assert rows.iloc[0]["filing_date"] == date(2011, 12, 20)
    assert rows.iloc[0]["value"] == -37693000.0


def test_as_known_on_2012_03_30_includes_the_10ka_with_restated_value():
    ef = _ies_facts()
    rows = _fy2011_rows(ef.query().by_concept("NetIncomeLoss", exact=True).as_of(date(2012, 3, 30)))
    by_accession = {r["accession"]: r for _, r in rows.iterrows()}
    assert "0001193125-12-143671" in by_accession
    amendment = by_accession["0001193125-12-143671"]
    assert amendment["form_type"] == "10-K/A"
    assert amendment["filing_date"] == date(2012, 3, 30)
    assert amendment["value"] == -37823000.0
    # The caller's rule: the value filed latest on or before the date is the restated one.
    latest = rows.sort_values("filing_date").iloc[-1]
    assert latest["value"] == -37823000.0


def test_latest_filed_per_period_on_ies_company_facts_gives_one_restated_row():
    # Real company facts for IES (CIK 1048268), NetIncomeLoss only. The opt-in collapses
    # the 10-K and 10-K/A for FY2011 into one row carrying the restated value.
    ef = _ies_facts()
    rows = _fy2011_rows(
        ef.query().by_concept("NetIncomeLoss", exact=True).as_of(date(2012, 3, 30)).latest_filed_per_period()
    )
    assert len(rows) == 1
    assert rows.iloc[0]["accession"] == "0001193125-12-143671"
    assert rows.iloc[0]["value"] == -37823000.0


def test_latest_filed_per_period_before_amendment_keeps_original_on_ies_facts():
    ef = _ies_facts()
    rows = _fy2011_rows(
        ef.query().by_concept("NetIncomeLoss", exact=True).as_of(date(2012, 3, 29)).latest_filed_per_period()
    )
    assert list(rows["accession"]) == ["0001193125-11-346104"]
    assert rows.iloc[0]["value"] == -37693000.0
