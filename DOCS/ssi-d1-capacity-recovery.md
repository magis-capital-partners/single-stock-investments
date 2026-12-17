# SSI D1 capacity recovery

Use this procedure when the Free-plan D1 database behind the SSI dashboard stops accepting writes. The existing database is the rollback target. The replacement starts with the verified application data and stays on the Cloudflare Free plan.

## Confirm the incident and agree on the changes

- Confirm the account, plan, database name and UUID, and current Cloudflare D1 limits. On Free, the per-database limit is 500 MB, the account storage limit is 5 GB, and an account can have up to ten databases. Reads and writes have separate account-wide daily quotas of 5 million and 100,000 rows. Quotas reset at 00:00 UTC. Check current account usage and allow for other database writers before staging. [D1 limits](https://developers.cloudflare.com/d1/platform/limits/) and [D1 pricing](https://developers.cloudflare.com/d1/platform/pricing/).
- Use read-only metadata and aggregate SQL. Check the latest complete IBKR book by selecting the latest complete `source='ibkr'` run ordered by `as_of DESC`, then reading `json_extract(completeness_json,'$.session_date')`. `portfolio_flex_sessions` describes a different record type. Check `prune:last_date` in `ops_state`. A D1 `7500` error needs its message to distinguish the database cap from the daily quota.
- Record the deployed Pages ID, the signed market-risk Worker version, and both live `DB` bindings. The Deploy Dashboard action generates both Wrangler configurations from the same database lookup. The production job selects the name with `CLOUDFLARE_D1_DATABASE` in its `cloudflare-pages` environment. A developer's `_cf_project/wrangler.jsonc` is generated output. [Pages Wrangler configuration](https://developers.cloudflare.com/pages/functions/wrangler-configuration/).
- Look for pending and in-progress Deploy Dashboard and Maintain Dashboard D1 jobs. Use an agreed quiet window for the source export. Check the account's scheduled publishers and require a current reconciliation of the command-channel ledger before cutover. Confirm there are no pending, claimed, previewed or approved tickets or producer updates that could be split between databases. Use D1 aggregates and the existing private ledger for this check.
- Get separate written approval for staging the named replacement and for changing the bindings, deploying, and replaying the book. Use the normal merge gate for an approved merge. Removal of the rollback database is a separate decision.

All SQL files, replay material and underlying API responses belong in a protected directory outside every checkout, synchronized folder, artifact upload and share. Log dates, counts, sizes, statuses and sanitized errors. Use the project's pinned Wrangler JavaScript entry point directly to preserve arguments on Windows. Authenticate with the approved Cloudflare identity and scope.

## Export and prepare

Run from the repository root with the correct Cloudflare account selected in the environment. In these PowerShell examples, set the private directory to a location accessible only to the operator and the approved system accounts.

```powershell
npm ci --prefix dashboard/cloudflare
$wrangler = 'dashboard/cloudflare/node_modules/wrangler/bin/wrangler.js'
$sourceDb = 'single-stock-investments'
$privateDir = '<protected local directory>'
$sourceSql = Join-Path $privateDir 'ssi-source.sql'
$bundle = Join-Path $privateDir 'ssi-restore'
node $wrangler d1 info $sourceDb --json
node $wrangler d1 export $sourceDb --remote --output $sourceSql
python -m _system.scripts.prepare_ssi_d1_recovery --source $sourceSql --output $bundle
```

Check the exit code after each command. Use a fresh path for each capture. The export can block other requests to the source database, including reads. If the full export fails, try a schema-only export and per-table data exports to the same protected location. Check that each captured table is from the same quiescent source and retain the `d1_migrations` ledger. If native export is unavailable, use read-only SELECTs with stable keyset pagination, a strict per-query result budget and explicit row counts. Preserve SQLite types, nulls and exact text or BLOB values. Reconcile row counts and snapshot consistency before producing the SQLite-compatible input. Stop if the fallback cannot preserve those properties. [D1 import and export](https://developers.cloudflare.com/d1/best-practices/import-export-data/).

The preparation tool applies the repo migrations and retention policy locally. It preserves all tables outside that policy, the current realized history, the latest IBKR book, and recent replay guards. It reports row counts and approximate column-value bytes by table. Indexes and page overhead are included in the separate SQLite file-size estimates. A verified restore must fit below 250,000,000 bytes. If `inventory.json` is produced instead of `manifest.json`, review the inventory before proposing any additional retention. Use only a bundle with a manifest and verify each part's SHA-256 in the protected directory before uploading it.

## Stage the replacement

1. After staging approval, verify the intended new database name is unused, the account has a Free database slot, and the old database and the replacement will both fit. Create only the named replacement with `node $wrangler d1 create $stageDb --location=enam`. Record its UUID and confirm it differs from the source UUID. Use `d1 info` and the new UUID in the generated migration config.
2. Confirm the target begins empty. Load the numbered SQL files in order with `node $wrangler d1 execute $stageDb --remote --yes --file $part`. Run one file at a time. Before each part, use current UTC account usage and the manifest's estimated writes to stay below the repo's 70,000-row write guard, with room for the rest of the account's producers. Pause at a quota, oversized file or write error. Recheck actual usage and the last committed part with `SELECT MAX(part) FROM _ssi_restore_parts` before continuing after an interrupted import. Part 001 creates that table and includes its own marker.
3. Check that the highest committed part equals the manifest's part count. Confirm the D1 migration history matches the manifest, then run `d1 migrations list` against the replacement using the repo's migrations directory. Apply any newly approved migrations before cutover and repeat the checks. Compare table counts, the latest IBKR session and its aggregate book subqueries, active realized-generation references, recent nonce counts, preference rows, and command/ticket state counts. Run `PRAGMA foreign_key_check`. Verify remote size, current write headroom and schema suitability for both readers. Keep the staging target unbound until those checks pass.
4. A fresh source export can be required if the old database accepted any writes since the first capture. Compare read-only D1 and private ledgers, including command-channel state, newer sessions, publication activity, settings and nonce changes. Ensure the source and staged replacement agree for the cutover boundary before setting the production variable.

The part markers contain integers only. Keep them for audit until the replacement is fully verified. The bundle loads large SQLite values in small SQL statements and restores their original bytes. Do not combine files or run multiple imports in parallel.

## Cut over and replay

1. Confirm cutover approval, the previous Pages and Worker deployment IDs, the old binding UUID, and the verified replacement UUID. Pick a quiet window with no SSI publish or command work in flight. Set `CLOUDFLARE_D1_DATABASE` to the staged database name in the existing `cloudflare-pages` environment. Run the existing Deploy Dashboard workflow on approved `main` with the incident reason. Keep the normal gates and verify the job built both binding configurations for the staged UUID before going live. A deploy changes the Worker and Pages sequentially, so prohibit book replay and human ticket activity during that interval.
2. Confirm both active bindings point to that same replacement. Verify the signed market-risk route's deployment and the authenticated Portfolio book, using only status, as-of dates and counts in any output. A successful Pages deployment alone does not prove its data is current.
3. For the November 2026 incident, verify the chosen Flex XML statement's `fromDate` and `toDate` both identify 2026-11-27 and its file age is within 30 hours. The NY4 publisher chooses the newest positions file among the recent dated runs. Check which file it will choose before invoking it. If the guard has expired, fetch only the approved dated positions statement through IBKR Flex HTTPS and check the returned dates before installing the fresh copy. A local run-date argument can name an output directory without changing which dates a saved Flex query returns. Preserve the original evidence and timestamps. If IBKR cannot return that dated report, stop and report the missing replay source.
4. After the cutover is verified and the replay approved, run `/home/spx/bin/publish-flex-book.sh` once through the existing NY4 access path. A zero exit code can also mean the script found nothing to publish. Confirm an HTTP success, a complete `source='ibkr'` run for 2026-11-27, the matching evidence object in the existing private R2 bucket, and the Portfolio API showing the same session. Compare the session and counts without downloading or displaying the evidence. Verify the next normal scheduled publication when it occurs.
5. The replay uses Flex over HTTPS and the existing signed ingest only. Keep the live SPX system, Gateway, ThetaData, systemd, credentials and accounting email job out of this recovery.

## Ongoing maintenance and rollback

**Maintain Dashboard D1** runs daily at 00:17 UTC. It uses the same active database name and queue as Pages and runs the existing once-per-UTC-day pruner. Pages still covers an outstanding retention pass and retries any D1 deploy work deferred for that UTC day. At 400,000,000 bytes, the maintenance job surfaces an error and a run summary. At 500,000,000 bytes, it reports the capacity block without trying retention writes. Check the size trend and account quota before selecting any additional retention. A physical database file can stay large after rows are deleted.

If either new binding, API or producer verification fails, pause replay and reconcile writes accepted after the binding change before reverting. An approved rollback restores both Pages and the Worker to the recorded old binding and resets `CLOUDFLARE_D1_DATABASE` so future deploys and retention agree. Restore both services via their recorded deployment versions or the existing deployment workflow, then verify their actual UUIDs. The prior over-cap source provides the last known read state. Keep any writes and immutable replay evidence already accepted by the replacement for reconciliation before resuming publication. Keep the old database through verification of a normal ingest cycle and a separate decision on retirement.
