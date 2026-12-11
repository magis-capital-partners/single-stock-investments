# December 11, 2026 reverse-split replay

All eight original first decisions were `needs_review`. Replaying the captured evidence produced eight `fails_screen` decisions on the announcement check. A separate synthetic announcement cleared the research screen and the Friday automatic pilot, which sold and covered 999 shares through its fake broker.

The comparison base is PR #1928 at `5576d94ca45e`. Box R recorded collector revision `9f8f5fe3936f` on the failed upload. The publication and source-dispatch paths under investigation matched the comparison base. All times below are Eastern on December 11 unless a different date is given.

## Notice decisions

The four clocks come from the publisher or SEC feed, the filing or news job, the archived document row and the first decision row respectively. Later enrichment has its own timestamp. Replay appends a revision and retains the original payload and decision. The wire and its subsequent filed release have separate clocks and identities. [Source manifest](fixtures/dec11/notices.json) · [Original first decisions](fixtures/dec11/first-decisions.json.gz)

| Notice | Published | First seen | Body archived | First decision | Original failure | Replayed result |
|---|---:|---:|---:|---:|---|---|
| ARTV 8-K `0001193125-26-493831` | 06:47:25.000 | 06:48:25.579 | 06:51:42.596 | 06:51:58.676 | The parser recognized authorization. Instrument or issuer review overrode the announcement failure in the first result. A later revision already failed. | Conditional merger provision. The parties still had to agree on a ratio. |
| PCLA 6-K `0001493152-26-056308` | 08:55:04.000 | 08:56:49.198 | 08:59:15.356 | 08:59:25.532 | The completed-action date wrapped across lines and the parser requested effective-date verification. | Historical 1-for-30 split on January 26, 2026. |
| BUKS 8-K `0000015847-26-000056` | 08:55:37.000 | 08:56:16.567 | 09:00:18.073 | 09:00:36.801 | A risk factor raised the possibility of a reverse split and triggered missing-terms review. | Incidental risk disclosure. Item 2.02 still reaches the financial pipeline. |
| AURE PR Newswire item `…302964577` | 09:00:00.000 | 09:01:10.404 | 09:01:29.619 | 09:01:33.138 | The RSS fallback forced an explicit meeting headline into missing-body review. | Vote to authorize a possible consolidation. The original 408-byte RSS capture stays incomplete with unresolved CIK. The headline and meeting also match the full issuer release in Exhibit 99.1 of `128676`. |
| MTVA 8-K `0001104659-26-136435` | 09:05:15.000 | 09:06:12.007 | 09:30:37.238 | 09:30:49.812 | Financing terms adjusted for forward and reverse splits. The parser treated that clause as a possible new action. Research also missed the open. | Incidental financing adjustment. |
| AURE 6-K `0001213900-26-128674` | 09:18:06.000 | 09:19:08.202 | 09:20:29.430 | 09:20:44.660 | The proposed ratio range and board discretion produced conflicting-terms review. | Shareholders were asked to authorize a range. The board retained the implementation decision. |
| AURE 6-K `0001213900-26-128676` | 09:21:11.000 | 09:22:16.309 | 09:23:13.480 | 09:23:55.552 | The filed meeting release supplied a vote date and possible ratios. The parser left the event unresolved. | Authorization only. December 22 was the meeting date. |
| IVHI 8-K `0001683168-26-009428` | 10:12:10.000 | 10:13:01.174 | 10:29:00.965 | 10:29:11.078 | The filing used separate charter and marketplace dates. The parser requested effective-date verification. Research also missed its 15-minute deadline. | One historical 1-for-1,000 action. The charter action occurred November 20 and adjusted trading began December 8. |

CIK 2018462 already contained PCLA’s January 26 action with the same document digest and conservative availability of December 12 at 00:00. The replay preserved that timestamp. CIK 1009919 had no IVHI row. The replay inserted one verified research-history record with both dates, available at the 10:29:00.965 archive capture. Repeating the write, using a padded CIK or encountering a record under the charter date preserved one action. All history writes in this investigation used in-memory SQLite. [History and collector evidence](fixtures/dec11/session.json)

## NY4 alerts and Box R publication

