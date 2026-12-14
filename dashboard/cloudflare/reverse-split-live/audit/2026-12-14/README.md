# December 14 reverse-split reconciliation

**The saved evidence establishes no genuine candidate that could clear all local checks before its original deadline.** MEGL was a genuine missed announcement. It waited for its first document job through the opening research deadline. Its research screen can pass in a reconstruction with the earlier split independently documented. The session had no such verified prior row, timely decision or reviewed contract. INLF and INEO were references to completed actions.

This is an intraday incident report. It covers the December 14, 2026 session through **11:54:01 a.m. Eastern** and looks back to each available source checkpoint. The retained NY4 report has state time 11:53:11.212. Collector, queue and manifest exports were separate reads within minutes of that cut. The financial manifest was generated at 11:54:09. No closing-session conclusion follows from these snapshots. All table times below are Eastern. The machine-readable files keep UTC or explicit offsets. The deployment under investigation reported revision `1eb88b050883`. Repairs and backfills ran offline. No operational database, deployed collector, pilot feed, authorization, account or order was changed.

## What the two 6-Ks announced

| Source | Primary evidence | Correct disposition |
|---|---|---|
| [INLIF, INLF, 0001213900-26-129176](https://www.sec.gov/Archives/edgar/data/1991592/000121390026129176/0001213900-26-129176.txt) | December 14 prospectus supplement for additional Class A shares underlying Series A and B warrants. The filing explains exercise-price and quantity adjustments following the 1-for-16 consolidation effective November 27. | Historical. Retain the warrant update, ratio, November 27 completion and all five original decisions. |
| [INNEOVA, INEO, 0001493152-26-056583](https://www.sec.gov/Archives/edgar/data/1933951/000149315226056583/0001493152-26-056583.txt) | Nasdaq notified the issuer on December 11 that it regained minimum bid-price compliance after ten consecutive qualifying business days. The 1-for-5 consolidation had already occurred on November 27. | Historical. Retain the compliance update, ratio, November 27 completion and all four original decisions. |

Both arrived as `needs_review` with a ratio and no future effective date. The original monitor displayed publication plus 15 minutes even on unresolved events. That produced apparent deadlines of 07:30:02 and 11:40:20. Neither was an actionable deadline. The repaired view suppresses historical, conditional and duplicate windows. A linked duplicate retains both proofs and the earliest clock. Separate records with the same issuer and action day retain an audit row.

### Measured clocks

| Event | Published | First receipt | Source archived | First analysis | First revision showing December 2025 | First possible NY4 commit |
|---|---|---|---|---|---|---|
| INEO | 07:15:02 | 07:15:50.711 | 07:17:00.560 | 07:17:18.905 | 07:23:45.684 | 08:56:10.080 |
| INLF | 11:25:20 | 11:26:02.973 | 11:27:02.493 | 11:27:30.290 | 11:37:04.532 | 11:27:58.779 |
| MEGL | 06:59:58 | 07:01:27.217 | Offline retrieval at 11:56:46.685 | None in session evidence | None | None |

| Event | Publication to receipt | Receipt to analysis | Analysis to first possible pilot commit |
|---|---:|---:|---:|
| INEO | 48.711 s | 88.194 s | 5,931.174 s |
| INLF | 42.973 s | 87.317 s | 28.489 s |
| MEGL | 89.217 s | Still pending after 2 h 28 min 32.783 s at the open | No decision to deliver |

The first verified NY4 fetch in the December 14 daily log completed its body at 08:56:05.870 and committed it at 08:56:10.080. A premarket analysis can therefore sit until that first fetch. The INLF stale revision first fits the 11:37:46.984 commit. Neither issuer had a numeric live score. The earliest decisions reported unavailable data, followed by `stale_or_missing_period` on the final revisions.

[Decision timing](timing.csv) joins 119 collector events to the retained pilot catalog by ID. For each immutable decision, it finds the first subsequent producer state whose accepted publication ID, report SHA-256 and state time all match a local commit. This measures delivery of a generation that **could** contain the decision. Earlier bodies rotate out. Only the retained catalog proves membership for all 119, including both December 14 notices. The change records the actual decision clocks present in each verified commit going forward. Blank times remain unknown. No latency is inferred from a rescore or an archive download.

## Genuine and late announcements

* [Magic Empire Global, MEGL, 0001493152-26-056578](https://www.sec.gov/Archives/edgar/data/1881472/000149315226056578/0001493152-26-056578.txt) schedules a 100-to-1 consolidation and adjusted trading on December 17. The priority-14 filing job was pending with **zero attempts** at the cut and again at the follow-up read. The time was lost between receipt and document dispatch. Earlier MEGL records refer to separate disclosures and supply no timely decision for this accession.
* The [April 10 annual report](https://www.sec.gov/Archives/edgar/data/1881472/000149315226016153/0001493152-26-016153.txt) confirms one four-to-one combination effective February 6, 2025. The February 18 start of adjusted trading does not count twice. The archived source existed by November 18. The saved history table had zero verified rows for this issuer. Recognizing that clause and using [the interim filing](https://www.sec.gov/Archives/edgar/data/1881472/000149315226054718/0001493152-26-054718.txt) yields a **conditional research score of 64.3 with three signals** and an ordinal of two. Its last source check on December 9 at 17:05:50.527 was older than four days. A fresh verification would have been necessary.
* MEGL required a passing decision strictly before 09:30. The retained decision set, evidence archive and review records contain no such opening decision or matching contract review. The notice mentions multiple share classes, so the single-class automatic terms check also declines it. The local evidence snapshot contained zero identity, borrow and eligibility rows despite current producer reports. Borrow, halt and SSR checks for MEGL never ran. A late rescore cannot establish clearance or reopen this window.
* [CYPH, December 9](https://www.sec.gov/Archives/edgar/data/1509745/000110465926135755/0001104659-26-135755.txt) was published at 07:05:35. The financial screen passed at 07:51:20.151. Prior-action verification remained unknown at the open. The first full research pass came at **14:22:32.358** with 65.6. That missed the opening research requirement even though it preceded the session cutoff. [OPTT, December 8](https://www.sec.gov/Archives/edgar/data/1378140/000149315226055850/0001493152-26-055850.txt) passed at 18:02:37.710 after a 16:05:39 publication outside the entry periods.
* The late Friday batch includes [Fulcrum's timing revision](https://www.sec.gov/Archives/edgar/data/1680581/000119312526494639/0001193125-26-494639.txt), [Kairos Pharma](https://www.sec.gov/Archives/edgar/data/1962011/000149315226056466/0001493152-26-056466.txt) and [Blueflare](https://www.sec.gov/Archives/edgar/data/1602409/000149315226056467/0001493152-26-056467.txt). These describe a 1-for-30 action effective after the December 14 close, a 1-for-10 action on December 21 and a 1-for-100 action on December 18 respectively. The latter two publication clocks were 17:15:22 on December 11. Fulcrum's was 17:10:47. First ledger receipt for all three was 19:01:03.892. The narrow parser still sends these mixed or incomplete terms to review. Friday after-hours publication does not qualify for a Monday restart.

The pilot policy remains unchanged. Regular-session time runs for 900 seconds from the earlier verified publication or receipt. Qualifying releases from 04:00 until the open require pre-open research and use the configured opening window, capped by the exclusive 15:30 limit or earlier close reserve. Replays keep the original clocks and append decisions. The Execution panel separates the research boundary, first observed pilot delivery and actual deadline.

## Financial evidence and backfill

Both padded and unpadded CIKs resolve to the right issuer. Both interim accessions were in the SEC submissions metadata before December 14. Neither December 14 Company Facts response contained the June 30, 2026 period. A fresh API response alone could still yield December 31, 2025. The two loss paths diverged before that fallback.

| Stage | INLF, CIK 1991592 | INEO, CIK 1933951 |
|---|---|---|
| Public availability | [September 24 at 17:18:05, 0001213900-26-103110](https://www.sec.gov/Archives/edgar/data/1991592/000121390026103110/0001213900-26-103110.txt) | [October 14 at 16:30:34, 0001493152-26-047032](https://www.sec.gov/Archives/edgar/data/1933951/000149315226047032/0001493152-26-047032.txt) |
| Extraction | EX-99.1 carries numeric facts. The 6-K cover supplies the units and contexts. Per-document parsing lost these tags. HTML fallback also misread 2025 comparative losses when the closing parenthesis occupied another cell. | EX-99.2 includes the contexts and the facts. A verified fact ledger already existed by November 24 at 06:13:55.085. |
| Harvest and cache | Priority 10, no harvest attempt, signal stuck at December 7. The work object and latest profile were absent, with no manifest card. The original loss was **before harvesting**. A history-search job is separate from the financial extractor. | Priority 200, last harvest November 24. The enhanced card and ledger already had June and 39.7. The four-day cache check correctly rejected the old source check. The fallback discarded the exhibit ledger **during refresh**. |
| December 14 | Five urgent lookup timeouts. The 11:37:03.029 API check produced a compact score record with no enhanced version. | Four urgent lookup timeouts. The 07:23:43.721 API check replaced the compact result with an API-only record. |
| Offline repair | **23.8, four signals**. The June 2025 comparative operating and net losses were $2,067,293 and $1,975,420. Cross-document tags and signed table values now agree. | **39.7, four signals**. The verified ledger survives an API refresh. |

The working collector contained both new financial needs. The exported needs and harvesting queue still held older signals. Replaying 1,004 needs on a copy of the 4,768-job queue added or updated 31 requests, including INLF and INEO. There were 927 never-attempted jobs in the original queue. Of the 3,181 compact scores and 3,002 enhanced cards, INEO was the only monitored overlapping pair with a strictly newer card period when both periods were known. This comparison cannot find missing profiles such as INLF.

[Financial queue and cache reconciliation](financials.csv) includes the union of queue, cached, profiled and monitored issuers. The monitored flag identifies the 1,097 collector issuer rows. A refresh request in this file is an offline queue change only. A processed job can still have stale or insufficient data.

[Interim backfill](interims.json) checks all 274 monitored issuers with a missing or pre-June compact period. Saved submissions exposed 43 tagged 6-K or 6-K/A filings since July 1 for 42 issuers. All 43 verified submissions yielded facts after the repair, versus 24 before the cross-document fix. The replay produced 1,289 fact records before reconciliation. It advanced 28 issuers to June or later. Of the 42 issuers, 13 produced numeric scores, 12 had too few signals, 10 still had stale or missing periods and 7 had unresolved conflicts. The other 232 had no qualifying tagged interim in their saved submissions. Untagged, PDF-only, later or missing reports remain outside this measured backfill. The four scores at or above 60 were MTEN, WCT, SOS and ZYN. None matched a newly scheduled decision in the reviewed interval.

The backfill records SEC acceptance, observation, document digest, CIK, period, locators, issue classes and unresolved conflicts. It uses the last recovery time as its cutoff and never substitutes the filing date for the time evidence was observed. INLF's interim was recovered after the live decision. INEO's older verified facts can be reproduced as of that decision but the source still required a freshness check. A reconstructed score never establishes a live pass.

The collector now exports recent needs separately, prioritizes unprocessed filings, joins submissions with financial text hits without replacing acceptance times, and checks a recent scheduled issuer's profile before the bulk manifest finishes. The harvester ranks tagged interim reports before its document cap. The importer verifies the ledger and API checksums, reconciles fresh API input with issuer facts, and keeps blocked conflicts and pending disclosures explicit. Failed imports back off individually. All changes require review and deployment to affect future sessions.

## Source coverage

### SEC current filings and index

The last successful stored daily index was December 3. Twelve reconciliation jobs since December 5 had zero attempts. The [December 4 master index](https://www.sec.gov/Archives/edgar/daily-index/2026/QTR4/master.20261204.idx) has 306 relevant filer rows and 304 distinct accessions including amendments. Fourteen were already recorded from the previous evening. All 304 are accounted for after the offline recovery. Subsequent daily indexes for December 7–11 returned HTTP 403 during the audit. December 14 was still in progress. Full index verification remains open after December 4.

[SEC accession reconciliation](sec.csv) starts at midnight Eastern on December 4. Overlapping retained polls supplied **2,049** distinct accessions, 1,356 in the 8-K family and 693 in the 6-K family. An additional ledger-only index entry had a conservative date-only clock. Seventeen accessions had additional filer CIKs. Those are retained separately without reassigning the ledger issuer.

| Disposition at the cut | Through December 14 | December 14 only |
|---|---:|---:|
| Collector marked complete | 1,628 | 96 |
| In ledger, document pending | 402 | 53 |
| In archived feed, absent from ledger | 20 | 1 |
| Union | 2,050 | 150 |

A timestamp watermark skipped late-listed accessions behind newer timestamps. The 20 absent entries comprised 14 8-Ks and six 6-Ks, including [December 14 accession 0001213900-26-129117](https://www.sec.gov/Archives/edgar/data/907654/000121390026129117/0001213900-26-129117.txt). Their archived observation and eventual retrieval remain distinct from an unknown original ledger receipt. The fix compares overlapping inventories by accession and retains the first receipt. Reconciliation now has a separate dispatch opportunity and a cursor for unresolved days.

All **422** pending or missing filings were recovered to the offline workspace from the original SEC archive, checked against accession and filer CIK, hashed and replayed. Of these, 387 had no match, 28 required review, three were historical, three were proposals or authorizations, and only MEGL was marked scheduled. The only split-language hit among the 20 missing entries was a contractual adjustment provision in Elong Power's December 7 filing. On December 14 the other pending hit was a Faraday risk reference. The 53 pending jobs included 52 without an attempt and one deferred by the collector deadline. Blank replay cells are collector-complete documents whose bodies were not independently re-extracted. No missing filing was inserted into the live ledger.

### Wires, exchanges and newsrooms

[Poll inventory](polls.csv) lists the archived evidence keys by digest and sample, clock range and overlap. [Wire coverage](wires.csv) reports the bounded inventories from Friday afternoon through the cut. A title scan alone cannot rule out split terms inside an unarchived article. All retained changed inventories since Friday at 15:59 were checked, with one preceding sample for each source. The 434 PRNewswire, 148 Business Wire and three GlobeNewswire inventories after that boundary contained 400, 388 and two distinct Monday URLs respectively. There were no additional split titles. Earlier SEC coverage uses overlapping samples and PRNewswire gap-boundary checks. The report does not claim continuous coverage of every response. Current feeds do not certify deleted or already displaced items.

* [All 46 open PRNewswire gaps](gaps.csv) span November 23 through December 14. The RSS inventory rolled past the previous watermark and page one of publisher recovery returned HTTP 403 for every open interval. The archived boundary samples yielded no URLs strictly inside those gaps. Friday's last gap was 16:33–17:28. Monday's were **07:56–08:00** and **08:56–09:00**. Coverage remains unknown inside each gap. Closing one requires a publisher inventory spanning both bounds and successful archived article analysis. Successful later checks do not close it.
* [Notices and cross-source matches](notices.csv) cover 43 persisted source receipts and two additional exchange inventory notices. Five PRNewswire and two GlobeNewswire market-news receipts match pilot URLs. Twenty-one exchange rows match only by ticker, action date and available ratio. Seventeen remain unresolved by that rule, including older baseline notices. A term match alone cannot prove that the exchange source itself reached the pilot. Seventeen publication clocks follow the corresponding receipt and are flagged as conflicts. All twelve NYSE rows lack verified publication times. Updates were never promoted to publication times.
* Blue Gold's ECA2026-934 was seen at 13:05:38.748 on Friday, before its displayed 18:00:25 publication clock. A 20-to-1 Blue Gold SEC record for December 15 has no ticker in the pilot and remains unlinked. The IGC listing likewise lacks a verified publication and a qualifying pilot match. ECA2026-932 and ECA2026-925 appeared in the retained Nasdaq inventory without corresponding durable source receipts. NYSE coverage is limited to the latest 100 listing rows and Nasdaq to its retained RSS inventory.
* [Issuer newsrooms](newsrooms.csv) show successful checks at CETX, CIGL, MDXH, OPNW and YMAT. Their last inventories had 10, 10, 20, 4 and 6 links respectively with no saved split hit. The saved state cannot prove continuous earlier newsroom coverage or the absence of changes between polls.

### Source-check failures

[Individual incidents](source-checks.csv) start at the logged failure time and end at the earliest subsequent archived sample available to this audit, or the last successful poll if no intervening sample was retained. These are recovery bounds. The exact outage start and first successful retry were not persisted for every failure.

There were 79 failures, including 35 SEC 6-K, 34 SEC 8-K, five PRNewswire, four 10-Q and one 20-F. Seventy-eight were logged as timeouts and one as a failed fetch. Seven additional checks exhausted the collector deadline. The old timeout label covered both remote requests and inventory archival, so the logs do not establish an upstream outage. Separately, 1,145 job deferrals exhausted the collector deadline, five reported timeouts and 457 research imports timed out. The earlier 15-second job budget could expire before an 18-second request timeout. The scheduler coupled source checks to routine work and priority alone did not guarantee service.

New checks track request, inventory and archive failures separately with the preceding verified watermark and restoration time. Source checks, urgent announcement processing, issuer history and daily-index work have bounded independent dispatch and share the existing SEC rate limit. The original attempt and retry controls remain. No production latency improvement is claimed without a deployed session.

## Verification and reproduction

The regression suite passed 395 JavaScript tests and 118 Python tests including the scanned-statement OCR case. The local registry validation passed. The separate SSI code scan could not run because `_system/scripts/scan_ib_gateway_clients.py` is absent from the base revision. The tests use archived or synthetic evidence. No broker connectivity, owner authorization or live trading test was attempted.

Run the archived case tests from the repository root with Node 24 and Python available. The original submissions, decision revisions, Company Facts responses and compact fixture ledgers live in [fixtures/dec14](../../fixtures/dec14). MEGL's prior-clause fixture is an excerpt with the full annual report's URL and digest. The MEGL decision in the test is a hypothetical reconstruction.

```text
node --test dashboard/cloudflare/test-reverse-split-dec14.mjs dashboard/cloudflare/test-rs-execution.mjs
python -m pytest -q _system/trading/tests/test_rs_dec14_audit.py dashboard/cloudflare/reverse-split-live/test_fundamental_filing.py
```

The larger audit scripts accept a directory of read-only exports and an independent output directory. They use no network or service credentials. From this directory run `node reconcile.mjs INPUT OUTPUT` and `node interims.mjs INPUT OUTPUT`. Only derived evidence is checked in for the broader universe. The full private working exports and bulk SEC archives are required to regenerate those files.

| Saved input | Contents |
|---|---|
| `older.json`, `monitor.json`, `traces.json`, `timing.json` | Filing ledger, collector jobs, source health, gaps, issuer cache keys, score and need rows, source alerts, event payloads and immutable decision times. Preserve JSON payload columns as strings. |
| `operations.json`, `publications[-DD].jsonl`, `events[-DD].jsonl` | Retained pilot catalog, accepted upload receipts and local feed fetch records. Unsuffixed logs are December 14. |
| `*-poll-N.json.gz`, `*-bridge-N.json.gz`, `04.idx`, `collector.log` | Verified poll objects with key, archive time, source ID and items, the SEC daily index and timestamped source incidents. |
| `sec/ACCESSION.txt`, `retrieval.jsonl`, `cached/SHA256` | Complete submissions, per-accession SHA-256 with retrieval time and digest-addressed SEC submissions and Company Facts. |
| `manifest-latest.json`, `queue.json` | Enhanced coverage cards and original financial work queue. |

Before relying on production coverage, verify a deployed shadow replay against the listed accessions, recheck the outstanding daily indexes, and obtain publisher-authorized archive evidence for the PRNewswire intervals. Require actual per-decision receipts and dated local evidence before attributing a timely pass.

## Follow-up on the six December 7–14 exceptions

The supplemental review through 13:19 Eastern prompted additional checks of saved receipts and jobs. The original tables retain their earlier cut. The figures below distinguish first publication, observation, and later recovery. Neither a reconstructed score nor a successful repair establishes timely local eligibility.

| Case | Evidence and prevention |
|---|---|
| MEGL | Job `filing:0001493152-26-056578` was still pending with zero attempts at 13:55 Eastern. A dedicated filing consumer now treats the whole eligible pre-open period as urgent. This also applies to a late-listed filing behind the watermark. The reconstructed 64.3 cannot create a new window. |
| CYPH | The [timing ledger](timing.csv) records the first SEC analysis at 07:11:30, score at 07:51:20, first pass at 14:22:32 and pilot receipt of that pass at 14:24:18 on December 9. The automated history job was created at 07:11:30 and completed at 14:34:30, **after** the separate reviewed pass. The archived 10-K for the same CIK under LPTX, accession 0001410578-25-000454, yields one completed action on June 21, 2023. History now starts before financial retrieval. Current searches, pending history documents and subsequent rescoring receive dedicated turns ahead of stale work. Backoff and proof requirements remain in force. |
| OPTT | The December 8 filing at 16:05:39 was outside the session. The next morning's observation has no entry window. |
| ZCMD | Page 12 of a captured PRNewswire inventory contained [the release](https://www.prnewswire.com/news-releases/zhongchao-inc-announces-1-for-83-share-consolidation-302961258.html) at 08:00 on December 9. Its retrieval at 09:16:58 on December 10 covered a different gap. The body attempt returned HTTP 429. The repair reads every headline on retained verified pages, records incomplete leads and queues the article separately. The 07:55–08:00 interval remains open. |
| CENN | The December 10 RSS excerpt carried the ticker but lacked an issuer binding and complete terms. The saved SEC ticker map contains CIK 1707919. The original lookup error was not retained on the event. The new path retries missing identity, records the map and submissions evidence, and keeps incomplete terms blocked. |
| BGL | The archived Class A clause identifies BGL. The restored symbol matches ECA2026-934 by ratio and action date. The separate BGLWW listing still requires security evidence. Neither the conflicting exchange clock nor the single financial signal is repaired by a ticker match. |

The PRNewswire replay verified 14 page digests and 1,400 inventory entries from the retained December 10 capture. Five headlines matched, including ZCMD. Only a complete interval inventory and archived article analyses can resolve a gap. A missing or inaccessible page remains a coverage risk. A slow source can still consume the window.

The [regression tests](../../../test-reverse-split-omissions.mjs) use a reduced inventory fixture and saved issuer records. The ZCMD fixture records the SHA-256 of the full archived page separately. Replay the tests from `dashboard/cloudflare` with `node --test test-reverse-split-omissions.mjs test-reverse-split-dec14.mjs`.
