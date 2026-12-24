# Compounder assessments

A study asks whether the business can finance the growth needed to earn a 10% annual equity return. It records how the advantage could disappear. The research brief supplies the questions for the existing author and challenger. The private study supplies a separate quantitative cross-check. A company’s presence on the watchlist confers no growth, exit multiple or investment authority.

## Review workflow

1. Freeze the current shareholder claim, financial perimeter, sources, transaction dates, cash restrictions, operating assumptions and observations that could disprove the thesis. Keep the quote in a separate file.
2. Build 10 to 20 annual assessments. If the advantage lasts fewer years, model the erosion and the economics after it ends. Each company needs base, bear, bull, competition, funding and allocation scenarios. Explain each departure. Test simultaneous failures too. Use the appropriate existing method for a regulated lender, finite right or liquidation.
3. Reconcile the annual ledgers. Check sales volume, price, share, churn, maintenance, cost of growth and the amount of cash that reaches the parent. Compare the projection with earlier commitments at the next filing. Renew the competitive assessment each year. The normal underwriting deadlines, evidence refresh and independent review still apply sooner.
4. Use the dated study as a research proposal. The public controller reads only the verified evidence packet and its issuer brief. Its instruction hash covers the added assessment questions. Do not supply the study, a price or private letters as facts to the author. Official forecast publication still requires the normal compiler, independent challenge and current evidence checks.

## Private replay

Run from a checkout with two local JSON arrays. The destination must be a new file outside that checkout. Keep all research files outside public assets.

```powershell
python _system/scripts/compounder_durability.py ../private/assessments.json ../private/quotes.json ../private/studies.json
```

For a historical replay add `--check-date YYYY-MM-DD`. The viewer independently checks the current date in New York and suppresses expired results. For an offline comparison use **Quality compounders → Compounder valuations → Preview a local study**. The local panel keeps its data in memory. Clear the panel to discard the file. The table, filters and shared valuation API continue to use their original approval decisions.

The [synthetic examples](../_system/scripts/tests/test_compounder_durability.py) include a constant business, buybacks, a failed settlement, a loan book, investment vintages and CLI inputs. Use one consistent scale of millions for cash and shares. All rates are fractions except output fields ending in `_pct`. Per-share amounts use listing currency. The price must already use the same currency, security and share basis as the forecast.

| Input | Content |
|---|---|
| Assessment | `ticker`, `currency`, `as_of`, `advantage`, `monitor`, `sources`, `cases`. Optional `notes` and `review_gap` appear in the viewer. Include the filing, locator and date for each fact and explain estimates separately. |
| Quote | One record per ticker with matching `ticker`, `currency`, `as_of` and positive `price`. Retain the observed time and source. |
| Case | A `reason`, opening `sales` map, `cash`, `restricted`, `floor`, `shares`, `debt`, `facility`, `tax`, `years`, `terminal_growth` and `terminal_roe`. Required keys in `cases` are `base`, `bear`, `bull`, `competition`, `funding` and `allocation`. |
| Year | `streams` must match opening sales. Each stream has changes in `volume`, `price`, `share` and an operating `margin`. Optional `volume_factors` compound to volume. Each year supplies `depreciation`, `maintenance`, `expansion`, `working_capital` change, `growth_return`, `interest_rate` and `buyback_fraction`. |
| Claims and financing | Opening `released` restricted proceeds, committed `draw`, `purchase`, `redeem`. Annual `maturity`, `rollover` fraction, `realization`, `outside`, `reserve`, `repay_fraction` and `debt_target`. The facility is additional, non-recycling capacity. Verify it excludes support already committed elsewhere. |
| Equity | Positive `buyback_pe` for paid repurchases. `issued_shares` covers transactions and awards outside compensation expense. Add back expensed `sbc_issued` only with corresponding shares at `sbc_price`. Otherwise treat compensation as a cash-equivalent expense. |
| Loans | `opening_loans`, then annual `originations`, `collections` and incremental `chargeoffs`. Charge-offs reduce earnings and the net book. The effective cash use is advances less collections. |
| Capacity | Optional `infrastructure` with `spending` and `utilization` arrays, `machine_life`, `building_life`, `machine_fraction`, `lag_months` (6–24), `cash_margin` and `full_sales_per_dollar`. Enter only new capacity outside the operating streams. Use `opening_payable`, `new_payable`, `payable_paid` and `finance_lease` to bridge additions to cash. Include lease repayments in maturities. |

## Reading the calculations

