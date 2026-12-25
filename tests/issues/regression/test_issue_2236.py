"""FactQuery.as_of accepts ISO filing dates without including later restatements.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2236
"""

import json
from datetime import date
from pathlib import Path

import pytest

from edgar.entity.parser import EntityFactsParser

pytestmark = pytest.mark.fast

KHC_FACTS = Path(__file__).resolve().parents[2] / "fixtures" / "entity" / "statements_as_of" / "khc_income_companyfacts.json"


@pytest.mark.parametrize("cutoff", ["2018-11-02", date(2018, 11, 2)])
def test_as_of_includes_original_filing_but_not_restatement(cutoff):
    facts = EntityFactsParser.parse_company_facts(json.loads(KHC_FACTS.read_text("utf-8")))
    assert facts is not None
    rows = facts.query().by_concept("OperatingIncomeLoss").as_of(cutoff).execute()

    # Kraft Heinz Q3 2018 operating income was later restated to $1,074 million.
    quarter = [f for f in rows if f.period_start == date(2018, 7, 1) and f.period_end == date(2018, 9, 29)]
    assert [(f.accession, f.numeric_value) for f in quarter] == [("0001637459-18-000124", 1_070_000_000)]


def test_as_of_rejects_non_iso_date_immediately():
    facts = EntityFactsParser.parse_company_facts(json.loads(KHC_FACTS.read_text("utf-8")))
    assert facts is not None
    query = facts.query()

    with pytest.raises(ValueError):
        query.as_of("11/02/2018")
