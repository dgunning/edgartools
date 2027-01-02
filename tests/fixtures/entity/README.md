# Entity fixtures

## `ies_netincome_companyfacts.json`

SEC's company facts for IES Holdings, Inc. (CIK 1048268), trimmed to `dei` and
`us-gaap.NetIncomeLoss` (259 facts). Every kept fact is copied verbatim from SEC's response.
Used by `tests/issues/regression/test_issue_2143_ies_as_of.py`.

The test asserts FY2011 `NetIncomeLoss` (period 2010-10-01 to 2011-09-30):

- $(37,693)K from the 10-K filed 2011-12-20, accession 0001193125-11-346104;
- $(37,823)K from the 10-K/A filed 2012-03-30, accession 0001193125-12-143671 (restated).

Rebuild (the output is byte-identical to the committed file, checked on 2026-12-18):

```bash
curl -A "Your Name you@example.com" -o CIK0001048268.json \
  https://data.sec.gov/api/xbrl/companyfacts/CIK0001048268.json
python3 - <<'PY'
import json
d = json.load(open("CIK0001048268.json"))
us = d["facts"]["us-gaap"]
raw = {k: v for k, v in d.items() if k != "facts"}
raw["facts"] = {"dei": d["facts"].get("dei", {}), "us-gaap": {"NetIncomeLoss": us["NetIncomeLoss"]}}
json.dump(raw, open("ies_netincome_companyfacts.json", "w"), indent=1)
PY
```

## `akam_ttm_revenue_companyfacts.json`, `nee_ttm_revenue_companyfacts.json`

SEC's company facts for Akamai (CIK 1086222) and NextEra Energy (CIK 753308), downloaded 2027-01-01 and trimmed to
their revenue concepts. Every kept fact is copied verbatim from SEC's response.
Used by `tests/issues/regression/test_issue_2326.py`.

- Akamai: `Revenues` (last used 2018-03-31) and `RevenueFromContractWithCustomerIncludingAssessedTax`.
- NextEra: `Revenues` (last used 2013-09-30), `RegulatedAndUnregulatedOperatingRevenue` and
  `RevenueFromContractWithCustomerIncludingAssessedTax`.

Other fixtures in this directory have their own provenance; see `statements_as_of/README.md`
for the Kraft Heinz company facts.
