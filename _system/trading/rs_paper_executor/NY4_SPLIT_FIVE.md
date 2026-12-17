# NY4 operating agreement for post-split shorts

The owner selected opening-minute and fifth-session closing-minute limits on
December 17, 2026. The owner accepts different fills and sizes from the daily
bar research. The owner also chose to remove the routine 20% price trigger
and retain emergency exits. This agreement grants no access by itself.

## Shared Rule 0 amendment

**NY4 split-day exception (`ny4_rs_client60_split_open_five.v1`).** This
separate rule applies only to the deployed reverse-split executor on client
60 with the matching owner-written `rs_live_arm.v3` and five-session policy.
The previous arms retain only their existing authority. Require matching
SSI, SPX and ls-algo rules before activation. Never combine the two policies.

One verified local decision strictly before 09:25 ET may authorize one
bounded opening-minute ticket on the first adjusted trading session only.
Keep all pretrade checks, one name, $10,000 per name and gross, score-based
size limits, and account, contract, client and `RSLIVE|` ownership. Confirm
terminal entry and actual shares, retain the symbol claim and margin reserve,
record the fifth exchange session deadline (entry is one), then disconnect.
A matching short occupies the entire slot until broker-confirmed flat.

Only a fresh, verified local event for that recorded liability may admit a
bounded BUY-only ticket in the last minute of session five, including early
closes, or for a verified earlier safety event. Reconcile the exact short
before covering. Never increase exposure. A missing receipt, change in
ownership, missed deadline, halt, unresolved order or residual short requires
containment and operator reconciliation. Keep the shared lock and one durable
Gateway attempt per ET day across entry and cover, consumed before connecting.
No timer-triggered Gateway access, polling, standing session, automatic
reconnect or automatic recovery. No change to any other process or client.

## Trading instructions

1. Use the signed-off Box R generation and the NY4 SEC terms review. Require
   the adjusted date, issuer, ratio, current USD common-share contract and
   post-action security identifier to agree. Record the local decision strictly
   before 09:25 ET. Do not substitute a legal date, a publication date, an
   unverified headline, a later duplicate or a backdated observation. Block
   conflicting or cancelled actions and incomplete inputs. The timing failure
   of the old announcement policy is superseded only for a matching split day.
2. Require at least two documented issuer splits, three financial signals,
   a reporting period aged 0–200 days on the adjusted date and a verified
   score from 0 through 100. Use the earliest verified local receipt, then
   publication time and ID for ties. Revalidate the frozen decision, current
   receipt, protected systems, arm, shortability, borrow cost, explicit fresh
   unrestricted status, halt state, security identity, claims and exact margin
   preview. A public inventory indication alone cannot authorize the short.
3. Submit a limit at the bid during [09:30, 09:31) ET only. Size whole shares
   using the ask. Take the smallest applicable ceiling in the table and the
   remaining portfolio, borrow, liquidity and account limits. Cancel an
   unfilled remainder at expiry or the end of the minute, whichever comes first.
   A cancel request does not establish cancellation. Charge the one attempt
   even when the broker refuses. Never chase or replace the entry.

| Score | Maximum initial dollars | NAV | Displayed bid size |
| --- | ---: | ---: | ---: |
| 0 to below 50 | $5,000 | 0.25% | 5% |
| 50 to below 60 | $6,250 | 0.3125% | 6.25% |
| 60 to below 70 | $7,500 | 0.375% | 7.5% |
| 70 through 100 | $10,000 | 0.5% | 10% |

4. Settle the short first. Persist the order reference, exact fills, shares,
   conId, owner, margin reserve, policy and scheduled cover. Keep the claim
   across sessions. Disconnect after the entry settles. No idle session, daily
   broker refresh, automatic recovery or intraday Gateway risk monitor exists.
   The local watchdog suppresses an orphan alert only for a verified
   intentional carry. An unconfirmed or partial cover never qualifies.
