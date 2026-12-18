# Compounder valuation review · 13 December 2026

## What can be used today

Mastercard is the only owner-selected compounder with a current reviewed estimate. Visa and Copart passed historical review and now require a fresh decision. All other compounder estimates remain withheld. A passed evidence check means a packet can enter review. It says nothing about whether a valuation should be accepted.

| Local replay | Compounders | Other listed companies | Total |
|---|---:|---:|---:|
| Current independent review | 1 | 0 | 1 |
| Current automatic screen | 0 | 87 | 87 |
| Earlier approval, refresh due | 2 | 0 | 2 |
| Other withheld estimates | 43 | 852 | 895 |
| Displayed securities | 46 | 939 | 985 |

The [forecast audit](../_system/data/shared_valuation_forecasts.json) and [queue](../_system/data/underwriting_queue.json) retain 986 internal identifiers, including historical SATS alongside ECHO. The displayed count excludes SATS. No calculation in this run authorizes capital. The local run reproduced all 88 available estimates without changing their present values or returns. It checked 264 scenario schedules and 1,584 entry prices against their required returns. A separate replay from the archived inputs reproduced the results.

## Review sequence

The [issuer briefs](../_system/config/compounder_research.json) contain a question, proposed economics, joint downside, observation to check and sources for each name. The author and challenger receive the questions, subject to their own evidence checks. The queue keeps prior findings across a sparse rebuild and ranks the 46 first, followed by 27 other Tier 1, 21 Tier 2 and 891 broad-coverage companies. Research priority leaves tier limits intact.

