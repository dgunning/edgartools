# Kraft Heinz balance sheet facts

`khc_balance_sheet_companyfacts.json` is SEC's company facts for Kraft Heinz (CIK 1637459), fetched
2026-12-24 from `https://data.sec.gov/api/xbrl/companyfacts/CIK0001637459.json` and trimmed. The
trim keeps six balance sheet `us-gaap` concepts, each with every fact SEC served, in SEC's order
and copied verbatim (no values edited).

The 10-K filed 2019-06-07 (accession 0001637459-19-000049) restated the 2018 quarters, so it
carries four balance sheets, all tagged `fy` 2018 and `fp` FY:

| `end` | Assets |
|---|---|
| 2018-03-31 | $120,583M |
| 2018-06-30 | $121,749M |
| 2018-09-29 | $119,575M |
| 2018-12-29 (year end) | $103,461M |

Rebuild:

```bash
curl -A "Your Name you@example.com" -o CIK0001637459.json \
  https://data.sec.gov/api/xbrl/companyfacts/CIK0001637459.json
python - <<'PY'
import json
d = json.load(open("CIK0001637459.json"))
KEEP = ["Assets", "Goodwill", "Liabilities", "LiabilitiesAndStockholdersEquity",
        "RetainedEarningsAccumulatedDeficit", "StockholdersEquity"]
us = d["facts"]["us-gaap"]
raw = {k: v for k, v in d.items() if k != "facts"}
raw["facts"] = {"us-gaap": {name: us[name] for name in KEEP}}
json.dump(raw, open("khc_balance_sheet_companyfacts.json", "w"), indent=1)
PY
```
