# SSI Fund Letters split and D1 recovery plan

## The outcome

Create a dedicated Cloudflare Free D1 for all Fund Letters records and a compact replacement D1 for the rest of SSI. Keep the authenticated Fund Letters reader, owner editor and release pipeline working at their existing URLs. Move both the Pages dashboard and signed market-risk Worker to the compact SSI database. Keep the original combined database and the private source archive available for rollback.

Suggested names for approval are `single-stock-investments-fund-letters` and `single-stock-investments-recovery-20261129`. Record the actual database IDs and previous production deployment IDs in the operator’s private execution log. Use the repository’s normal review, merge and deploy gates.

## Why this split

| Read-only measurement | Result | Implication |
|---|---:|---|
| Original SSI D1 file size | 501,424,128 bytes | Above the Free per-database cap |
| Fund Letters tables | 13 tables, 113,732 rows, 133,173,779 bytes of column data | Move the complete product, including review and publication history |
| Realized-history page data under the current retention policy | About 119 MB compared with 275 MB stored | Apply the existing retention to the dashboard copy |
| SSI data after ordinary realized-page pruning and Fund Letters separation | About 161 MB of column data before indexes | Measure the restored database and verify it stays below 250 MB |
| D1 databases in the account at inventory time | 2 | Both new databases can coexist with the combined rollback database and the reverse-split database |

