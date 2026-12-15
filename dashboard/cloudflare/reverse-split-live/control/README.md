# Reverse-split checkpoint recovery

## What runs where

The retention planner and the collector's background prune task read the verified backup proofs. A reference to a part, a block index or a base reserves the whole generation. The production adapters expect at least one proof. A missing or unreadable inventory, invalid reference or incomplete proof stops removal. A deferred prune can leave an unreferenced object in storage. Monitor `checkpoint_prune_deferred` and retained bytes. Reconcile any leftovers separately.

The control database journal is a separate, opt-in change. `checkpoint-journal.sql` belongs only in the control database that owns `rs_state.collector_checkpoint`. Keep it out of `migrations/`. The collector also applies that directory to its local research database. Deploying the Worker alone does not install the journal.

On install, the SQL records the current and preceding generation plus their named bases if available. Each subsequent successful pointer advance records a receipt in the same transaction. The receipt omits the redundant previous pointer and keeps the base, block list, part sizes, digests and other restore fields. Entries are append-only under normal SQL writes. An administrator with schema permissions can still change the protections. A journal entry alone cannot restore missing bytes. It does not authorize deletion or certify that a restore succeeded.

## External receipt archive for the persistent collector

Set `RS_CHECKPOINT_RECEIPT_BUCKET` in the protected collector runtime environment to a separate, private R2 bucket. Disable managed public access, custom domains and public bindings. Restrict collector access to the required object operations and keep bucket administration separate. Apply an [indefinite bucket lock](https://developers.cloudflare.com/r2/buckets/bucket-locks/) to `v1/` before the first write. Verify the storage policy, an exact readback and denial of overwrite and deletion in isolation. Check the JSON success field even on HTTP 200. Leaving the variable unset disables external writes for local fixtures and rollback. Leave **checkpoint-journal.sql disabled**. Neither the new writer nor the receipt reader requires a D1 migration.

For each generation, the collector performs the following steps.

1. Reconcile the last confirmed pointer, its fallback and both bases. A restart or a lost pointer reply can leave an incomplete confirmation. Resolve it using only the committed lineage. Older generations outside this chain have no automatic backfill.
2. Upload the snapshot parts and index. Write a canonical gzip receipt to `v1/prepared/<generation>.json.gz`. Read it back and compare the complete uncompressed bytes. A missing or conflicting receipt blocks the pointer update.
3. Advance the existing lease-checked pointer with the original compare-and-swap. Only after acknowledgment write and verify `v1/committed/<generation>.json` containing the generation and the receipt SHA-256. An unconfirmed receipt can belong to a failed writer. Never trust it for recovery or deletion. Failure to confirm after the pointer commit suspends that rotation's cleanup. The next save must repair confirmation first.
4. To audit a known generation, call `readCommittedReceipt(store, generation)` in `checkpoint-receipts.mjs` using read-only access to the archive. It checks the marker, digest, generation and object identity. Use `restoreCheckpointToFile` against the evidence bucket with an unused output path and verify SQLite integrity and expected business data in isolation. Receipts retain metadata, not the snapshot contents. They never pin a backup. Only verified proofs and the live recovery chain protect data from cleanup.

The compressor keeps its bounded block cache on a worker. SQLite pins the original read transaction and performs one asynchronous backup step. Large persistent uploads use a separate thread for transport only. Timeouts, upload confirmation, collection cadence, order and lease checks stay in the parent. Compare the snapshot timestamp with the actual commit time when checking recovery lag. Dashboard freshness alone does not establish recovery freshness.

Deferred cleanup checks run one at a time, with a 20-second deadline per attempt and at most three further attempts after 30 seconds, 2 minutes and 10 minutes. A private queue holds at most 512 keys. Deferred items survive restart in the working directory. A malformed queue disables cleanup. Each attempt rereads the proofs and current pointer and verifies the active lease before deletion, including transport retries. A protected object is retained. A failed final attempt retains the object for separate review. Prior untracked objects are never swept by this queue.

Monitor `checkpoint_failed`, `checkpoint_receipt_reconcile_failed`, `checkpoint_receipt_marker_deferred`, `checkpoint_prune_deferred` and `checkpoint_prune_queue_*`. If recovery stalls, keep both buckets private and preserve the working database, WAL and all proofs. Check access, lease ownership and receipt readback. Roll back to the preceding compatible writer outside the guarded window if needed. Preserve the locked archive, record any gap, and reconcile the current lineage before resuming. A receipt failure must never prompt a manual pointer rewrite or an unverified delete.

## Local verification

Use Node 24 and Python 3.12 at the repository root with the test dependencies installed.

```sh
node --test dashboard/cloudflare/test-reverse-split*.mjs
python -m unittest _system.scripts.tests.test_reverse_split_checkpoint_retention
python -m unittest discover -s dashboard/cloudflare/reverse-split-live -p 'test_*.py'
```

## Before activation

1. Keep cleanup, backup publication and restore mutually exclusive during maintenance. The last R2 proof scan, control read and object removal are separate operations. A new proof created between checks and removal needs coordination across writers. Check lifecycle rules and locks separately.
2. Test the guard against an isolated store with a real-shaped synthetic proof. Confirm protection across full and delta rotation, ordinary cleanup of an unprotected object, failed reads, pagination, retries and lease loss. Track extra LIST, GET and pointer reads, rate limits, stale publications and queue growth.
3. In a disposable control database, preflight the current pointer format, database size, row headroom and existing triggers. Install the complete SQL in one transactional batch with each trigger body intact. Verify the table, all five triggers and exact bootstrap receipts. Reapplying the script does not upgrade an existing definition.
4. Exercise fresh insert, conditional updates, stale parent, loss of lease, failed log write, restart and restore. A failed log write must leave the old pointer intact. The failure may delay recovery or publication and leave uploaded files without a committed pointer. Measure timing under realistic concurrent traffic and compare the collector's usage reports. Budget for journal growth and set a capacity alert before enabling it.
5. Review the exact release commit, pending database migrations and both deployment routes. A main-branch push in this directory can deploy the Worker. The external collector updates independently. Rehearse rollback in isolation before scheduling either release.

## Restore and rollback

Preserve the verified originals. First copy every required object and its proof into a separate recovery location. Verify the complete stored checksum, index and base, reconstruct the exact SQLite image, check its digest and integrity, and compare the expected table contents. Have a second operator repeat the restore with independently recoverable keys. For an approved recovery, save the validated image as a fresh generation with new object keys. Never point the collector straight at the protected originals or reuse a journaled identity.

If checks fail, stop promotion and keep the last known-good pointer. Keep cleanup suspended during maintenance. A code rollback alone will leave any installed database triggers in place. With writers quiescent, preserve a verified copy of the control data and journal. If the trigger is the cause, the database rollback removes only `rs_checkpoint_log_first` and `rs_checkpoint_log_next` in a reviewed change. Preserve the journal and its three protection triggers. Validate the old writer and a fresh save in isolation first. Record any gap in coverage before resuming. Do not discard objects based only on age, an index or a compressed checksum.