The saved upload journal identifies report times. Each replayed report uses the last NY4 body committed by that time and the normal 120-second freshness function. The arm stays true throughout. The original notifier emitted armed, overdue, armed, overdue, armed. The patch emitted armed, overdue, recovered, overdue, recovered. The stale-to-fresh transition has its own delivery acknowledgment. Each source also tracks its own two-minute incident and three-minute clearance period. A later sustained outage alerts again. The replay used an in-memory Slack receiver.

| Report time | Local source state | State age | Delivered transition |
|---|---:|---:|---|
| 09:49:42.995 | 09:48:19.364 | 83.631 s | Armed |
| 09:51:44.174 | 09:49:17.553 | 146.621 s | Feed overdue |
| 09:52:45.793 | 09:51:13.827 | 91.966 s | Feed recovered |
| 10:05:43.351 | 10:04:15.907 | 87.444 s | None |
| 10:06:43.861 | 10:04:15.907 | 147.954 s | Feed overdue |
| 10:07:44.683 | 10:06:18.796 | 85.887 s | Feed recovered |

Box R’s saved publication log was `/var/lib/rs-collector/publications/2026-12-11.jsonl`. Publication `a53d4fbe-e919-498c-b9e6-f62a60b9f6c1` contained 7,534,290 bytes with SHA-256 `1b40203120fcb23987c4dbfe9cb88498fb5500472380aaf5006f685d94f41394`.

| Saved boundary | ET | Elapsed since previous boundary |
|---|---:|---:|
| Source state | 10:05:19.802 | |
| Generated | 10:05:19.820 | 0.018 s |
| Queued | 10:05:21.643 | 1.823 s |
| Staging started | 10:06:00.834 | 39.191 s |
| Staging acknowledged | 10:06:01.658 | 0.824 s |
| Final visibility failed with `TimeoutError` | 10:06:22.388 | 20.730 s |

The old log combines queue wait, encoding and compression before staging. It also combines receipt persistence and final-write wait after the staging acknowledgment. The 75-second producer budget had 12.414 seconds left when the final-write error arrived. The old retry required at least 15 seconds. A staged receipt proves which bytes the uploader submitted. Only a verified final body can advance the NY4 generation.

NY4’s `/var/lib/rs-feed-check/feed/events/2026-12-11.jsonl` contains **16 HTTP 304 responses** between successful local commits at 10:05:24.776 and 10:07:22.190. Its next verified publication was `04ff6517-1f35-4f81-9477-94f698308e78`. Box R acknowledged staging at 10:07:02.866. NY4 received the HTTP 200 at 10:07:15.467. Box R recorded the visibility acknowledgment at 10:07:17.872. The local commit followed at 10:07:22.190. [Journal excerpts and probe clocks](fixtures/dec11/session.json)

The publisher now records render, queue wait, encoding, compression, staging, receipt and final-write durations. Large reports compress on a dedicated worker. The first final write reserves a full retry when the producer has sufficient time. That retry uses the identical final bytes, receipt key, publication ID and digest. The lease and freshness checks run on each write. The test also exercises exhausted budgets and an acknowledgment arriving too late.

Two measurements distinguish the effect of the fix from the limits of the original logs.

- In the deterministic timeout replay, staging took the recorded 824 ms. The test assigned 5,730 ms of the observed 20,730 ms to receipt persistence and 15,000 ms to the old final timeout. That split is a test input. Under the patch, the first final write timed out at 11,414 ms and the identical retry succeeded in 7,000 ms. With the full 3,000 ms readback timeout configured, the first final write had 8,414 ms and the identical retry still succeeded. The final-write phase took 18,414 ms and the acknowledgment arrived with source age 66.000 seconds.
- A separate local run serialized a saved session operations body to 7,530,840 bytes and staged and published 979,555 identical gzip bytes after integrating PR #1930. Timings in milliseconds were render/serialize 41, queue 2, encode 142, compression 118, staging 1, receipt 0 and final 0. The storage target was in memory. The original timed-out body was identifiable by its digest and byte count. This measurement used a different saved body of comparable size. [Publication tests](../test-reverse-split-publication-receipts.mjs)

## SEC requests and filing deadlines

