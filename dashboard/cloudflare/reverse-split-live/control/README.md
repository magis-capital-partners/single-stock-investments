# Reverse-split checkpoint recovery

## What runs where

The retention planner and the collector's background prune task read the verified backup proofs. A reference to a part, a block index or a base reserves the whole generation. The production adapters expect at least one proof. A missing or unreadable inventory, invalid reference or incomplete proof stops removal. A deferred prune can leave an unreferenced object in storage. Monitor `checkpoint_prune_deferred` and retained bytes. Reconcile any leftovers separately.

The control database journal is a separate, opt-in change. `checkpoint-journal.sql` belongs only in the control database that owns `rs_state.collector_checkpoint`. Keep it out of `migrations/`. The collector also applies that directory to its local research database. Deploying the Worker alone does not install the journal.

On install, the SQL records the current and preceding generation plus their named bases if available. Each subsequent successful pointer advance records a receipt in the same transaction. The receipt omits the redundant previous pointer and keeps the base, block list, part sizes, digests and other restore fields. Entries are append-only under normal SQL writes. An administrator with schema permissions can still change the protections. A journal entry alone cannot restore missing bytes. It does not authorize deletion or certify that a restore succeeded.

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
