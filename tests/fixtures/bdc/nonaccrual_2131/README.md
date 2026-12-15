# Non-accrual fixture (GH #2131)

Real fact rows and footnotes from one BDC filing. `tests/issues/regression/test_issue_2131.py` uses
them to check `extract_nonaccrual` without downloading the full XBRL.

| File | Filing | Period | Facts | Footnotes |
|---|---|---|---|---|
| `trin_10q_0001193125-26-333907.json` | Trinity Capital 10-Q, accession 0001193125-26-333907 | 2026-06-30 | 1,559 | 2 |

The rows were fetched from SEC on 2026-12-15 with `../nonaccrual_1959/extract.py`, which keeps the
facts a non-accrual footnote links to, the period's fair-value and cost schedule, and the
non-accrual concepts (`trin:NonAccrualCost`). See `../nonaccrual_1959/README.md` for the rules.

What to check it against: Trinity tags `trin:NonAccrualCost` = 41,000,000 at 2026-06-30. Its
footnote links six holdings at the period; two Nomad Health, Inc. secured loans (cost 500,000 and
11,401,000) and 3DEO, Inc.'s equipment financing (cost 1,826,000) have cost and principal facts
and no fair-value fact.
