# Drew and Michael realized history

The tabs display IBKR-reported realized amounts independently of open holdings.
Partial closures, zero-profit closures, option booking events and reported
realizations on opening-marked executions are retained. Quantity is omitted when
the closed portion cannot be established. Realizations retained by IBKR on
canceled/rebooked executions are accounting adjustments, not active fills.

## Sources and ownership

The daily producer reuses `flex_trades.xml` and `flex_positions.xml` from the same
completed session in `/home/spx/ls-algo/data/runs/<session>/ibkr_flex/`. Reading
these files makes no IBKR request. Explicit supplemental retrieval uses only
Flex HTTPS, never a trading login, market-data subscription or Gateway socket.

The saved account setup confirms HIFO matching. Never reconstruct FIFO from
executions. Exact shared-owner attribution requires broker Closed Lots matches.
The currently archived trade query contains EXECUTION rows and no Closed Lots.
3905.T without its opening-lot match stays unallocated. Existing owner policy
inference is labeled; it is not promoted to authoritative evidence.

Initial policy membership is frozen with its historical-inference basis. Later
membership changes receive effective dates and do not rewrite earlier records.
Documented allocations are append-only evidence rules with author and reason.
Strategy exclusions precede owner overrides.

## Supplemental report setup

Create a separate Activity Flex query in Client Portal, preserving all existing
production queries. Include Trades with Closed Lots and the identifiers linking
opening lots to closing executions, opening date/time, closed quantity, basis,
realized P&L, currency/FX and full security identity. Include Corporate Actions
and Option Exercises/Assignments/Expirations when available. Inspect a small
report to validate its actual linkage and detail levels before backfilling.

The separate query `1687504` was validated against its 2026 YTD XML: Executions,
Closed Lots, audit identifiers, opening timestamps, currency conversion rates,
corporate actions, option events and the broker P&L summary are present. IBKR
emits `<Lot>` siblings immediately after their closing `<Trade>`; a Lot's
`transactionID` refers to the opening transaction. Keep both identities separate.
Sibling association requires matching contract/time/currency/model/direction,
and lot quantities and P&L must reconcile before they inform owner allocation.

Store `SLEEVE_CLOSED_LOTS_QUERY_ID` in the existing portfolio publisher's private
environment file. The daily wrapper retrieves a 35-day overlap only after the
primary EOD service has finished, using its established Flex reporting token in
a subprocess. It does not generate or rotate credentials. If this ID is absent,
the dashboard states that Closed Lots have not been received.

The wrapper sets `IBKR_FLEX_TOKEN_FILE` to the existing private reporting settings
file. The client reads only its `IBKR_FLEX_TOKEN` assignment as data, preserving
literal characters. Do not source the complete settings file: unrelated values
can contain dollar signs that abort a shell running with `set -u`.

## Private runtime and commands

Run from the SSI copy using the portfolio-hub Python environment. Set the account
from the established private environment, not a committed default. The state
directory is `/home/spx/portfolio-hub/sleeve-realized` on NY4.

```bash
python -m _system.trading.sleeves.realized_cli --state "$STATE" --account "$ACCOUNT" \
  import /private/path/flex_trades.xml /private/path/flex_positions.xml
python -m _system.trading.sleeves.realized_cli --state "$STATE" --account "$ACCOUNT" \
  fetch --query-id "$CLOSED_LOTS_QUERY_ID" --from 2026-01-01 --through 2026-10-26
python -m _system.trading.sleeves.realized_cli --state "$STATE" --account "$ACCOUNT" \
  build --output /private/path/reconciliation.json
python -m _system.trading.sleeves.realized_cli --state "$STATE" --account "$ACCOUNT" publish
```

For older execution history, use `fetch --role executions --query-id
"$TRADES_QUERY_ID" --from YYYY-MM-DD --through YYYY-MM-DD`. Requests are split
into calendar months, including leap years. `--refresh` obtains restatements of
cached periods. Use the established Flex environment, serialize with the primary
producer, and never put the token in command arguments or logs. No report beyond
the service's actual availability is represented as complete coverage.

`assign /private/path/rule.json` records an ownership correction. A rule requires
`account`, `owner`, `author`, and `reason`, plus either an exact `record_id` or
`conid` with `opening_from` and `opening_through`. Keep rules private. Specific
opening lots, not the current aggregate ticker balance, determine ownership.

## Publication and recovery

Original XML is gzip-archived locally and uploaded as checksummed parts into the
existing private R2 bucket. The manifest lists ordered part checksums; concatenate
the numbered objects and decompress to recover the original report. Its SHA-256
must equal the source report ID. Normalized batches and manifests are archived
there too, under `sleeves/realized/`.

