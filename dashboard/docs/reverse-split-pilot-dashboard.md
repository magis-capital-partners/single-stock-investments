# Reverse-split pilot dashboard

Open **Strategies → Reverse-split short → Execution**. The screen answers three questions in order. Is the one-name pilot armed? Which checks are still waiting on evidence? What did IBKR confirm about any resulting orders and shares?

The pilot uses the pinned live account ending in 5366 and the registered client 60. The approved test has a $2,500 sizing ceiling, one name and a same-session cover. The historical research strategy, shadow cohorts and supervised paper account keep their existing records and time horizons.

## What the Execution tab shows

| View | What to look for | Source |
| --- | --- | --- |
| Pilot status | Dated report, arm state, notional cap, count of recent announcements, live order count and short shares | Masked NY4 configuration and read-only SQLite journal |
| Entry checks | Feed freshness, current reviewed identities and borrow rows, verified halt and short-sale restriction clearance, shared-account safeguards and arm status | NY4's local operations receipt, evidence file, configuration and guard paths |
| Feed timing | Saved state, upload completion, NY4 receipt and observation. The stacked bar divides age between those steps and shows the 120-second limit | Box R publication receipt and NY4 downloader metadata |
| Announcements | Names still inside the entry window, announcement time, first receipt, effective date, score and research outcome | Box R's saved operations proposals, measured at the NY4 report time |
| Live ticket | Refusals, submission, cancellation request, cover trigger and final broker position. Open orders and fills carry the RS ticket reference | Owned ticket journal on NY4 |
| Paper sessions | The existing paper order, fill, position and P&L view, expandable on demand | Existing authorized paper snapshot feed |

All displayed timestamps are Eastern. A dated report stays visible when a subsequent read fails or the report ages past 120 seconds. The top bar then says **Last NY4 report** and shows its time. A recent report can contain stale inputs, so each freshness check has its own state. Evidence counts across names show coverage. Qualification requires all checks to agree for the same instrument. A blank position count means a broker position has yet to be reconciled.

The owner-only GET endpoint reads one small report from the private RS evidence bucket. The exporter samples existing files over an explicitly authorized maintenance connection. Its report contains the masked account, bounded rows and only the timestamps and ticket fields used by the view. The first report is a dated snapshot. Recurring publication requires the delivery work below.

## Next visualization increments

| View | Interaction and data needed | Acceptance check |
| --- | --- | --- |
| Session freshness | Select a trading date. Plot producer-state age and receiving age across the full session, with separate save-to-upload and upload-to-receipt series. Show p50, p95, max, expected and observed sample counts. Selecting a point over 120 seconds opens the original clocks and the recorded cause. | Recalculate all statistics from the saved observation log. For a missing upload acknowledgment, mark the split unavailable. Display source gaps as gaps in the plots. |
| Candidate audit | Search ticker, issuer, SEC CIK or date. Filter by no score, rejected, expired, research pass and locally eligible. The detail opens the split ratio, effective terms, document fingerprint, prior splits, financial period and score factors. It shows each identity, borrow, halt and SSR source, its age and why the candidate could or could not proceed. | Selecting any decision reproduces the sources and clocks available when it was made. Historical rows never appear as current opportunities. |
| Order and exposure | Select the actual ticket to view contract qualification, quote, sizing limits, exact-size margin preview and position guard. Draw short fills, remaining quantity, cancel confirmation, cover fills and signed net shares as a step chart. | Reconcile filled shares by side. A terminal cover becomes **Broker confirmed flat** only when the owned journal and broker position agree. Unconfirmed cancels remain visible. |
| Execution quality and costs | Compare fills with the saved bid, ask, midpoint and submission limit at decision time. Show slippage in cents, dollars and bps, liquidity, time to fill, commissions, borrow estimate and posted charges. | Partial fills use share-weighted prices. Keep missing marks blank. Estimate and charged fees have different labels. All verified fills reproduce the saved cash ledger. |
| Coexistence and reconciliation | Show the four protected executors' last read-only heartbeat checks, SPX entry reservation state at the pilot check, RS margin preview and subsequent Flex reconciliation. | Label checks with their timestamps and sources. Publish a closed ticket summary only once the relevant evidence can be reproduced. |

Publish a compact report through a scoped, authenticated upload path at a material change, such as dispatch, refusal, fill, cancel, flat confirmation or fault. Add a one-minute maximum heartbeat during a manually approved observation window if the owner wants real-time idle confirmation. Preserve later publication checksums and session aggregates for history. Scope the publisher to RS telemetry and monitor its upload acknowledgments. The live runner's order and protection logic operates from local evidence and its own journal.

## Cloudflare budget

- The new report page has zero D1 reads and writes. It polls only while visible, every 30 seconds. A 6.5-hour session is at most 780 report reads per continuously open viewer plus manual refreshes. The page reuses the existing private R2 bucket.
- Paper data uses the main SSI D1 database. It loads after expansion and reads every five seconds while a paper run is active and every minute after it ends. Each existing read fetches up to 25 session entries and one report by key. Use D1 query metadata to measure rows scanned before changing the cadence again.
- Keep raw receipts, logs, quotes and broker evidence in the existing durable file stores. Read compact current views and per-session aggregates. Add any future cross-session D1 index only if a measured lookup requires SQL. Write only changed summary rows and use a key and an index matching the query. Count the extra writes from maintained indexes.
- Cloudflare Workers Free includes 5 million D1 rows read and 100,000 D1 rows written per UTC day across the account. A database has a documented 500 MB Free size limit, with 5 GB total account storage and up to ten databases. The account-wide quotas reset at 00:00 UTC. SSI's deploy guard defers D1 stages above 3.5 million reads or 70,000 writes, with headroom for other producers. [Cloudflare D1 limits](https://developers.cloudflare.com/d1/platform/limits/) · [D1 pricing and row accounting](https://developers.cloudflare.com/d1/platform/pricing/)
- Check database byte sizes and the guard's defer messages alongside Cloudflare's row metrics. SQL execution counters measure rows scanned and changed. Database size measures tables, indexes and storage overhead. One meter can reach its limit while the other has headroom. [D1 metrics and analytics](https://developers.cloudflare.com/d1/observability/metrics-analytics/)

Use the existing SSI tab as the shared workspace. A standalone, file-based preview gives the owner a dated capture while Pages is deploying. A separate Cloudflare app on the same account would still share D1 allowances and require its own private access and deployment checks.