1. Reconcile Visa's input changes against the sealed packet. Five annual net-income values stayed the same while filing references changed and four provider share counts disappeared. Validate the as-converted denominator using [Visa's 2026 annual report](https://www.sec.gov/Archives/edgar/data/1403161/000140316126000134/v-20260930.htm).
2. Rebuild Copart using [the first post-acquisition quarter](https://www.sec.gov/Archives/edgar/data/900075/000119312526492197/cprt-20261031.htm). The pending calculation separates post-close sales and operating profit without extrapolating a partial month. The [closing disclosure](https://www.sec.gov/Archives/edgar/data/1637873/000119312526425225/d139534d8k.htm) reports $1,801,021,081 of cash consideration. The parent's rounded cash components add to $1,801,022,000. Adding $48,661,000 of replacement awards gives $1,849,683,000 of accounting consideration. The net acquisition cash outflow was $1,717,412,000. The payment is already reflected in the October financials. Parent integration expenses and remaining acquired credit obligations still need economic review.
3. Hold the old PBT trust and successor apart. The [succession filing](https://www.sec.gov/Archives/edgar/data/2142855/000121390026125234/ea0313797-8k12b_pbtland.htm) informs a Class A and Class B bridge. Reconcile the final distribution, OpCo rights, taxes, financing and successor quote before a new valuation.
4. Check Alphabet's 11 input occurrences on a copy of the existing arithmetic. They include a repeated diluted share count, exact segment figures and four annual financial inputs. The proposed correction reconciles corporate expenses once and rolls cash flow to September. A current contractual debt schedule and a utilization-based reinvestment path remain open. See the [2025 annual filing](https://www.sec.gov/Archives/edgar/data/1652044/000165204426000018/goog-20251231.htm) and [September report](https://www.sec.gov/Archives/edgar/data/1652044/000165204426000084/goog-20260930.htm).
5. Reopen MCO, MSCI, HEI and WCN against retained findings. Then test capital release at AXP, acquisition vintages at CSU, investment at JPX, dated spending and payoff at AMZN and continuing operations at SPGI. The queue preserves the rest of the order.

## Evidence and remaining holds

**31 of 46 passed the expanded intake.** This includes Mastercard, the two refreshes and 28 other names. The 30 pending reviews still need independent judgment. Fifteen are held for evidence, including the two acquisition reviews below. Copart's full author input used 1,040,863 of 1,048,576 permitted characters with the authorized 4 parent and 13 target references. Input admission is specific to that frozen packet. Recheck after any change.

The initial review built 33 issuer packets within the author input ceiling, including MA, V and CPRT. The requested acquisition checks found five missing Globalstar references for AMZN and five missing MarketAxess references for ICE. Both exceed the related-source allowance. The first check on the parent alone had missed those gaps. AXP and HEI fit with the prior feedback. Historical objection text stays in the queue even when the current packet passes intake. Each subsequent attempt must pass the live gates again.

The controller dry run selected Visa. The last available local author batch recorded approval for Copart on November 17. The current evidence comparison finds 11 matched Visa observations with unchanged amounts but altered IDs or references, plus three document hash changes. Copart's expanded packet has 27 documents including 17 for ACV. The comparison preserves 19 matched Copart amounts, 18 new or unmatched observations, and the prior acquisition flow in the reconciled historical payment record. Reassess the 38 Visa and 88 Copart assumptions using the new evidence. These counts include assumptions that share a common reference.

The local fundamentals update covers 12 issuers. It distinguishes financial statements from later corporate disclosures for ASML, BN, FER, FNV, OR, RACE and TFPM. It adds COST's fiscal-quarter results, DRR.AX's annual report and annual plus interim evidence for 8697.T, PSK.TO and TOI.V. The [disclosure list](../_system/scripts/valuation_disclosures.json) and [statement manifest](../_system/scripts/valuation_issuer_reports.json) bind specific sources and periods. A changed document or new filing requires renewed reconciliation. The JPX average denominator is basic. The software does not infer a diluted share count. First verified availability is recorded separately when a precise filing date is unknown.

| Evidence still blocked | What must be established |
|---|---|
| AMZN, ICE | The parent passed intake. Secure all requested target references within the authorized source policy. |
| PBT | Successor identity and economic rights |
| BN, ASML | Listed class conversion and verified registration evidence. ASML's full annual source exceeds the 20 MB filing limit. |
| FER | Current financial tables beyond the operating update |
| CSU, LMN, TEQ.ST, LIFCO.ST | Matched statements, share basis and acquisition or subsidiary claims |
| LSEG, DB1.DE, B3SA3.SA | Matched statements and denominators with fees and clearing resources reconciled |
| AENA.MC, RMS.PA | Current statements and diluted share basis. Aena's full annual PDF exceeds the 200-page reader. |

The recovered Alphabet annual context includes its old principal schedule. The September face amount of $127.485 billion reconciles to $125.102 billion of noncurrent debt after $1.110 billion of discount and issue costs, $257 million of hedge adjustments and $1.016 billion of current debt. The [September report](https://www.sec.gov/Archives/edgar/data/1652044/000165204426000084/goog-20260930.htm) gives ranges for the new tranches. Allocating principal evenly within those ranges would introduce unsupported repayment dates.

## Economic checks

[Annual cash-path functions](../_system/scripts/valuation_driver_cases.py) support ten business families. A research case supplies its own annual figures and evidence. The functions check owner distributions, funding, senior obligations, dilution, repurchases, required reinvestment and terminal treatment. Royalties and concessions require explicit finite recovery. A funding gap withholds value. Model authors must still source the amounts and assess whether they are sustainable.

The [component checks](../_system/scripts/underwriting_research.py) identify 35 base inputs without a calculation path in the 17 unreviewed component models. The separate historical Copart proof also has three such facts. Establish whether each fact is explanatory, a cross-check or a missing dependency. The displayed diagnostics distinguish cash after sale from final perpetuity without changing signed receipts. Nine legacy schedules carry an explicit timing check.

For 87 automatic screens the growth solver keeps the other assumptions fixed. It finds a solution in 43 cases. Another 43 prices require growth above the permitted range and one requires growth below it. The 15× exit sensitivity keeps the original 18× screen available as a control. These outputs describe assumptions embedded in a price.

## Accuracy checks

The [cash comparison](../_system/scripts/valuation_calibration.py) uses four adjacent annual observations known before the next observation. The alternative estimates sales growth and three-year median ratios for operating cash, capital spending and, where consistently available, stock compensation. Absolute errors are expressed as a percentage of prior-year cash. Each observation receives equal weight. The outcome measures total company cash. A valuation error or a realized stock return would require a different test.

| 52 matched annual observations | Flat cash | Automatic rule | Sales and cash margins |
|---|---:|---:|---:|
| Mean absolute error | 27.85% | 26.39% | 20.61% |
| Median absolute error | 17.56% | 13.25% | 13.75% |
| Mean signed error | −20.47% | −15.44% | −4.08% |

The alternative reduced average error in five of seven names. It worsened CP and WCN. Only ten outcomes fell between the screen's low and high cases. The ranges have no statistical coverage guarantee. After stock compensation, mean absolute error fell from 26.59% to 16.84% across 32 comparisons. Before compensation it rose from 26.08% to 26.66% across 20 comparisons. Keep the alternative as a benchmark while collecting new observations.

[Quarterly checks](../_system/data/compounder_quarterly_benchmarks.json) freeze two simple revenue and operating-profit benchmarks for 16 companies with comparable periods. One repeats the same quarter a year earlier. The second applies the latest comparable sales growth and margin. Calendar fourth quarters use full year less nine months. Visa and Copart have directly reported comparison quarters. Score the two benchmarks after a matching filing and investigate changes in scope, especially Copart's acquired business. The 14 previously approved operating commitments keep their own definitions and observation dates.

## Local author review on 13 December

Twelve completed author sessions covered eleven companies. Visa received two sessions after its annual fee categories and operating denominators were reconciled. Every author requested additional evidence. No contract went to a challenger and no estimate changed. Of the 46 compounders, Mastercard remains current, 11 have new evidence requests, 19 passed initial checks and await author capacity, and 15 need additional primary or acquisition evidence. The local receipts and working papers remain private.

| Companies | Evidence needed to complete the analysis |
|---|---|
| V | Check the sequence of draws, settlement losses, defaults and senior payments. The updated collector can now recover the operative [facility terms](https://www.sec.gov/Archives/edgar/data/1403161/000140316123000072/vex10163023.htm) and [base indenture](https://www.sec.gov/Archives/edgar/data/1403161/000119312515402678/d19669dex41.htm). The revised input still needs review. |
| CPRT | Separate principal collections from lending income and reconcile the opening allowance, new loans, losses and restricted balances. [Note 5](https://www.sec.gov/Archives/edgar/data/900075/000119312526492197/cprt-20261031.htm) confirms repayment of assumed ACV debt. |
| GOOGL, MCO, MSCI | Match outstanding notes to principal deadlines, cure provisions and acceleration rights. For Moody’s, also reconcile rated issuance cohorts to transaction fees. |
| HEI, SPGI | Separate early put exercise rights from cash settlement and test access to borrowing when earnings fall. |
| WCN, AXP | Isolate Chiquita Canyon remediation cash for WCN. Bound TheFork funding and update the AXP debt maturity schedule. |
| 8697.T, PSK.TO | Separate exchange clearing assets from deployable cash and validate fee volumes for 8697.T. For PSK.TO, reconcile physical royalties, realized prices, decline and drilling. |

## Reproduce locally

Use a restored authorized checkout for full coverage and a private destination outside the repository and vault for replay files. Use the reviewed code revision for historical replay. The archive contains data and sealed evidence. Keep it private.

```powershell
python _system/scripts/compounder_proposals.py
python _system/scripts/valuation_calibration.py _system/data/compounder_cash_vintages.json
python _system/scripts/valuation_quarterly_checks.py --score 2026-12-13
python _system/scripts/valuation_snapshot.py $Archive --root $RestoredRoot --vault $Vault
python _system/scripts/valuation_snapshot.py $Archive --replay
python -m pytest -q _system/scripts/tests/test_compounder_research.py
```

The [proposal inbox](../_system/data/agent_proposals/inbox.jsonl) already contains the 46 pending records. A human reviews those records under the [write-back rules](../AGENT_INDEX.md). The [underwriting process](COMPANY_UNDERWRITING.md) separately requires the owner's local author, an independent challenger, deterministic compilation and replay. Recheck packet freshness and unresolved feedback on every run. One company may enter an ordinary run. Daily session limits for these judgment roles ended on 2026-12-14 UTC. Production publication remains separate.

## Matched cash replay

Run the comparison locally with a new output path outside the checkout.

```powershell
python _system/scripts/valuation_cash_replay.py _system/data/compounder_cash_vintages.json --quotes _system/reference/market-data/valuation_quotes --output $PrivateResult
```

Use the first annual filings available at each origin. Start with four consecutive
years of positive cash on a consistent basis. Keep the original screen, unchanged
cash and the separate revenue and conversion model on the same observations.
The experimental alternative applies each of the last three annual sales growth
rates to the last known sales level, then applies the cash margin from the same
year as that growth rate. Order the three results to get a low, median and high.
These historical combinations have no assigned probabilities.

Report signed error (estimate less outcome), mean and median absolute error,
interval width and coverage by company and stock compensation treatment. Scale
errors and widths by the last known cash amount. Also move the original band to
each candidate center while holding both original offsets constant. A wider
interval can raise coverage even if the center adds little information.

The per-unit comparison holds the filing's diluted count flat at the origin.
Restate only the observed denominator to the origin split basis. Subsequent
issuance and buybacks affect the outcome. Verified corporate actions serve
unit conversion only. Keep unverified pairs in the total cash comparison and
record the reason for excluding their per-unit result. Reported diluted units
do not establish listing equivalence. This exercise tests cash forecasting.
It cannot establish investment returns or promote a model.

## Evidence and proposal safeguards

* Snapshot replay resolves proof sources against the verified archive manifest
  for that replay. Local copies and cached hashes cannot supply missing sources.
* For an exact filing sequence, a private caller can provide
  `reviewed_files={url: original_bytes}` to `valuation_disclosures.collect_sequence`.
  The original must match the existing digest. A fresh copy can differ only in
  the path of the final empty delivery script. Parse the original and retain
  the original digest. Missing originals and any other changes block collection.
* Run `compounder_proposals.py` without arguments to inspect the submission plan.
  It skips existing IDs and holds an otherwise identical pending proposal if
  only the source model hash changed. Reconcile the model before human review.
  A changed filing vintage, source list or substantive input gets its own identity.
  No existing record or approval is rewritten.
