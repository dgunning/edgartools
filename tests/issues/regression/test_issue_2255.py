"""Form 144 held every 10b5-1 plan to a 90-day cooling-off period.

Rule 10b5-1(c)(1)(ii)(B) asks 90 days of directors and officers and 30 days of
other persons, and only of plans adopted since 2023-02-27.

GitHub Issue: https://github.com/dgunning/edgartools/issues/2255
"""
from types import SimpleNamespace

import pytest

from edgar import Filing
from edgar.ownership.form144 import Form144

SAMPLE = """<?xml version="1.0"?>
<edgarSubmission xmlns="http://www.sec.gov/edgar/ownership" xmlns:com="http://www.sec.gov/edgar/common">
  <headerData><submissionType>144</submissionType><filerInfo>
    <filer><filerCredentials><cik>0000000001</cik><ccc>XXXXXXXX</ccc></filerCredentials></filer>
    <liveTestFlag>LIVE</liveTestFlag>
  </filerInfo></headerData>
  <formData>
    <issuerInfo>
      <issuerCik>0001651562</issuerCik><issuerName>Coursera, Inc.</issuerName>
      <issuerAddress><com:city>Mountain View</com:city></issuerAddress>
      <relationshipsToIssuer>{relationships}</relationshipsToIssuer>
    </issuerInfo>
    <securitiesInformation>
      <securitiesClassTitle>COMMON</securitiesClassTitle>
      <noOfUnitsSold>1646</noOfUnitsSold><aggregateMarketValue>19077.14</aggregateMarketValue>
      <noOfUnitsOutstanding>150719000</noOfUnitsOutstanding>
      <approxSaleDate>{sale}</approxSaleDate>
    </securitiesInformation>
    <noticeSignature>
      <noticeDate>{sale}</noticeDate>
      <planAdoptionDates><planAdoptionDate>{plan}</planAdoptionDate></planAdoptionDates>
    </noticeSignature>
  </formData>
</edgarSubmission>"""


def form144(plan, sale, *relationships):
    xml = SAMPLE.format(plan=plan, sale=sale, relationships="".join(
        f"<relationshipToIssuer>{r}</relationshipToIssuer>" for r in relationships))
    return Form144.from_filing(SimpleNamespace(form="144", filing_date="2023-05-15", xml=lambda: xml))


@pytest.mark.fast
def test_plan_adopted_before_the_rule_took_effect_has_no_cooling_off():
    # Dates and relationship as filed in 0001950047-23-000601 (Coursera, 2023-05-15)
    form = form144("02/24/2023", "05/15/2023", "Officer")
    assert form.days_since_plan_adoption == 80
    assert form.cooling_off_days_required is None
    assert form.cooling_off_compliant is None
    assert "COOLING_OFF_VIOLATION" not in form.anomaly_flags


@pytest.mark.fast
@pytest.mark.parametrize("relationships, sale, required, compliant", [
    (("Officer",), "05/29/2025", 90, False),            # 89 days
    (("Officer",), "05/30/2025", 90, True),             # 90 days
    (("Director", "10% Stockholder"), "05/29/2025", 90, False),
    (("10% Stockholder",), "03/30/2025", 30, False),    # 29 days
    (("10% Stockholder",), "03/31/2025", 30, True),     # 30 days
    # The relationship does not settle the period: only a verdict both periods share
    (("Affiliate",), "03/30/2025", None, False),        # 29 days
    (("Affiliate",), "03/31/2025", None, None),         # 30 days
    (("Affiliate",), "05/29/2025", None, None),         # 89 days
    (("Affiliate",), "05/30/2025", None, True),         # 90 days
    ((), "03/30/2025", None, False),
    ((), "05/29/2025", None, None),
    (("Former Officer", "Director"), "05/29/2025", 90, False),
    # Several relationships: a director or officer title wins, then an unclear one
    (("10% Stockholder", "Chief Executive Officer"), "05/29/2025", 90, False),
    (("Affiliate", "Senior Vice President"), "05/29/2025", 90, False),
    (("10% Stockholder", "Affiliate"), "05/29/2025", None, None),
    (("10% Stockholder", "Former Officer"), "05/29/2025", None, None),
])
def test_period_depends_on_the_relationship(relationships, sale, required, compliant):
    form = form144("03/01/2025", sale, *relationships)
    assert form.cooling_off_days_required == required
    assert form.cooling_off_compliant is compliant
    assert ("COOLING_OFF_VIOLATION" in form.anomaly_flags) is (compliant is False)


@pytest.mark.fast
@pytest.mark.parametrize("relationship, required", [
    # As filed on Form 144. The rule goes by role, and executives often give a title only
    ("Officer", 90),                                       # Coursera 0001950047-23-000601
    ("President and COO", 90),                             # Fox 0001628280-26-017438
    ("Chairman, CEO, President", 90),                      # Essent 0001968582-26-000856
    ("Chairman of the Board, CEO and President", 90),      # Genco 0001140361-26-006078
    ("Vice President", 90),                                # Avista 0001973379-26-000100
    ("Senior Vice President", 90),                         # Donegal 0001973379-26-000374
    ("SVP, CHRO", 90),                                     # Trex 0001973379-26-000366
    ("SVP", 90),                                           # Matson 0001968582-25-000395
    ("EVP Latin America", 90),                             # American Tower 0001969223-26-000235
    ("10% Stockholder", 30),                               # AppFolio 0001950047-26-010668
    ("Affiliate", None),                                   # Datadog 0001950047-26-000194
    ("FORMER OFFICER", None),                              # Uber 0001628280-26-026732
    ("Former Section 16 Officer", None),                   # C4 Therapeutics 0001193125-26-245847
    ("Former Chief Executive Officer and President", None),  # Avient 0001959173-26-007726
])
def test_relationships_as_filed(relationship, required):
    # The plan and sale dates are made up, 50 days apart: early for an officer, late enough for a holder
    form = form144("03/01/2025", "04/20/2025", relationship)
    assert form.cooling_off_days_required == required
    assert form.cooling_off_compliant is {90: False, 30: True, None: None}[required]


@pytest.mark.fast
@pytest.mark.parametrize("relationships", [("Officer",), ("10% Stockholder",), ("Affiliate",), ()])
def test_plan_older_than_the_rule_is_never_flagged(relationships):
    form = form144("02/20/2023", "03/02/2023", *relationships)    # 10 days
    assert form.cooling_off_compliant is None
    assert "COOLING_OFF_VIOLATION" not in form.anomaly_flags


@pytest.mark.fast
@pytest.mark.parametrize("plan, required", [("02/26/2023", None), ("02/27/2023", 90)])
def test_first_day_of_the_rule(plan, required):
    assert form144(plan, "05/01/2023", "Officer").cooling_off_days_required == required


@pytest.mark.fast
def test_no_plan_date():
    form = form144("01/01/1933", "05/15/2023", "Officer")
    assert form.cooling_off_days_required is None
    assert form.cooling_off_compliant is None


@pytest.mark.network
def test_coursera_filing():
    form = Filing(form="144", filing_date="2023-05-15", company="Coursera, Inc.", cik=1651562,
                  accession_no="0001950047-23-000601").obj()
    assert form.relationships == ["Officer"]
    assert form.notice_signature.plan_adoption_dates == ["02/24/2023"]
    assert form.days_since_plan_adoption == 80
    assert form.cooling_off_compliant is None
