# NY4 operating agreement for post-split shorts

The owner selected opening-minute and fifth-session closing-minute limits on
December 17, 2026. The owner accepts different fills and sizes from the daily
bar research. The owner also chose to remove the routine 20% price trigger
and retain emergency exits. On December 17, 2026 the owner also approved
the Rule 201 pricing amendment below for five-session entries. Approval
of this amendment does not arm the strategy. Leave transmission disarmed
until the separate owner authorization and release checks are complete.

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
   receipt, protected systems, arm, shortability, borrow cost, Rule 201 pricing,
   fresh halt clearance, security identity, claims and exact margin preview.
   A public inventory indication alone cannot authorize the short.
3. Submit one regular short limit during [09:30, 09:31) ET only, priced
   according to the Rule 201 table below. Size whole shares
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

## Owner-approved Rule 201 pricing, December 17, 2026

The owner approved `unknown_ssr_limit=nbb_plus_tick` for both confirmed
and unknown short-sale restrictions (SSR) on the five-session strategy.
Keep the actual status in the evidence and order record. The earlier
`nbb_plus_cent` policy still skips confirmed restrictions. Its arm cannot
activate this revision. Short-exempt treatment is prohibited. BUY cover
rules are unchanged.

| Evidence at the decision and immediately before submission | Action |
| --- | --- |
| Confirmed restriction, including a current listing or verified carry from the previous session | One valid SMART order tick above the current national best bid (NBB). |
| Missing or stale eligibility record, unverified or halted contract, failed borrow or other failed gate | Skip the short. |
| Fresh independent halt clearance, SSR explicitly unknown | One valid order tick above the NBB. Keep SSR recorded as unknown. |
| Verified current SSR clearance, with a possible trigger or conflicting close indications | One valid order tick above the NBB. |
| Verified current SSR clearance, no price warning | Limit at NBB. |

Require consolidated live US stock quotes, a verified contract and all four
current quote clocks. During the existing entry ticket only, match the
[SMART market rule](https://www.interactivebrokers.com/docs/tws-api/doc/orders/minimum-price-increment)
to the qualified contract and select the increment for the bid's price band.
Skip on missing, ambiguous or incompatible rules. If the bid is $0.6200 and
the valid order tick is $0.0001, the higher limit is $0.6201. Keep the 1%
maximum spread and the sizing ask as a ceiling. Preview that exact limit and share
quantity. Recheck eligibility and the book before transmitting. If the
route, price, price increment or required checks change, skip. Log a confirmed
rejection and end the attempt. Do not chase, reprice at the bid, resend or
reconnect. Reconcile ambiguous outcomes and partial fills under the existing
ticket rules. The bid can move while the order is in flight or resting.
This price choice cannot guarantee compliance, acceptance or a fill.
[Rule 201](https://www.law.cornell.edu/cfr/text/17/242.201) applies to
display and execution against the current NBB, subject to its exceptions.
Use ordinary short-sale marking and retain broker and venue protections.

### Evidence at the open

* At 04:16 ET on exchange sessions, the separate public-data timer caches
  the [Nasdaq dated file](https://www.nasdaqtrader.com/dynamic/symdir/shorthalts/shorthalts20261217.txt)
  next to the evidence file. Validate the header, ET day and footer. Check
  again in the existing pre-entry refresh. A listing is positive evidence.
  Absence, a missing file, or a stale intraday feed cannot establish clearance.
* When verified prior-session prices are already available locally, compare
  the prior regular-session low with 90% of the official close one session
  earlier. Compute the opening threshold as 90% of the **raw** prior close
  multiplied by the verified reverse split ratio. During the one authorized
  ticket, compare the available last and low (IBKR ticks 4 and 7) with 90%
  of [IBKR's already adjusted close](https://www.interactivebrokers.com/docs/tws-api/doc/md/streaming-data)
  (tick 9). Never adjust tick 9 again. No prior-session Gateway request,
  persistent market-data line or historical backfill is authorized.
* The [listing market determines the trigger](https://www.sec.gov/rules-regulations/staff-guidance/trading-markets-frequently-asked-questions-7).
  Prices at or below the calculated threshold are warnings. Observed prices
  above it cannot establish that every relevant trade was above it.
* For DCX on Friday, December 18, a December 16 trigger alone expires after
  Thursday. The December 17 trigger at 09:30:01 ET carries into Friday.
  Check Friday's dated file and retain prior-session triggers from the
  cached dated file even during a public feed outage. A missing refresh
  never establishes clearance. Apply the 1-for-5 split once to a raw Thursday close. No special
  override or automatic authorization exists for DCX.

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

Use [the one-tick five-session configuration](config.split-five-tick.example.json) with
the installed account, paths and reserves. Keep the evidence producer on
`terms_mode=sec_verified` and the immutable local publication. Set
`entry_policy=rs_live_split_open_five.v1` and set `claims_file` to
`/var/lib/rs-live-watchlist/contracts.json`. Install the watchlist directory
as `rs-live:rs-feed-check` mode 2750 with `ReadWritePaths` for the automatic
unit. Initialize a verified flat book once with an empty `rs_held_contracts.v1`
projection, mode 0640. Retain the denial on the real claims directory. Only
the ticker and conId are shared. Require a current `held_watch_ready` receipt.
Verify the producer follows a held name after entry. Require fresh independent
halt clearance. Install `deploy/ny4-observation/rs-rule201-preopen.service`
and its timer with the evidence release, and verify the 04:16 ET schedule.
Check the daily file, receipt and pre-entry refresh. An approved, sequenced
`market_status_file` source in `approved_status_sources` is required to establish
intraday clearance for NBB pricing. Unknown and restricted SSR can use the
higher limit without this feed. Newsfilter supplies announcements only.
The [evidence instructions](../rs_evidence/README.md) describe the optional
local price file. No paid provider is required for the unknown-status route.

The owner must provide a fresh `rs_live_arm.v3` with automatic launch,
`gateway_rules=ny4_rs_client60_split_open_five.v1`, `entry=split_open`,
`overnight=true`, `hold_sessions=5`, `routine_price_stop=false`,
`consolidated_nbbo=true` after verifying the live account's consolidated
quote entitlement for the contract (live stream type alone is insufficient),
the exact account, client 60, policy hash, owner, three $10,000 limits,
one name and a timezone-aware expiry beyond the intended fifth close.
Never store an account or authorization in Git. The example policy hash
is `0f31fc1589d6b7ec3d8457440bff099323a64d73d6b13e0b146277018bf15708`.
Recompute the installed hash at preflight. Verify the arm, watchdog,
actual release paths, notification delivery and no-order feed health
before service. A matching arm alone does not establish readiness.
Rollback only while flat and disarmed. Restore the prior release, policies
and their own journals together. Leave authorization absent.
