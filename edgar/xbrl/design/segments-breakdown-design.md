# Segment and Breakdown Engine — Design

Status: proposed (2026-12-02). Motivation: GitHub Discussions #675 and #630 — users can reach
segment facts today only through `FactQuery` and come back with a flat, fragile list.

## 1. Goal

Answer "how much does this company make from each part of its business, and where?" from one
filing's XBRL, as a hierarchy that reconciles to the consolidated statement, without the user
knowing what an axis, member or context is.

Non-goals for the first release:

- Cross-company comparability. Segments are filer-defined and are shown as reported.
- Multi-filing history. Segment reorganizations recast prior years; stitching across 10-Ks
  silently mixes definitions. A later `MultiFinancials` version must detect recasts first.
- Values the filing does not tag. HTML-only segment tables yield an error, not a guess.

## 2. Public API

Three entry points share one engine and return the same `Breakdown` object.

```python
fin = Company("MSFT").get_financials()

# A. front door: the segment note as an object
seg = fin.segments()
seg.revenue            # Breakdown
seg.profit             # Breakdown of the filer's primary segment profit measure
seg.profit_measures    # every profit-like measure reported by segment
seg.profit_choice      # how profit was chosen: rule, candidates, alternatives (section 7)
seg.assets             # Breakdown, when tagged; else SegmentDataNotFoundError with the reason
seg.views              # axes the revenue concept is tagged on, e.g. ['segment', 'geography', 'product']
seg.breakdown(seg.profit_measures[1])   # any measure or QName by segment

# B. drill-down from any statement line
fin.income_statement()["Revenue"].breakdown("segment")
fin.balance_sheet()["Total assets"].breakdown("segment")

# C. the engine
fin.breakdown("Revenue", by="segment")
fin.breakdown("Revenue", by=["segment", "geography"], period="FY2025")
```

`by=` takes an alias, or the QName of one of these axes:

| Alias | Axis |
|---|---|
| `segment` | `us-gaap:StatementBusinessSegmentsAxis` |
| `subsegment` | `us-gaap:SubsegmentsAxis` |
| `product` | `srt:ProductOrServiceAxis` |
| `geography` | `srt:StatementGeographicalAxis` |
| `industry` | `us-gaap:EquitySecuritiesByIndustryAxis` |
| `customer` | `srt:MajorCustomersAxis` |

`segment`, `geography`, `product` and `industry` are answered. Few filers tag `industry`: of 23 mostly
IT services, consulting and electronics 10-Ks, ACN and EPAM do, and both tie. Filer-specific
end-market axes (TEL, KEYS, ADI) are not covered. Errors suggest only answered views. `customer` raises `ValidationError` saying
why: major customers are tagged almost only as `ConcentrationRiskPercentage1`, and the few
amounts tagged never add up to the total. `subsegment` raises too, since subsegments appear under
their segment in `by="segment"`. Cross-cuts (`by=[...]`) raise until step 5 of section 11.

`Breakdown` exposes `.rows`, `.periods`, `.concept`, `.axis`, `.basis`, `.reconciliation`,
`.warnings`, `.classification`, `.to_dataframe()`, `.total()`, `.tree` and `.validate()`, and
renders with rich. A row's `role` is `segment` for a member of whichever axis is broken down.

### DataFrame

