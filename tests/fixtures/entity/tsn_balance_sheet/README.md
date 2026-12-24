# Tyson balance sheet facts

`tsn_balance_sheet_companyfacts.json` is SEC's company facts for Tyson Foods (CIK 100493), fetched
2026-12-24 from `https://data.sec.gov/api/xbrl/companyfacts/CIK0000100493.json` and trimmed. The
trim keeps seven balance sheet `us-gaap` concepts, and only their facts from 10-Ks and 10-K/As filed
2017 to 2022, in SEC's order and copied verbatim (no values edited).

The 10-K/A filed 2021-02-11 (accession 0000100493-21-000009) restated the year ended 2020-10-03 and
also carries the quarters, all tagged `fy` 2020 and `fp` FY:

| `end` | Assets | filed in |
|---|---|---|
| 2019-12-28 | $33,564M | the 10-K/A only |
| 2020-03-28 | $33,657M | the 10-K/A only |
| 2020-06-27 | $34,323M | the 10-K/A only |
| 2020-10-03 (year end) | $34,741M | the 10-K of 2020-11-16 (0000100493-20-000132) |
| 2020-10-03 (year end) | $34,456M | the 10-K/A |

Rebuild:

```bash
curl -A "Your Name you@example.com" -o CIK0000100493.json \
  https://data.sec.gov/api/xbrl/companyfacts/CIK0000100493.json
python - <<'PY'
import json
d = json.load(open("CIK0000100493.json"))
KEEP = ["Assets", "AssetsCurrent", "Goodwill", "InventoryNet", "LiabilitiesAndStockholdersEquity",
        "RetainedEarningsAccumulatedDeficit", "StockholdersEquity"]
us = d["facts"]["us-gaap"]
raw = {k: v for k, v in d.items() if k != "facts"}
raw["facts"] = {"us-gaap": {name: {**us[name], "units": {
    unit: [f for f in facts if f["form"] in ("10-K", "10-K/A") and "2017-01-01" <= f["filed"] <= "2022-12-31"]
    for unit, facts in us[name]["units"].items()}} for name in KEEP}}
json.dump(raw, open("tsn_balance_sheet_companyfacts.json", "w"), indent=1)
PY
```