The Box R collector journal recorded `source_failure` for `sec-8-K` at **10:27:27.789643**, **10:32:24.723044** and **10:34:52.896828**. Each reported `Source request timed out`. The configured HTTP/body budget was 18 seconds. Those records contain neither an HTTP status nor a breakdown between connection, headers and body. The first of the three occurred after IVHI’s 10:27:10 deadline. Filing-job records independently identify the local collector work deadline on every deferral listed below.

| Filing | Enqueued → final claim | Local deadline deferrals (ET) | Fixed retry waits | Eligible time behind recorded routine work | Deadline → decision |
|---|---|---|---:|---:|---|
| MTVA | 09:06:12.007 → 09:30:25.211, 1,453.204 s | 09:07:37.832, 09:10:41.108, 09:26:18.795 | 360 s | ≥108.953 s across 7 jobs | 09:30:00 → 09:30:49.812, 49.812 s late |
| IVHI | 10:13:01.174 → 10:28:49.305, 948.131 s | 10:14:52.900, 10:17:53.915, 10:20:20.544, 10:23:29.863, 10:26:23.353 | 600 s | ≥20.370 s across 1 job | 10:27:10 → 10:29:11.078, 121.078 s late |

The routine-work measurements intersect the target’s eligible intervals with saved history-job intervals from the shared dispatch loop. Claim time equals the persisted lease expiry minus its ten-minute lease. Each 120-second deferral is excluded. The checkpoint retained final leases, so the overlaps are lower bounds. The last eligibility times were 09:28:18.794 and 10:28:23.352. Historical source response times under a different schedule are unknowable. [Job intervals, deferrals and timeout records](fixtures/dec11/session.json)

The collector now claims one urgent filing independently of routine work. That filing receives a 45-second local work budget across serial requests. All requests still acquire the shared 650 ms SEC slot, honor the shared 403/429 cooldown and use the existing per-request timeout. Logs record time since creation, time since eligibility, time spent waiting for the SEC slot, request duration and retry timing. In the dispatch replay, the base picked routine history ahead of IVHI. The patched dispatcher picked IVHI while the previous routine claim remained held.

## Financial evidence available on Friday

The original financial-need records marked PCLA’s 6-K nonmaterial and BUKS’s 8-K material. The compact decision subsequently showed September 2025 for PCLA and July 2026 with a newer-filing block for BUKS. The financial replay uses the capture clock for every source, validates the SEC header against the expected CIK and accession, and rejects facts before capture. A filing date alone retains next-day availability. [Filing timestamps, source URLs and full hashes](fixtures/dec11/financials.json)

| Issuer and source | Acceptance / first seen / capture ET | Period, basis and currency | Verified shadow result |
|---|---|---|---|
| PicoCELA Inc., CIK 2018462, 6-K `0001493152-26-056308`, Exhibit 99.2 | 08:55:04 / 08:56:49.198 / 08:59:15.356 | Fiscal year ended 2026-09-30, audited issuer-only Japanese GAAP, JPY thousands converted to yen | At 08:59:25.532 the ledger contains revenue 713,368,000, operating loss 534,548,000, net loss 3,927,486,000 and assets 1,053,274,000. Scope stays issuer-only. The active disclosure blocks the stale consolidated score. |
| Butler National Corp., CIK 15847, 10-Q `0000015847-26-000055` | 08:53:38 / 08:58:46.536 / 09:03:17.625 | Quarter and six months ended 2026-10-31, consolidated US GAAP, USD | Same-day accepted 10-Q assets were 142,093,000. The archived Company Facts comparison was available at 09:16:25.772. At 09:16:30 the refreshed score was **22.1**, below the registered threshold of 60. |

**PCLA.** The detector missed the English audit description and the parser missed the separately captioned yen tables. The patched handoff marks the disclosure material, schedules the issuer ahead of bulk work and extracts signed, scaled line items with row locators. Current and long-term borrowings were JPY 30,131,000 and 10,304,000. The face statement labels JPY 590,676,000 as cash and deposits. Cash equivalents and operating cash flow stay unresolved for the registered score. The profile exposes the new issuer-only statement in shadow. Primary SHA-256 `971db3a143b9371c716f619b5bd25de3925790045c653e1bc561cac7252b6c6f`.