5. Count trading sessions using the pinned exchange calendar. Entry counts
   as one. On the fifth session, a fresh matching market event with verified
   halt clearance in the final minute may start a single bounded BUY-only
   ticket. A calendar deadline alone cannot start it. Require the current
   arm, shared lock, protected system health and an unspent ET day. Check
   the sole claim and reconcile actual broker shares, foreign orders and
   contract before sizing a marketable limit at the ask. Never exceed the
   outstanding owned short. Reconcile a partial fill before any further
   order inside that session. The hard deadline is the exchange close.
   A December 17 entry targets December 23 at 15:59 ET. December 18 targets
   December 24 at 12:59 ET. The historical study used auction prices and
   full-day volume. Neither future volume nor an auction fill is assumed here.

## Overnight responsibility

The owner retains responsibility for the position between bounded sessions.
Before activation establish monitored borrow and broker notices, Flex
reconciliation, corporate-action review and an available operator through
settlement. Check holdings against independent records before each session,
review changed CUSIPs, trading halts, delistings, subsequent actions,
locate withdrawals, recalls, forced buy-ins, borrow costs, margin headroom
and the protected book. Do not infer a recall feed from a borrow indication.
Stock loans can end before the target and a broker buy-in can change shares.
See [IBKR buy-ins and close-outs](https://www.interactivebrokers.com/support/faq/content/overview-short-stock-buy-ins-1169378013).

A verified recall or excessive borrow rate with fresh matching halt
clearance can trigger the sole daily cover attempt early. The account
loss, margin, cushion, operator stop and book-priority controls continue
within an active ticket. They cannot continuously protect a disconnected
position. While disconnected the operator must address account pressure,
missing protection, a forced buy-in, a new action or a changed contract
directly. Freeze entries and reconcile before acting. Removing the arm also
blocks the automatic cover path. Never disarm a held name without handing
its exit to an operator. A stop file does not place an order.

No further automatic sessions after a failed cover attempt. If the arm,
claim, event or connection is lost, evidence is stale, an order is uncertain
or shares remain at the close, halt new entries and take the existing
operator settlement path. Check broker fills and positions independently.
Never buy to guess a missing short. Preserve receipts and claims until flat
confirmation and the existing claim-release delay. Escalate unresolved
positions promptly. Keep the Gateway, SPX and ThetaData untouched.

## Release and owner arm

Use the [off-hours procedure](NY4_SHADOW_INSTALL.md) with both arms absent.
Use the same tested main commit for the launcher, watchdog, reporting,
evidence and publisher. Check all three rule copies and registry hashes.
Keep the old journal and WAL for audit. Only migrate when the book is
independently confirmed flat, with no unresolved orders or claims. Retain
the ET attempt budget across migration. Never reuse the old arm or let a
journal reset authorize another attempt.

Use [the five-session configuration](config.split-five.example.json) with
the installed account, paths and reserves. Keep the evidence producer on
`terms_mode=sec_verified` and the immutable local publication. Set
`entry_policy=rs_live_split_open_five.v1` and set `claims_file` to
`/var/lib/rs-live-watchlist/contracts.json`. Install the watchlist directory
as `rs-live:rs-feed-check` mode 2750 with `ReadWritePaths` for the automatic
unit. Initialize a verified flat book once with an empty `rs_held_contracts.v1`
projection, mode 0640. Retain the denial on the real claims directory. Only
the ticker and conId are shared. Require a current `held_watch_ready` receipt.
Verify the producer can follow a held name
after entry and that fresh halt and short-sale decisions actually arrive.
Require an approved, sequenced market-status source with `market_status_file`
and `approved_status_sources`. Missing symbols or unknown Rule 201 status
block entry. Newsfilter supplies announcements only.

The owner must provide a fresh `rs_live_arm.v3` with automatic launch,
`gateway_rules=ny4_rs_client60_split_open_five.v1`, `entry=split_open`,
`overnight=true`, `hold_sessions=5`, `routine_price_stop=false`,
the exact account, client 60, policy hash, owner, three $10,000 limits,
one name and a timezone-aware expiry beyond the intended fifth close.
Never store an account or authorization in Git. The example policy hash
is `978feb2e197775c331abd701e9caff0b2cb00b23ceb51afbbe36dbefc1c99a92`.
Recompute the installed hash at preflight. Verify the arm, watchdog,
actual release paths, notification delivery and no-order feed health
before service. A matching arm alone does not establish readiness.
Rollback only while flat and disarmed. Restore the prior release, policies
and their own journals together. Leave authorization absent.