D1 stages normalized records and exact daily totals under an immutable generation.
Validated records and daily totals are stored in bounded content-addressed pages,
with generation membership stored separately. Unchanged historical pages are
shared across daily generations, keeping both write usage and retained storage
small. The 26,638-owner-record initial import occupies 333 pages; it does not
rewrite 26,638 indexed rows every day. Whole-generation row counts and unique
record IDs are checked before publication. Prior row-based versions remain readable.
Its active pointer changes only after all expected batches, source archives and
row counts are present. Interrupted uploads can replay safely. Requests use the
existing sleeve HMAC, shared nonce replay protection, strict bounded bodies and
the existing verified-owner read policy. There is no public static export.

The daily wrapper has no restart loop. A failure preserves the previous active
generation and logs a separate realized-history status. Source period mismatch,
missing reports, stale files and account mismatch fail closed. A new calendar
year retains prior years. Deployment retention removes only old derived
generations, keeping at least three and a week of completed cursor versions;
the active full history and source archives are retained.
Retention deletes a shared page only after no retained generation references it.

The account's D1 write quota was exhausted during rollout. The static deployment
completed, but migrations/publication must wait for the daily reset at 00:00 UTC.
The existing deployment retry applies pending migrations; the existing daily
publisher then imports and publishes history. Do not bypass the quota guard or
repeat failed write attempts. On quota failure the active generation stays intact.

## Accounting boundaries

- Realized amounts already include commissions where IBKR reports them net.
- Native amounts and broker FX are preserved; missing FX never becomes 1.
- Financial aggregation uses Decimal/BigInt, not floating-point SQL sums.
- Settlement target reached is not confirmed cash settlement. Status is based
  on the completed statement date, never today's wall clock.
- Periods default to realization date; settlement-target date is an explicit
  alternative. Missing settlement dates cannot satisfy that date filter.
- Missing lot matches, unsupported corporate actions and unreconciled summary
  differences are disclosed. No profit is invented from disappearing inventory.
- Backdated activity in a later statement remains selectable in All available
  history. The earliest observed date is separate from complete report coverage.
- Broker summary reconciliation and owner allocation completeness are separate.
  The view does not claim NAV, account cash, time-weighted returns or tax advice.

## Validation and rollout

Run `python -m pytest -q _system/trading/sleeves/tests` and
`node --test dashboard/cloudflare/test-realized.mjs`, the existing portfolio hub
suites, the Gateway registry scanner, retention tests and Pages bundle checks.
Real-data reconciliation outputs belong only in private storage; committed
fixtures use synthetic identifiers and amounts.

Merge the code, apply the D1 migration through the existing Pages deployment,
copy the changed Python modules and daily wrapper to NY4, import/reconcile the
initial history, then publish and confirm the active generation's rows and
coverage. A repository merge alone does not update NY4's unversioned copy.
Do not restart or otherwise touch the Gateway or its service for this feature.

## Michael’s Positions → All

The borrow panel is an economic view of trading P&L in USD. It preserves the
broker basis, tax lots, reported P&L and NAV. The existing Realized view carries
the same costs into its date filters, ticker groups, individual lots and CSV.
A cover includes the borrow assigned to it over the life of its shares.

The daily publisher passes the exact positions file to `realized_cli publish
--positions`. It reads the matching year-to-date `flex_borrow_fee_details.xml`
and `flex_cash.xml` beside it. Keep previous years in the private realized state
under `borrow/fees-YYYY-MM-DD-YYYY-MM-DD.xml` and the corresponding
`borrow/cash-YYYY-MM-DD-YYYY-MM-DD.xml`. Each filename gives the inclusive
start and end. Split a leap year into contiguous windows for a backfill. The
December 31 run saves a complete annual statement for the next year. Check
the last window manually at year-end if that run is missing. A gap, overlap,
wrong account, stale report, missing FX or cash mismatch blocks promotion.
Reports are hashed and archived privately with the existing generation.
No additional database migration or scheduled broker connection is involved.

1. Net signed postings and reversals by contract, model, currency and value
   date. Compare monthly native costs to the named cash postings. Cash is a
   control total. Deduct each detail charge only once. Current accruals and
   months awaiting a posting are separate from confirmed postings.
2. Follow IBKR's opening references and settled quantities, including the
   original shares in paired stock conversions. Allocate each day across
   eligible shares before selecting Michael. Preserve rounding remainders.
   Supplemental fragments can supply quantities where broker wash adjustments
   prevent a P&L match. They cannot change P&L or override ownership.
3. For a short, divide remaining entry proceeds less allocated native fees by
   absolute shares. Use daily FX on fees and reported USD P&L for the net.
   Missing lifetime cost leaves the affected figure blank. Display the matched
   subtotal separately. Withhold combined P&L for a carried book.
4. Compare out-of-window fractional settlements against their exact source
   period and record the residual. Keep the original realization dates.
   Unassigned ownership and unresolved account differences stay in Realized.
5. Publish in the existing private generation. The authenticated book route
   only attaches a matching Michael projection by account, date, ownership
   version and position run. Review the posting count, pending records,
   original broker totals and open short quantities after a restatement.
