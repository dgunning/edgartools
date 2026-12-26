# Lyft balance sheet facts

`lyft_balance_sheet_companyfacts.json` is SEC's company facts for Lyft (CIK 1759509), cut from the
response of 2026-10-23 already recorded in
`tests/cassettes/test_lyft_loss_window_with_a_profitable_quarter.yaml`. The trim keeps eight balance
sheet `us-gaap` concepts, and only their facts from 10-Ks and 10-K/As filed up to 2023, in SEC's
order and copied verbatim (no values edited).

The 10-K/A filed 2022-04-29 (accession 0001759509-22-000032) restated the year ended 2021-12-31 and
the quarter ended 2021-09-30. Both are tagged `fy` 2021 and `fp` FY:

| `end` | Assets | StockholdersEquity | filed in |
|---|---|---|---|
| 2021-09-30 | $4,824M | $1,456M | the 10-K/A only |
| 2021-12-31 (year end) | $4,774M | $1,394M | the 10-K of 2022-02-28 (0001759509-22-000016) |
| 2021-12-31 (year end) | $4,774M | $1,341M | the 10-K/A |

Rebuild, from the repository root:

```bash
python - <<'PY'
import json, yaml
CASSETTE = "tests/cassettes/test_lyft_loss_window_with_a_profitable_quarter.yaml"
KEEP = ["Assets", "CashAndCashEquivalentsAtCarryingValue", "Goodwill", "Liabilities",
        "LiabilitiesAndStockholdersEquity", "RetainedEarningsAccumulatedDeficit", "StockholdersEquity",
        "LongTermDebtCurrent"]
with open(CASSETTE, encoding="utf-8") as f:
    calls = yaml.load(f, Loader=yaml.CSafeLoader)["interactions"]
d = json.loads(next(c["response"]["body"]["string"] for c in calls if "companyfacts/CIK" in c["request"]["uri"]))
us = d["facts"]["us-gaap"]
raw = {k: v for k, v in d.items() if k != "facts"}
raw["facts"] = {"us-gaap": {name: {**us[name], "units": {
    unit: [f for f in facts if f["form"] in ("10-K", "10-K/A") and f["filed"] <= "2023-12-31"]
    for unit, facts in us[name]["units"].items()}} for name in KEEP}}
json.dump(raw, open("tests/fixtures/entity/lyft_balance_sheet/lyft_balance_sheet_companyfacts.json", "w"), indent=1)
PY
```