`to_dataframe()` returns **every row** by default: segments, subtotals, reconciling rows and any
`unexplained` row, as `Statement.to_dataframe()` mixes totals with their parts. The columns are a
contract fixed in the first release, in this order: `label`, `member` (QName), `parent`,
`level`, `role`, `method`, `concept`, then one column per period. `Breakdown.periods` is the
documented way to select period columns; selecting them by excluding known names breaks when a
column is added (GH #1244).

`role` is one of `segment`, `subtotal`, `reconciling`, `unexplained`.

A plain `.sum()` over every row is wrong whenever a subtotal or reconciling row is present.
UNH FY2025 ($M; consolidated revenue 447,567):

| Selection | Sum | Why |
|---|---|---|
| every row | 718,187 | Optum and its three segments both counted |
| `role == "segment"` | 621,003 | segment revenue includes intersegment sales |
| `level == 0` | 447,567 | top level plus reconciling rows: correct |

So two helpers make the safe paths obvious:

- `to_dataframe(roles="segment")`, which also accepts a tuple of roles, for revenue-mix charts.
- `total(period=None)`, which returns the reconciled consolidated amount, so nobody has to know
  the `level == 0` rule.

The rich display shows reconciling rows visibly, and the documented example uses the UNH table.
`validate()` explains when the leaf segments sum to more than the consolidated total
(intersegment sales).

## 3. Package layout

New package `edgar/xbrl/segments/`; nothing in it imports `edgar.financials`.

| Module | Responsibility |
|---|---|
| `axes.py` | alias table, axis resolution, qualifier-axis detection |
| `discovery.py` | segment role and metric discovery; concept-family resolution for drill-down |
| `values.py` | fact signatures, basis selection, fallback, partition marginalization, alias dedupe |
| `hierarchy.py` | member tree from the role's presentation tree, subsegment-axis children, subtotals |
| `reconcile.py` | reconciling candidates, minimum-residual search, decimals-based tolerance |
| `periods.py` | reporting periods (section 8): end-date filter, grouping durations by rank, labels |
| `models.py` | `Breakdown`, `BreakdownRow`, `Reconciliation` (frozen dataclasses) |
| `profit.py` | profit-like candidates, components, the family rule (section 7) |
| `report.py` | `SegmentReport`, the object `segments()` returns |
| `render.py` | rich rendering and `to_dataframe()` |
| `__init__.py` | `breakdown(xbrl, concept, by, period=None)`, `segments(xbrl)` |

`Financials.breakdown()`, `Financials.segments()` and `StatementLineItem.breakdown()` are thin
wrappers that pass their `XBRL` to these functions.

## 4. Pipeline

Inputs are the cached facts frame (`xbrl.facts.query().with_dimensions()`, built once) and the
presentation trees. Every stage after hierarchy runs once per period.

1. **Resolve axes.** Alias or QName to a `dim_` column. Unknown names raise `ValidationError`
   with close matches. An axis with no facts for the concept raises `SegmentDataNotFoundError`.
   **Classification** (geography, product and industry only). These axes often carry several
   classifications at once: MSFT tags product versus service on its income statement and ten
   product lines in a disclosure, each adding up to revenue; BA tags non-U.S. revenue and the
   regions inside it. Each presentation role that shows the axis and the concept is one
   classification, made of the members that role presents (ISO `country:` and `stpr:` codes
   count as members). Every period is run once per role; the first role whose members reconcile
   in the latest period is used, preferring the most rows, and is named in
   `Breakdown.classification`; other roles that reconcile are named in a warning. Member labels
   come from that role's preferred labels: a member's fact label is the last one assigned
   anywhere (JNJ's `country:US` reads "U.S. Plans", from its pension note). When no role
   reconciles, every member tagged is used, as for the segment axis. On the 69 10-Ks of
   section 7, run over every member, product reconciled for 24 of the 44 filings that tag
   revenue by product, and geography's subtotal test alone gave 35 of 43; with one role per
   classification, product reconciles for 34 and geography for 38. The segment axis is
   unchanged: revenue, assets, operating income and net income break down identically on all
   69.
2. **Discover** (only for `segments()`). Candidate roles are presentation roles containing the
   segment axis; a title containing "segment" (case-insensitive) ranks first. The metric is the
   first concept, in a fixed family order, that has segment facts and a consolidated fact:
   `Revenues`, `RevenueFromContractWithCustomer{Excluding,Including}AssessedTax`,
   `RevenuesNetOfInterestExpense`, `RegulatedAndUnregulatedOperatingRevenue`, `PremiumsEarnedNet`,
   `OperatingLeaseLeaseIncome`, `PremiumsWrittenNet`; then any revenue-like monetary concept.
   Percent, ratio, per-share and count concepts are excluded.
   For drill-down (`StatementLineItem.breakdown()`, in `line.py`), only the line's own concept
   is broken down, for the statement's own columns, so the result reconciles to the number on
   the statement. A related concept from the line's standard family (`members_of`) is never
   substituted: on the 69 10-Ks scored in section 7, 71 lines had only a related concept tagged by
   segment, and for 69 of them that concept was a different amount (AIG, CB, PGR and TRV
   "Total revenues" against earned premiums; GOOGL `Revenues` 402,836M against
   `RevenueFromContractWithCustomerExcludingAssessedTax` 401,426M). The error names such
   concepts with their amounts, so the caller can break one down knowingly. Of the 550 lines
   whose own concept is tagged by segment, 366 reconcile (revenue 56 of 72, goodwill 41 of 46,
   total assets 27 of 35); expense lines mostly show an unexplained gap. A 10-Q line covers
   its quarters and year to date together; columns that share an end date are named by key.
3. **Value each member** by fact signature, meaning the set of other axes and members on a fact.
   - Qualifier axes take a single member across all segment facts and are ignored
     (PGR: every segment fact carries ProductOrService=UnderwritingOperations).
   - Acceptable signatures are: no other axes, ConsolidationItems=OperatingSegmentsMember, plus
     qualifiers. The basis is the acceptable signature shared by the most members; ties prefer
     OperatingSegments.
   - A member without the basis falls back to another acceptable signature and is marked
     `mixed basis`.
   - A member with no acceptable signature is summed over one extra axis whose members form a
     split (XOM: segment × geography). Parts with identical values are aliases; drop the later one.
4. **Hierarchy.** Parent/child comes from the role's presentation tree under the segment axis
   (UNH: TotalOptum above OptumHealth, OptumInsight, OptumRx), plus children from facts on
   segment + `SubsegmentsAxis` (JNJ). Top-level members that equal the sum of two or more other
   tops are subtotals; equal-valued tops are aliases. Reportable segments are the leaves.
5. **Reconcile.** Candidates are ConsolidationItems rows without a segment member (or, under a
   split, the per-segment elimination rows summed) and the standard reconciling members on the
   segment axis. Search subsets of at most 4 from at most 10 candidates for the minimum
   residual, then the fewest rows. The tolerance is half a rounding unit per summed term, with
   the unit taken from the facts' `decimals`.
6. **Label.** Use `dimension_member_label` from the facts, then the element catalog, then a
   humanized QName. QNames stay in the `member` column.

## 5. Invariants

These come from the prototype's failures; each one has a test.

1. **Never classify a member by its name.** A "Corporate" pattern classed WFC's Corporate &
   Investment Banking segment as reconciling, and a wrong combination added up: a false tie.
   Only standard reconciling members and ConsolidationItems rows can close a gap.
2. **One basis per period.** CAT's plain PowerEnergy value is external revenue ($27.143B) while
   the other segments carry only the including-intersegment basis; mixing them breaks the total.
3. **Never sum an axis that is not a split.** MSFT's ProductOrServiceAxis holds two overlapping
   classifications that each total $331.839B. Product and geography rows are the members of one
   presentation role (section 4, step 1), never a subset chosen by value.
4. **Never invent nesting.** A tree is built only from the presentation tree or from facts that
   carry both axes. An empty intersection (MSFT tags no product × segment facts) raises with
   that explanation.
5. **Always say how the total was reached.** `reconciliation.rows_used` lists the rows that
   closed the gap; an unexplained residual becomes an explicit `unexplained` row.
6. **Tolerance comes from `decimals`, never a percentage.** A 0.5% tolerance hid seven gaps of
   $17M to $373M.

## 6. Reconciliation result

`Breakdown.reconciliation[period]` is one of:

| Status | Meaning |
|---|---|
| `tie` | segments alone equal the consolidated fact |
| `tie_with_reconciling` | segments plus the listed reconciling rows equal it |
| `unexplained` | a residual remains; shown as an `unexplained` row with its amount |
| `not_checkable` | the concept has no consolidated fact (banks, single-segment REITs) |

`validate()` returns the same information; it never raises for a non-tie.

## 7. Profit measures

The segment profit measure is chosen by each filer (ASU 2023-07), and nothing in XBRL marks it.
Implemented in `profit.py` (`profit_measures`, `choose_primary`, `is_component`).

**Candidates.** Monetary concepts with numeric facts on the segment axis for the latest period
end, presented by a role that presents the axis and has "segment" in its title (every role
presenting the axis only when none does), whose local name reads as profit: operating, net,
pre-tax and continuing-operations income, `ProfitLoss`, `GrossProfit`, underwriting income,
EBIT and EBITDA, NOI, margin, segment and adjusted income or profit, and not revenue, expense, a
balance, a ratio, a share count or a per-share amount. Expense words after "Before" or
"Excluding" do not disqualify a name, because they say what the measure leaves out (the standard
EBIT concept is `…BeforeInterestExpenseInterestIncomeIncomeTaxes…`). Income tax, discontinued
operations, comprehensive income, retained earnings and nonoperating income are never the measure. The latest-period and segment-titled-role limits keep out one-off
items tagged by segment elsewhere (PEP's FY2024 product recall charge in its FY2025 10-K, MET's
market risk benefit roll-forward, whose "RiskMargin" reads as profit). `profit_measures` lists
them in presentation order.

**Pick.** The lowest family, then presentation order:

| Rank | Family |
|---|---|
| 0 | company-specific (any concept outside the standard taxonomies) or `UnderwritingIncomeLoss` |
| 1 | `OperatingIncomeLoss` |
| 2 | `NetIncomeLoss` |
| 3 | `ProfitLoss`, `IncomeLossFromContinuingOperations`, `…Including…NoncontrollingInterest` |
| 4 | pre-tax `…BeforeIncomeTax…`, and any other profit-like standard concept |
| 5 | `GrossProfit` |
| 6 | components and partial subtotals |

A component is a listed standard concept (`IncomeLossFromEquityMethodInvestments`, the
noncontrolling-interest net income concepts, preferred dividends) or a filer's own concept whose
name or label marks a slice or a pre-deduction subtotal: other segment items, attributable to
noncontrolling or minority interests, NCI, the equity-method share, and income before the
provision for credit losses (not before the provision for income taxes, which is pre-tax income
and the measure itself). Standard concepts
are never matched by words, because JNJ's measure itself names a noncontrolling interest. This
skips Cigna's `ci:OtherSegmentItemsIncomeLossAttributableToNoncontrollingInterestsBeforeTax` and
U.S. Bancorp's `usb:IncomeBeforeProvisionAndIncomeTaxes`.

The pick is never presented as certain. `SegmentReport.profit_choice` holds the rule, every
candidate and the alternatives (candidates of another family, or another company-specific
concept; components excluded), and the
profit `Breakdown`'s first warning repeats them. When no candidate exists, `profit` raises
`SegmentDataNotFoundError` with the reason. The CODM prose text block is not parsed.

Reconciliation uses the revenue engine unchanged. A concept with no consolidated fact is
`not_checkable`, and its display labels the last row "Sum of rows (no consolidated fact)".

**Measured** (scripts outside the repo; truth adjudicated from each filing's CODM text):

| Sample | Picks matching truth | Text-evidenced truth only |
|---|---|---|
| 39 10-Ks the family order was fitted on | 37 of 37 (BAC undetermined, O has no candidate) | 27 of 27 |
| 30 held-out 10-Ks | 26 of 27 (3 have no segment facts) | 22 of 22 |

The one miss is GS, whose truth (pre-tax earnings) is inferred, not stated; the rule picks net
earnings. Reconciliation of the pick, latest period: in-sample 9 tie, 16 tie with reconciling
rows, 8 unexplained, 5 not checkable; held-out 8, 10, 5 and 4. Unexplained profit is common
because filers reconcile segment profit with items not on the consolidation axis (ABT, JNJ,
CAT, PFE, ORCL); the engine does not loosen tolerances or add rows to close those gaps.

## 8. Periods

Default: every reporting period the filing presents for the concept, with odd periods removed.
`period=` accepts a fiscal label such as `"FY2025"`, `"YTD"`, or a period key.

A period is a reporting period when:

1. **It ends on or before the document period end.** Future-dated facts exist in most filings
   but are never segment data: cover-page shares outstanding, dividends declared after the
   period, subsequent-event acquisitions (10 latest 10-Qs: MSFT, JNJ, CAT, UNH, WFC, DE, COST,
   DIS, PGR all had some; none carried the segment axis).
2. **The consolidated statement has a fact for it.** The concept's no-dimension facts define the
   period set, which also gives reconciliation its target. This drops one-off periods such as a
   single JNJ 90-day fact ending 2025-03-30 in its Q3 2026 10-Q, and DE's mid-period instant
   (2026-03-01). Concepts with no consolidated fact (banks, single-segment REITs) fall back to
   periods for which most segments have a value.
3. **Durations are grouped, not windowed.** Period lengths vary with 52/53-week calendars: COST
   quarters are 83 days and its 36-week year-to-date is 251 days. Durations are grouped into
   annual, quarter and year-to-date by rank within the filing's own period set, not by fixed
   day counts.

Measured on the 39-filing corpus, every 10-K yields exactly three annual periods for segment
revenue and no segment-axis fact dated after the period end.

For a 10-Q the default is the quarter (current and prior year). Year-to-date is shown when asked
for, and never assumed: 9 of 10 sampled 10-Qs tag it for segments, but MSFT tags the quarter only.
Mixing quarter and year-to-date columns in one table is avoided because a reader cannot tell
them apart at a glance. Balance-sheet concepts (assets) use the instants the balance sheet
presents.

## 9. Errors

- `SegmentDataNotFoundError(NotFoundError)`: no segment-axis facts, no usable metric, or an empty
  intersection. Its message names the filing and the reason, and suggests the views that exist.
- `ValidationError`: unknown alias or axis, with close matches.
- A single reportable segment is a valid result, shown with its reconciling rows (PFE, SPG).

## 10. Verification

Offline tests use trimmed XBRL fixtures (gzipped under `tests/fixtures/xbrl_gz`). Each one
covers an invariant and asserts values checked by hand against the filing:

| Filer | Accession | Covers | Asserted value |
|---|---|---|---|
| MSFT | 0001193125-26-323660 | flat tie | FY2026 Intelligent Cloud revenue $137,791M |
| JNJ | 0000200406-26-000016 | subsegment axis, stale member | FY2025 Innovative Medicine $60,401M = 6 subsegments |
| UNH | 0000731766-26-000062 | presentation tree, reconciling row | TotalOptum $270,620M above 3 segments |
| CAT | 0000018230-26-000008 | one basis, aggregation member | segments + reconciling rows = $67,589M |
| XOM | 0000034088-26-000045 | split summing | ties to $332.2B through geography sums |
| PGR | 0000080661-26-000086 | qualifier axis | segments = $81,661M premiums earned |
| WFC | 0000072971-26-000133 | false-tie guard | 4 segments incl. Corporate & Investment Banking |
| SO | 0000092122-26-000006 | alias dedupe | ties after dropping ElectricUtilities alias |
| CI | 0001739940-26-000006 | profit: NCI component skipped | adjusted pre-tax income $9,870M, Evernorth $7,221M |
| USB | 0000036104-26-000011 | profit: pre-provision subtotal skipped | pre-tax FTE income $9,633M, Payment Services $1,711M |
| PNC | 0000713676-26-000020 | profit: no consolidated fact | NetIncomeLoss `not_checkable`, Retail Banking $5,045M |

Silence checks: a pre-XBRL or untagged filing raises `SegmentDataNotFoundError`; an unknown alias
raises `ValidationError`; MSFT product × segment raises with the "not tagged" reason.

A corpus harness outside CI runs the engine over the 39-filing sample and reports the tie rate by
status. The prototype's baseline is 33 of 39 within $1M; a change that lowers it, or that turns
any `unexplained` into a tie by using a non-standard row, fails review.

## 11. Delivery

1. Engine plus `fin.breakdown(concept, by="segment")`: values, basis, hierarchy, reconciliation,
   `to_dataframe()`, rich display. Revenue only.
2. `fin.segments()`: discovery, `profit`, `profit_measures`, `assets`, `views`. Done: returns
   `SegmentReport`, which adds `profit_choice` (the rule, candidates and alternatives) and
   `breakdown(concept)` for any other measure. `assets` raises `SegmentDataNotFoundError` when
   `us-gaap:Assets` is not tagged by segment; `segments()` raises when neither a revenue concept
   nor a profit measure is on the segment axis. Picks scored in section 7.
3. `StatementLineItem.breakdown()`. Done: the line's own concept only, for the statement's
   columns; a related family concept is named in the error, never substituted (section 4,
   step 2). `period=` also takes a list of periods.
4. `geography` and `product`. Done: one classification per presentation role (section 4,
   step 1), `Breakdown.classification`, labels from the role, and `by=` on
   `StatementLineItem.breakdown()`. `customer` raises with the reason (section 2).
5. Two-axis cross-cuts (`by=["segment", "geography"]`), and customer concentration as a
   percentage view.

Each step updates the skill YAML so agents can find the feature, and adds a documented example
that runs as a test.

## 12. Known gaps

- CVX: segments under an aggregation member whose facts carry ConsolidationItems plus another
  axis. Split summing must allow ConsolidationItems=OperatingSegments alongside the split axis.
- Single-segment filers whose segment note is expense-led (EQR, O): `segments()` should present
  the significant expenses rather than attempt a revenue tie.
- The reconciliation search can match by coincidence. Restricting candidates to standard members
  first, and always listing the rows used, keeps that visible rather than hidden.
- Members with negative revenue (DIS eliminations on the segment axis) could be classed as
  reconciling by sign. Not yet tested.
- A memo member inside a classification's role (BSX's Emerging Markets, which overlaps its
  regions) is summed with the others, so the breakdown shows an unexplained gap of minus that
  member. Dropping it would mean choosing members by value, so the gap stays visible.
- The finest classification that reconciles wins; when a disclosure table overlaps internally
  (COST's item categories sum to about twice revenue), the income statement's two lines
  (net sales 297,247M, membership fees 5,907M) are used instead.

## Open decisions

- A breakdown whose children do not add up: DECIDED — show it flat with a note.
- Default periods: DECIDED — every reporting period, with odd periods removed (section 8).
- DataFrame rows: DECIDED — every row by default, with `to_dataframe(roles=...)` and `total()`
  helpers (section 2, DataFrame).

All open decisions are settled.