- Segment sales compound volume, price and market share. A sales-based funding floor charges incremental after-tax contribution at the assumed operating return. Count positive working capital toward that floor once. Retain higher planned expansion. A separate three-year check divides the change in after-tax operating profit by cumulative expansion, working capital changes and net loan growth. This measure includes operating leverage and capacity lags. It does not establish causality or a realized historical return.
- Capacity spends at the start of a vintage, bills after commissioning, recognizes partial active years and replaces each component on its own clock. A standalone vintage NPV holds utilization flat through the life of the building. The portfolio ledger uses annual utilization and recurring replacement. Underwrite legacy costs outside these cohorts. Retain enough cash before lumpy renewals.
- The first timing test occurs before operating cash or asset sales. Opening borrowing bears interest for the year. Year-end borrowing and leases begin interest the following year. A funding gap stops that scenario and withholds both valuation methods. A funded schedule still needs a legal review of access, covenants and dates.
- Cash above the floor and planned reserve services voluntary repayments, then cash repurchases and distributions. The price uses normalized parent earnings divided by pre-buyback shares times the explicit repurchase multiple. Distributions use closing shares. No separate buyback yield enters the IRR.
- After the final year, normalize replacement and use parent earnings after maintenance, tax, interest, compensation and outside claims. Mature cash equals next year's normalized earnings times one minus positive growth divided by incremental equity return. Capitalize at the 10% hurdle less mature growth. Debt service is already in this equity claim. Specify sustainable mature debt and cash requirements.
- The seven-year sale equals the value at that date of every later distribution and continuation. The two holding periods must have identical present value at 10%. Their IRRs can differ. The exit P/E tests replace only the sale proceeds. A second calculation solves for the multiple that would earn 10% at the dated price. When normalized earnings are nonpositive, omit the multiple comparison. A negative margin of safety means the price exceeds the modeled value.

## Exit underwriting

In Compounder valuations, select a funded scenario. The buyer sensitivity holds the operating ledger and the seller’s reference price fixed. For each prospective buyer return above mature growth, the browser discounts distributions after year seven to the sale date. It also reprices the mature perpetuity at the new return using its unchanged first cash distribution. The 10% row must reconcile to the study’s exit multiple and present value. The seller receives the first seven distributions and the sale proceeds once. The buyer receives the remaining cash flows. Changes in the buyer’s required return are separate from changes to operating assumptions.

An optional private `exit_review` on each study supplies `metrics.ticker`, `metrics.case`, `watch` and `comparisons`. Each comparison records `ticker`, `investor`, `vintage`, `original_pe`, `basis` and `context`. Use `exit` for a same-year exit assumption, `forward` for one year forward or `two-year` for two years forward. Explain the original earnings definition and any ambiguity in the context. Translation multiplies the original multiple by the selected scenario’s year seven, eight or nine EPS divided by year seven EPS. Recompute the returns for each scenario. Changing the year cannot resolve differences in accounting or business scope.

If a base scenario fails its funding test, the overview can show a separately labeled funded alternative. The base still withholds valuation and returns. Historical investor observations belong only in private research files. They confer no forecast approval.

## Owner dashboard

**Quality compounders → Compounder valuations** opens the deployed comparison without any upload. Each draft keeps its own reference price, listing currency, as-of date and review deadline. Coverage follows the maintained watchlist, flags newly reported periods from the quarterly check and shows the next issuer-specific test. The comparison excludes expired drafts. A failed funding test retains its gap and can have a separate funded alternative.

From a clean checkout, validate a batch using the same inputs as the private replay. Use a dated HTTPS reference in each source record with a `Source` field and optional `Name`, `Bytes` and `SHA256`. Normalize share basis and quote units first. The optional exhibit supplies annotated notes and historical comparisons. Its calculations must match the replay.

```powershell
python _system/scripts/publish_compounder_studies.py ../private/assessments.json ../private/quotes.json --exhibit ../private/studies.json
```

Add `--publish` to save the exhibits in the existing private object store and verify their contents. The command merges by issuer, preserves other versions by digest and rejects older dates. Commit only the generated public placeholders, checksum manifest and line-ending rules with the code. Never commit the source inputs, model outputs or hydrated copies. The normal authenticated Pages release restores the matching index and company files. The browser verifies each company file against its index before showing details. A new device needs only an owner sign-in. No research is written to browser storage.

### Expanding coverage

- Start from the maintained issuer list and the question, method, joint stress and observable check in each research brief. Keep the screening estimate, dated study and independently challenged forecast distinct. Use an appropriate model for parent capital, regulated balance sheets and depleting assets before admitting those cases.
- At each filing or material event, compare results with the dated tests. Reconcile operating changes, capital commitments, share count, currency and listing units. Rebuild affected cases and rerun the publisher for the changed issuers. Leave old dates visible until the replacement passes. Renew each competitive assessment within a year.
- Refresh current market comparisons through the existing quote and shared forecast pipeline. A quote alone cannot renew economic assumptions or advance an approval. The owner drafts never set approved returns or orders. A current draft can set a company's state on the Compounders page when it has no newer owner model. [COMPOUNDER_DESK.md](COMPOUNDER_DESK.md) explains the states.
