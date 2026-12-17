# D1 read budget

Use the [account quota](https://developers.cloudflare.com/d1/platform/pricing/) by UTC day. All databases share the same allowance. Keep discretionary work below 3.5 million reads and 70,000 writes per day. The remaining capacity protects essential traffic while account analytics catch up. These checks reduce risk. Cloudflare can still reject work if other applications consume the reserve or one request exceeds its estimate.

## Operations

The Dashboard D1 usage action publishes account totals every 20 minutes and accepts the dashboard-d1-usage-refresh repository dispatch event. Financial coverage also publishes them when checking its budget every three minutes while active. The existing private evidence bucket holds only a date, a timestamp and two aggregate counts at `operations/d1-usage-v1.json`. The token needs Account Analytics read and existing evidence object write access. No Cloudflare management token enters Pages.

The Fund Letters reader authorizes each request first. Only published reader responses may use the 512-slot private cache. The key checks the full filter hash, database binding type, reader role, publication generation, entity resolver and theme version. Migration 0029 changes the generation on publication, retraction, backdating or fund edits. Keep staged revisions and resolver output immutable and switch version pointers on activation. The reader bypasses cached responses if generation information is missing. A response must pass the current publication check even during a quota hold.

A cache miss reserves estimated reads with a conditional private R2 write. Actual query costs replace that estimate on completion. Reservations remain until the analytics sample covers the request plus ten minutes. Fresh analytics can be at most 45 minutes old and must belong to the current UTC day. An absent report, an exhausted budget, or a failed reservation defers refresh. A confirmed daily row-limit error closes the published reader for the UTC day. Other code 7500 errors remain errors. Older cached content is dated on screen and expires after seven days.

Fund Letters imports recheck before writing batches and keep their applied-statement ledger. The dashboard sync accounts for reported stage costs and expected next work. Maintenance and discretionary syncs defer if analytics are unavailable. Reverse-split financial coverage reads new events using the existing first-seen index and ID, reconciles every 30 minutes and keeps checking the independent signal feed. A budget hold stops continuation and leaves the queue checkpoint for the next scheduled run.

## Verification and recovery

- Review `fund_letters_d1`, `fund_letters_import_d1`, `financial_harvest_d1` and `d1_account_usage` structured logs and the deploy stage summary. Use [D1 query metadata](https://developers.cloudflare.com/d1/worker-api/return-object/) to measure rows read. Sampled statement insights are useful for ranking queries.
- If usage reports stop, check the Dashboard D1 usage action, dispatch a refresh after restoring access, and verify the UTC date. Avoid repeated database retries. Allow scheduled jobs to resume after reset. A failed backfill can also resume through the existing reverse-split financial refresh event.
- Compare complete result sets and query plans on repeated, filtered and withdrawn pages. Run the Fund Letters and reverse-split storage tests with Node 24, and the deployment and fund import tests with pytest. A schema-only rollback is unnecessary. Earlier readers ignore the new generation key and triggers.