**BUKS.** The 10-Q ordinary job remained pending at priority 5 even though the history worker had already archived it. That route omitted the financial handoff. The later accepted Item 2.02 release occupied the financial-need slot. Older code also skipped an issuer missing from the harvest queue and excluded current-day facts even with a complete SEC header. The patch promotes tracked issuers’ periodics, hands material documents off from either archival route, keeps the periodic and the earnings release together, and refreshes the score cache under a new evidence revision. The release can count toward the newer-filing check only when its exact source and all six quarter/balance-sheet figures agree with a scored 10-Q. A single changed amount keeps that release unincorporated. The matched figures in USD were revenue 34,317,000, operating income 12,999,000, net income 9,357,000, cash 28,099,000, assets 142,093,000 and equity 92,599,000. 10-Q SHA-256 `1c13c308fe48cdaecc24e89b069967ceb25fc0fbffec94fb56ddb0956593a45e`. Company Facts SHA-256 `561df1139d9c0d8c621a9e16696d617ab3d75cb8ae6ac4bcde1f4bc92b517fdc`. [End-to-end shadow handoff and discrepancy tests](../test-reverse-split-dec11-financials.mjs)

**AURE.** The December 11 vote filings supplied no new statements. CIK 1765850 had three later periods than the cached 2025-03-31 period. The March 31 six-month 6-K `0001213900-26-071385` was accepted June 24 at 11:52:40 and captured December 9 at 16:38:11.765. At 255 days old, its period exceeded the registered 200-day age limit. The June 30 third-quarter release `0001213900-26-081810` was accepted July 27 at 16:05:19 and captured December 9 at 16:24:31.154. Its unaudited consolidated USD balance sheet yielded assets of 135,338,526. The September 30 fourth-quarter and fiscal-year release `0001213900-26-127436` was accepted December 8 at 06:10:21 and captured at 06:12:36.937. It yielded USD assets of 140,010,716 and cash of 670,867. The latter two periods meet the age and observation cutoffs. A later meeting notice preserves the financial request for the September release. These checks establish source eligibility and specific amounts. A complete live score for AURE remains unverified. [Archived AURE filings and source digests](fixtures/dec11/session.json)

### September inputs for the three remaining issuers

Values below use the September 30 anchor from each issuer’s enriched Friday decision. All amounts are USD. Income and operating cash flow are trailing-year figures. The three saved Company Facts blobs match the digests recorded by those decisions. The primary filings support the distinction between a face-statement line, a missing scoring input and an explicitly reported zero. [Primary documents, hashes and original values](fixtures/dec11/session.json)

| Issuer | Verified inputs | Missing, zero or inapplicable |
|---|---|---|
| ARTV, CIK 1817241, 10-Q `0001193125-26-453549` | Net income −98.115m, operating income −105.206m, operating cash flow −84.478m, cash 61.234m, assets 342.975m, equity 320.716m. Company Facts captured 06:52:43.974. | Current revenue and a usable prior trailing-revenue comparison were absent from the score. The issuer explicitly described no product sales. That statement has narrower scope than total revenue, including collaboration revenue. The period lacks distinct current and noncurrent funded-debt inputs. Lease liabilities have their own classification. |
| MTVA, CIK 1638287, 10-Q `0001104659-26-126541` | Net income −15.692m, operating income −16.149m, operating cash flow −16.598m, cash 8.778m, assets 9.554m, equity 2.411m. Company Facts captured 09:31:46.292. | Operations start with expenses. Current and prior trailing revenue and the two registered debt inputs remain absent. The filing supports loss and cash burn. It supplies no explicit consolidated revenue zero for the required periods. |
| IVHI, CIK 1009919, 10-Q `0001683168-26-009078` | Current and prior trailing revenue **0**, net income −489,551, operating income −270,520, operating cash flow −63,059, assets 267,665 and equity 237,585. Company Facts captured 10:30:03.168. | The extractor missed **cash 0**. Cash and the total including restricted cash both explicitly report zero for the same filing, unit and date. A changed accession fails this reconciliation. The 1,551 current note is a short-term borrowing. The registered long-term debt and current portion remain absent. Revenue and margin comparisons have zero denominators. |

