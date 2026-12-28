"""Link-only predecessors: known, but never merged into the successor's history.

PBT Land & Minerals (CIK 2142855) took the PBT ticker from Permian Basin Royalty Trust
(CIK 319654) on 2026-12-01. The trust's 8-K 0001193125-26-484423, Item 2.01, says the trust
terminated that day and each unit became one Class A share; PBT's 8-K12B is
0001213900-26-125234. The same deal added Blackbeard's assets, so it is not a continuation.
"""
import pytest

from edgar import Company
from edgar.entity import PredecessorHistoryWarning, entity_facts
from edgar.reference.data.common import read_csv_from_package
from edgar.reference.successors import (
    Predecessor,
    _get_link_only_lookup,
    _get_predecessor_lookup,
    get_link_only_predecessors,
    get_predecessor,
    get_predecessor_chain,
    get_successor,
)

PBT = 2142855
PERMIAN_BASIN_TRUST = 319654
XOM_HOLDINGS = 2115436
EXXON_MOBIL = 34088


@pytest.mark.fast
def test_pbt_links_to_the_trust():
    trust = Predecessor(PERMIAN_BASIN_TRUST, "2026-12-01", "0001213900-26-125234")
    assert get_link_only_predecessors(PBT) == [trust]
    assert get_link_only_predecessors("0002142855") == [trust]


@pytest.mark.fast
@pytest.mark.parametrize("cik", [XOM_HOLDINGS, PERMIAN_BASIN_TRUST, "not-a-cik"])
def test_other_companies_have_no_link_only_predecessor(cik):
    assert get_link_only_predecessors(cik) == []


@pytest.mark.fast
def test_every_reader_that_merges_ignores_the_link():
    assert get_predecessor(PBT) is None
    assert get_predecessor_chain(PBT) == []
    assert get_successor(PERMIAN_BASIN_TRUST) is None
    assert Company(PBT).predecessor is None
    assert Company(PERMIAN_BASIN_TRUST).successor is None


@pytest.mark.fast
def test_facts_merge_a_continuation_but_not_a_link(monkeypatch):
    def facts(cik, end, value):
        row = {"end": end, "val": value, "accn": "0", "fy": 2025, "fp": "FY", "form": "10-K", "filed": end}
        return {"cik": cik, "entityName": str(cik),
                "facts": {"us-gaap": {"Assets": {"label": "Assets", "units": {"USD": [row]}}}}}

    loaded = []

    def load(cik):
        loaded.append(cik)
        return facts(cik, "2025-12-31", 100)

    monkeypatch.setattr(entity_facts, "_load_company_facts_json", load)

    pbt = facts(PBT, "2026-12-31", 200)
    assert entity_facts._with_predecessor_facts(PBT, pbt) is pbt
    assert loaded == []

    xom = entity_facts._with_predecessor_facts(XOM_HOLDINGS, facts(XOM_HOLDINGS, "2026-12-31", 200))
    assert loaded == [EXXON_MOBIL]
    assert sorted(r["val"] for r in xom["facts"]["us-gaap"]["Assets"]["units"]["USD"]) == [100, 200]


@pytest.mark.fast
def test_get_financials_names_the_earlier_registrant(monkeypatch):
    monkeypatch.setattr(Company, "latest_tenk", property(lambda self: None))
    monkeypatch.setattr(Company, "name", property(lambda self: f"Company {self.cik}"))

    class NoFilings:
        def latest(self):
            return None

    monkeypatch.setattr(Company, "get_filings", lambda self, **kwargs: NoFilings())
    with pytest.warns(PredecessorHistoryWarning,
                      match=r"took over from CIK 319654 \(until 2026-12-01\).*not merged.*Company\(319654\)"):
        assert Company(PBT).get_financials() is None


@pytest.mark.fast
def test_the_two_files_do_not_overlap():
    rows = read_csv_from_package("link_only_predecessors.csv", dtype=str)
    assert set(rows["status"]) == {"link-only"}
    assert not _get_link_only_lookup().keys() & _get_predecessor_lookup().keys()


@pytest.mark.network
def test_pbt_filings_leave_out_the_trusts():
    # The trust's 10-Q for Q3 2026, filed 2026-11-09, before the succession
    trust_10q = "0001193125-26-453311"
    assert len(Company(PERMIAN_BASIN_TRUST).get_filings(accession_number=trust_10q)) == 1
    filings = Company(PBT).get_filings()
    accessions = filings.data["accession_number"].to_pylist()
    assert "0001213900-26-125234" in accessions
    assert trust_10q not in accessions
