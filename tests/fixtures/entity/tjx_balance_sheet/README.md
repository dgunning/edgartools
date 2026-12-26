# TJX balance sheet facts

`tjx_balance_sheet_companyfacts.json` is SEC's company facts for TJX (CIK 109198), fetched
2026-12-24 from `https://data.sec.gov/api/xbrl/companyfacts/CIK0000109198.json` and trimmed. The
trim keeps ten balance sheet `us-gaap` concepts, and only their facts from 10-Ks filed 2017 to
2021, in SEC's order and copied verbatim (no values edited).

The 10-K filed 2020-03-27 (accession 0000109198-20-000004) carries two balance sheets around the
year ended 2019-02-02, both tagged `fy` 2019 and `fp` FY:

| `end` | Assets | us-gaap balance sheet concepts in SEC's data |
|---|---|---|
| 2019-02-02 (year end) | $14,326M | 89 |
| 2019-02-03 (opening balances, with operating leases on the balance sheet) | $22,570M | 11 |

Rebuild:

```bash
curl -A "Your Name you@example.com" -o CIK0000109198.json \
  https://data.sec.gov/api/xbrl/companyfacts/CIK0000109198.json
python - <<'PY'
import json
d = json.load(open("CIK0000109198.json"))
KEEP = ["Assets", "AssetsCurrent", "CashAndCashEquivalentsAtCarryingValue",
        "InventoryNet", "LiabilitiesAndStockholdersEquity", "LiabilitiesCurrent",
        "OtherAssetsNoncurrent", "PropertyPlantAndEquipmentNet",
        "RetainedEarningsAccumulatedDeficit", "StockholdersEquity"]
us = d["facts"]["us-gaap"]
raw = {k: v for k, v in d.items() if k != "facts"}
raw["facts"] = {"us-gaap": {name: {**us[name], "units": {
    unit: [f for f in facts if f["form"] == "10-K" and "2017-01-01" <= f["filed"] <= "2021-12-31"]
    for unit, facts in us[name]["units"].items()}} for name in KEEP}}
json.dump(raw, open("tjx_balance_sheet_companyfacts.json", "w"), indent=1)
PY
```