Measurements come from the November 29, 2026 read-only inventory and can change. A later read showed 501,653,504 bytes and 5,600 rows written in the preceding 24 hours, with the Portfolio book still at November 25. Treat the old database as mutable before the cutover. The current Cloudflare Free D1 limits are ten databases, 500 MB per database and 5 GB total storage. The 5 million read and 100,000 write allowances are account-wide per UTC day, with index writes counted. Allow several quota windows for the import and for catch-up work. An account with available storage can still be out of writes that day. [D1 limits](https://developers.cloudflare.com/d1/platform/limits/) and [D1 pricing](https://developers.cloudflare.com/d1/platform/pricing/).

## Storage and access design

| Location | What goes there | Access |
|---|---|---|
| Pages `DB` and market-risk Worker `DB` | The compact SSI replacement, with Portfolio, owner allocations, order and audit state, realized history, preferences, borrow and market-risk data | Existing authenticated paths and signed ingest policies |
| Pages `FUND_LETTERS_DB` | The complete `fl_*` database, including published and unpublished revisions, evidence, review decisions, dates, release history and settings | Cloudflare Access. Reader and owner permissions remain distinct |
| `PRIVATE_ARTIFACTS` in `single-stock-investments-private` | Fund Letters originals under `fund-letters/source/`, private portfolio and sleeve evidence, and other protected archive material | Existing private bucket and application bindings |
| Original `single-stock-investments` D1 | The last combined database, sealed as the rollback target | Existing approved operators and rollback bindings only |
| Eligible public output | Selected public filings, issuer announcements, split dates, source links, and reviewed aggregates | A curated publication path with a source and redistribution check |

Fund Letters includes private derivative text and review history as well as the originals. Account-level positions, trades, orders, ownership, realized P&L, access identities, operational secrets and restricted licensed inputs also need protection. Keep credentials in secret stores. Review and sanitize any logs that might contain credentials before granting access or publishing a summary.

This project splits D1 data. Making R2 objects public does not reduce the storage bill. Existing Fund Letters R2 references use content hashes and can stay in the private archive during the move. For the separate R2 cost review, preserve active `financials/work/` checkpoints and current recovery evidence. Measure recoverable `financials/http/` cache objects, retired work files and closed-day `collector-dashboard/operations-audit/` journals individually before proposing expiry. Confirm that an original and any active pointer survive a sample restore. Cloudflare’s R2 Standard allowance is 10 GB-months, one million Class A requests and ten million Class B requests across the account. [R2 pricing](https://developers.cloudflare.com/r2/pricing/) and [R2 lifecycle behavior](https://developers.cloudflare.com/r2/buckets/object-lifecycles/).

## Assign the work

- **Codex or Grok as implementation owner.** Use one isolated checkout and one integration branch. Review the prepared split code and run the tests. Generate the two private restore bundles, then maintain a short execution log with completed checks, pending actions and exact commit IDs.
- **The other agent as reviewer.** Independently check the database and publisher map, privacy rules, restore counts, binding changes, quota estimate, and rollback procedure. Review the branch and report actionable differences. Use synthetic data or aggregates in agent prompts.
- **Drew as production approver.** Name the operator and exact account and database targets. Approve the private source export and staging writes as one scoped change. Approve the binding changes, deployment and Flex replay after the two databases have passed verification. Approval to retire the combined database comes after the observation period.
- **One production operator.** Use a single named operator for export, import, variable changes, deployment and rollback. Claim the step in the execution log before starting so both agents never run imports, change variables, or rerun the Flex publication at the same time.

## Phase 1. Prove the bindings and release paths

1. Review the split on [codex/ssi-fund-letters-d1-split](https://github.com/magis-capital-partners/single-stock-investments/tree/codex/ssi-fund-letters-d1-split). Record the tested commit. The branch builds on the recovery implementation originally pushed at `9dcf94ad62a9`. Confirm the current default branch, Cloudflare account and plan, both old production `DB` IDs, Pages production deployment ID, Worker version and private R2 binding. Use pinned Wrangler through its JavaScript entry point on Windows. Use read-only metadata and status summaries.
2. Trace `dashboard/functions/api/fund-letters.js` for authenticated reader actions, owner originals, drafts, edits, review, publish and rollback. Both the read and write paths must select `FUND_LETTERS_DB`. The owner session’s portfolio ticker lookup remains on `DB`. Keep original sources on `PRIVATE_ARTIFACTS` and preserve Access, private response headers, owner checks, same-origin write checks and the fund-letter exposure audit.
3. Trace `_system/scripts/auto_fund_letters.py` and `_system/scripts/sync_fund_letters_release.py`. Both must resolve the same binding. Require the explicit target UUID for remote writes, include that UUID in the existing progress ledger, and fail closed if a combined-database release config points at the split dashboard database.
4. Confirm the Pages action generates its config from `CLOUDFLARE_D1_DATABASE` and the optional `CLOUDFLARE_FUND_LETTERS_D1_DATABASE`. Both names must resolve to existing distinct IDs. The market-risk Worker receives only the SSI `DB` binding. Check the repository-level and environment-level variables together. Reverse-split borrow sync and stock-research refresh also read `CLOUDFLARE_D1_DATABASE`, so an environment-only override could leave those jobs on the old database. Match their resolved targets to the intended dashboard DB before releasing the cutover.
5. Stage the dedicated schema from the canonical `0023_fund_letters.sql` and `0026_fund_letter_entities.sql` migrations. Carry both views, all indexes, the revision self-reference, and all thirteen letter tables. Keep the migration ledger aligned with the committed files. Use the canonical migration filenames for future Fund Letters migrations. Keep the letter schema empty in the new SSI database for compatibility with existing SSI migrations, with a marker that rejects Fund Letters traffic when its new binding is missing.
6. Verify the ordinary unsplit development route and the new two-database route using synthetic fixtures. Use distinct fake databases to catch wrong-target reads or writes.

## Phase 2. Capture and package the data

1. Review the source D1 size, today's account-wide reads and writes, other active publishers, and Pages deployments in flight. Schedule a quiet export window. Native D1 exports can briefly block requests. Store the capture in a restricted directory outside Git, synchronized folders, CI artifacts and agent uploads. Record capture time, source UUID and a local checksum.
2. Export the original combined database once with pinned Wrangler. If native export fails, use consistent per-table exports with a schema and migration ledger. A bounded SELECT export is a fallback only if it preserves stable ordering, SQLite types, exact values and a consistent source snapshot. Do not use production credentials or data with a third-party service. [Cloudflare D1 export and import guidance](https://developers.cloudflare.com/d1/best-practices/import-export-data/).
3. Run the repo’s local preparation tool from the split branch.

   ```powershell
   python -m _system.scripts.prepare_ssi_d1_recovery --source $sourceSql --output $protectedBundle --split-fund-letters
   ```

   The completed bundle should contain a root manifest pointing to the `dashboard` and `fund-letters` component manifests. Verify both restored SQLite sizes, the SQL-part hashes and the estimated write budgets. The dashboard component runs the existing retention and preserves the latest complete IBKR book. The letter component carries every letter row. Revision parents load before children across parts. Large cell values must survive byte-for-byte.
4. Validate each component by restoring it from scratch. Compare row counts and row content locally, verify migrations and foreign keys, and confirm the dashboard retains its latest complete book and recent nonces. Check the dedicated store’s published pointers, draft and review counts, previous-revision links, active resolver and theme settings, letter views, and original-source availability. Verify that it contains only the expected Fund Letters application tables.
5. Pause and report if the source capture or restore is incomplete, a single component exceeds its target, cross-component dependencies appear, or the private source cannot be verified. Keep any new export distinct from the existing bundle and its import ledger.

## Phase 3. Import and verify the staging targets

1. After staging approval, create the two approved databases under the selected Free account. Record their UUIDs. Compare both staged UUIDs with each other, the source UUID and the reverse-split UUID before any writes. Confirm the staged databases are empty and unbound.
2. Use an approved account-scoped D1 write credential for the numbered SQL imports. The existing Fund Letters sync documents a 401 on Wrangler bulk import with this account’s OAuth session. Test the approved import method on a disposable synthetic fixture before sending production data. Keep the OAuth query-path publisher for routine letter publication where already supported. Never pass a credential to an agent in chat.
3. Import one verified SQL part at a time with the correct name and UUID. Check the last committed part through `_ssi_restore_parts` before retrying an ambiguous response. Verify that the marker count and highest part match the component manifest. Estimate indexed writes, observe actual quota use, and pause below the existing 70,000-row guard so concurrent services retain headroom. Resume after 00:00 UTC when needed.
4. Check both D1 file sizes after import. Verify the exact migration sets and run `PRAGMA foreign_key_check` on both. Verify `fl_idea_tickers` and `fl_themed_ideas` in the letter database, and compare all thirteen table counts, published and draft counts, source availability, and publication/review state. Verify that the dashboard has the required letter-routing marker, an intact latest book, active realized history, command state, and nonce coverage.
5. Reconcile the source against the staging boundary just before switching. Coordinate a short freeze on editorial updates and automated release publication. A long import may require a final incremental reconciliation or a new capture if either source changed. Confirm that no portfolio publisher or command ticket spans the cutover. Check for outstanding workflow runs and confirm which commit they will deploy.

## Phase 4. Release and test production

1. After cutover approval, record the previous GitHub variable values and Cloudflare deployment versions. Use the existing production workflow and the normal merge gate. Open the production PR only after the staging evidence is approved, because eligible agent branches can merge automatically. Keep all deployment gates and privacy tests active. Configure the repository and environment variables consistently with the staged UUIDs and update the Fund Letters publisher’s private Wrangler configuration before resuming scheduled publication.
2. Verify three bindings after release. Pages `DB` and market-risk `DB` both use the compact SSI target. Pages `FUND_LETTERS_DB` uses the dedicated target. Verify the resulting deployed versions through Cloudflare separately from the GitHub job’s completion status.
3. Check that anonymous access is denied. Verify the reader can browse published list, search, company, period and letter detail routes, and is denied raw originals, reviews, drafts and owner writes. Verify the owner can view originals and edit a controlled canary in the dedicated DB. Check that the Portfolio API, owner session’s Portfolio lookup and market-risk health still work. Check status, booleans, and aggregate counts only.
4. Compare the old D1 and both new D1s. The letter marker on the replacement must block fallback if the dedicated binding is accidentally omitted. A synthetic editor write must go only to the dedicated database. A publisher canary must target the same named database and UUID as Pages. Allow live write canaries only under the cutover approval.
5. After the binding verification, recover the November 27 book once if it is still missing. Check the selected Flex statement’s exact dates and the existing 30-hour guard. If needed, obtain a verified dated Flex report over the approved HTTPS path. Avoid the broker Gateway, ThetaData, systemd changes and outbound accounting email. Verify the resulting complete book and matching immutable evidence by dates and counts. The final recovery steps are in the [capacity recovery runbook](ssi-d1-capacity-recovery.md).
6. Watch the next normal Flex publication, Fund Letters publication, nightly D1 maintenance, and daily account storage and quota. The independent maintenance job remains on the dashboard DB. Add a storage check for the dedicated Letters DB and review the storage trend. Keep the original combined database available while these checks run.

## Rollback decision tree

- **Bindings are wrong or nobody can authenticate.** Freeze publication and editor writes. Restore the recorded Pages deployment and both variables. If the market-risk Worker also changed, restore its recorded deployment and verify both active `DB` IDs. Confirm that all publishers resolve the intended targets before they resume.
- **Only Fund Letters fails after the switch.** Keep Portfolio on the verified replacement if healthy. Coordinate a Pages-only rollback of the letter binding to the original combined D1, treating that database as a read-only recovery source while it remains over capacity. Reconcile anything written on the dedicated database before reverting an editor or publisher. A temporary redirect or read-only stand-in requires its own verified approval.
- **A target has accepted new writes.** Preserve and reconcile those records and immutable R2 receipts before pointing a writer back. Record which writes were already accepted so retries do not duplicate them.
- **A staged import fails.** Keep the previous production bindings in place. Safely resume from the part markers when the source, target UUID and manifest match. Discarding a partial target or the original database is a separate destructive operation.

## Completion checklist and evidence

Report both target names and verified binding matches, account database count, file sizes, component table and migration counts, last successful part, source/export time, latest complete Portfolio session, authenticated and unauthenticated smoke-test statuses, first normal publishing results, and the merged commit and deployment IDs. Keep private row contents, originals, trades, positions, P&L, account identifiers and secrets out of the report.

A successful branch push or local restore is evidence for the code and procedure. Production completion requires all three live bindings to match the verified databases, both publication paths to work, and the observation cycle to finish. Keep access changes and any R2 expiry review on their own approval and execution paths.
