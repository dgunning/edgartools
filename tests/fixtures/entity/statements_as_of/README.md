# Statements as of a filing date: Kraft Heinz fixture

`khc_income_companyfacts.json` is SEC's company facts for Kraft Heinz (CIK 1637459), fetched
2026-12-15 from `https://data.sec.gov/api/xbrl/companyfacts/CIK0001637459.json` (3.5 MB) and
trimmed. The trim keeps all `dei` facts and ten income-statement `us-gaap` concepts, each with
every fact SEC served, copied verbatim (no values edited).

The test asserts Q3 2018 `NetIncomeLoss` (period 2018-07-01 to 2018-09-29):

- $630M from the 10-Q filed 2018-11-02, accession 0001637459-18-000124 (first reported);
- $619M from the 10-K filed 2019-06-07, accession 0001637459-19-000049 (restated).

Rebuild:

```bash
curl -A "Your Name you@example.com" -o CIK0001637459.json \
  https://data.sec.gov/api/xbrl/companyfacts/CIK0001637459.json
python - <<'PY'
import json
d = json.load(open("CIK0001637459.json"))
us = d["facts"]["us-gaap"]
KEEP = ["NetIncomeLoss", "Revenues", "RevenueFromContractWithCustomerIncludingAssessedTax",
        "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "GrossProfit", "OperatingIncomeLoss",
        "IncomeTaxExpenseBenefit", "InterestExpense", "NetIncomeLossAttributableToNoncontrollingInterest"]
raw = {k: v for k, v in d.items() if k != "facts"}
raw["facts"] = {"dei": d["facts"].get("dei", {}), "us-gaap": {n: us[n] for n in KEEP if n in us}}
json.dump(raw, open("khc_income_companyfacts.json", "w"), indent=1)
PY
```