Negative net income makes the profit-without-cash test inapplicable for all three. The registered score remains unavailable for each. The pre-revenue model stays research-only. The ARTV and IVHI primary HTMLs used to check wording were obtained retrospectively at 11:38:43 and 11:38:46 from their accession-pinned EDGAR URLs. The test uses the saved Friday Company Facts for point-in-time scoring. MTVA’s September primary was already captured November 13 at 08:43:40.425.

## Broker-free verification

The synthetic fixture’s 1-for-10 announcement was published at 08:00, observed at 08:01:31.670 and researched at 08:01:58.385. Its December 18 trading date, verified prior action and simulated score of 65 produced a passing decision. A Node test recomputes the exact decision and document hash consumed by the Python pilot test. The pilot reads a receipt-bound generation at 10:07:44, with a current synthetic owner arm and the normal entry checks. The fake broker sold 999 shares at $10.00 and covered 999 at $10.01 in the same Friday session. Size at the ask was $9,999.99. The pilot used one simulated connection, confirmed flat and disconnected. No December 11 notice qualified. [Shared positive fixture](fixtures/dec11/upcoming-simulation.json) · [Automatic pilot test](../../../_system/trading/tests/test_rs_live_pilot.py)

From the repository root, these commands use saved bodies, in-memory databases and a simulated broker.

```powershell
$pipeline = 'dashboard/cloudflare/reverse-split-live'
node "$pipeline/replay-dec11.mjs"
$nodeTests = Get-ChildItem dashboard/cloudflare/test-reverse-split*.mjs | ForEach-Object FullName
node --test --test-concurrency=3 --test-reporter=spec $nodeTests
$pilotTests = Get-ChildItem _system/trading/tests/test_rs_*.py | ForEach-Object FullName
python -m pytest -q $pilotTests _system/trading/tests/test_ib_gateway_registry.py "$pipeline/test_fundamental_filing.py"
```

To reproduce the comparison against PR #1928, run the patched replay program with the base implementation as its argument.

```powershell
$baseline = Join-Path ([IO.Path]::GetTempPath()) ('rs-dec11-base-' + [guid]::NewGuid())
New-Item -ItemType Directory -Path $baseline | Out-Null
git archive --format=zip -o "$baseline/base.zip" 5576d94ca45e dashboard/cloudflare/reverse-split-live _system/trading
Expand-Archive -LiteralPath "$baseline/base.zip" -DestinationPath $baseline
node "$pipeline/replay-dec11.mjs" "$baseline/$pipeline"
Copy-Item _system/trading/tests/test_rs_pilot_telemetry.py "$baseline/_system/trading/tests/"
Push-Location $baseline
python -m pytest -q _system/trading/tests/test_rs_pilot_telemetry.py -k dec11
Pop-Location
```

The comparison program has **17 checks**. Fourteen fail on the base and all pass on the patch. The baseline alert replay separately reports armed on both recoveries. The full regression run passed **395 Node tests and 573 Python tests** with the English OCR language data configured. The registry’s version and hash validation passed. The optional `--scan-ssi` step reports that its scanner module is absent from this revision. The pilot ran the existing production entry and cover logic with its $10,000 cap, 120-second freshness gate and timing checks. All validation ran locally. The branch is ready for deployment review.

## Review follow-up

Three additional regressions failed on the initial PR head `c9790f7b06a3`. A PDF exhibit fetched at 11:00 ET inherited the parent's 08:59:15.356 capture. An owner-reviewed fact could supply its own exact acceptance clock and accession. A failed durable write followed by retry and restart lost the material-filing watermark and its block on earlier scores. The tests now check each document's observation time and header, the reviewed fact's source provenance, and persistence across a simulated storage failure. [Broker-free regression cases](../test-reverse-split-dec11-financials.mjs)

PR #1930 landed during review and introduced a 240-second freshness limit. With that limit restored in the broker-free control, a 121-second-old state or generation clock reached the simulated broker. With this patch, the receipt-bound Friday candidate produces zero broker calls in both stale variants. The on-time variant still sells and covers 999 shares. Both clocks and the receipt's maximum-age field are capped at 120 seconds. The transport retains gzip and exact-byte readback when an upload acknowledgment is lost. A reader enforcing this limit rejects a receipt advertising a 240-second guard, even when it has just arrived. [Friday pilot and timing regressions](../../../_system/trading/tests/test_rs_live_pilot.py)
