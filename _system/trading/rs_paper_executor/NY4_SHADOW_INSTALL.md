# Reverse-split operations on NY4

NY4 hosts the reverse-split pilot and its read-only observers. Box R gathers research and publishes signed-off data receipts. The Portfolio Hub runs under the separate `spx` user systemd manager and consumes broker statements through IBKR Flex over HTTPS.

## Choose the owner agreement

The [split-day, five-session operating agreement](NY4_SPLIT_FIVE.md)
requires a separate policy, a confirmed carry and a new v3 arm. The v1/v2
instructions below apply only to the same-session pilot. Never install a
same-session authorization as part of the five-session release.

## Operating state

| Component | Location and authority |
| --- | --- |
| Reverse-split release | `/srv/rs-live/repo` points to `/srv/rs-live/releases/<commit>`. The Python environment is `/srv/rs-live/venv`. |
| Feed and evidence observers | `/srv/rs-feed-check/repo` points to the pinned observer release. The `rs-feed-check` and `rs-evidence-check` system units run as `rs-feed-check`, deny loopback, and use the exchange calendar. Their timers start at 08:56 and 08:57 ET. |
| Pilot status relay | `rs-pilot-telemetry.timer` sends masked status through Box R to private R2. It runs from 09:00 ET through the post-close review. The service can reach only the relay. |
| Protected account data | `rs-protected-state.timer` mirrors SPX, SPY, QQQ and TSLA heartbeats and shared-account margin claims to `/var/lib/rs-live/protected/protected_account.json`. The service reads files as `spx`, publishes with group `rs-live`, and has all network access denied. |
| Local watchdog | `rs-live-watchdog.service` reads the local trade journal, stops new entries when ownership or recovery is uncertain, and has all network access denied. |
| Automatic ticket launcher | `rs-live-auto.path` runs `rs-live-auto.service` on local evidence changes. The service reads the approved account and uses the canonical live journal and client 60. |
| Configuration and state | `/etc/rs-live/config.json`, `/etc/rs-feed-check/producers.json`, `/var/lib/rs-feed-check/feed/`, and `/var/lib/rs-live/`. Keep credentials and raw evidence private. |
| Shared claims | `/var/lib/ib-account-claims/reverse-split.json` is written by RS and readable by Portfolio Hub and ls-algo. The Hub also saves its last validated read beside `/home/spx/portfolio-hub/portfolio.db`. |

The old `rs-live-executor.service`, `rs-live-executor.timer`, and
`rs-live-operations.service` templates are historical. Leave them uninstalled.
Keep `/etc/rs-live/ARM.json` absent during releases and no-order observation.
The NY4 host approval file identifies the installed host. A supervised arm
requires an operator to start a specific ticket. An automatic arm lets the
deployed launcher select it. Client 60 belongs to the reverse-split executor.
Client 140 remains reserved, and the local watchdog has no broker recovery
authority.

## Staging the scored repeat policy

The expanded collector emits `reverse_split_live.v2` decisions. The corresponding executor version is `rs_live_scored_repeats.v2`. It verifies the signed-off screen and independently recalculates the multiplier before sizing, after the margin preview and before submission. Each score band uses 50%, 62.5%, 75% or 100% of the approved target, per-name NAV fraction and displayed bid participation. All other protections remain in force.

Stage the verified release under a new commit directory and leave the active links untouched. Keep the candidate configuration separate and point its arm path to an absent, release-specific file. Confirm its policy digest differs from the active digest and it reports disarmed. Do not start a broker session for staging. Do not copy the old arm.

A later cutover requires the owner, the off-hours process below, a flat and reconciled prior journal and a separately registered policy journal. Preserve the old journal and its attempt records. Never reset a used session during a policy change. Keep the canonical state path for automatic launches, and verify the effective policy digest, owner authorization and signed-off feed before enabling the new path.

## Verify the running services

Run the following as an authorized NY4 administrator. These commands read
files or service state and do not open any broker connection.

```bash
test ! -e /etc/rs-live/ARM.json
readlink -f /srv/rs-live/repo
readlink -f /srv/rs-feed-check/repo
systemctl show rs-live-executor.service rs-live-executor.timer -p LoadState -p ActiveState
systemctl list-timers --all rs-feed-check.timer rs-evidence-check.timer rs-pilot-telemetry.timer
systemctl show rs-live-watchdog.service -p ActiveState -p IPAddressDeny
systemctl show rs-live-auto.path rs-live-auto.service -p ActiveState -p SubState
runuser -u spx -- test -r /var/lib/ib-account-claims/reverse-split.json
cd /srv/rs-live/repo
runuser -u rs-live -g rs-live -G rs-feed-check -- /srv/rs-live/venv/bin/python -B -m _system.trading.rs_paper_executor.pilot_status
```

For a disarmed verification, require `armed: false`. Confirm the registered
release hashes and the watchdog's network deny. While no ticket has run, the live
journal can be absent and the broker flat status is unknown. If a journal
exists, preserve it and review its owned orders, fills, and liabilities.
A weekend or pre-session report can have old inputs. Check the timestamps before
treating a missing observation as a feed failure. In SSI use **Strategies →
Reverse-split short → Execution** for candidate outcomes, evidence gaps, and
the last update time. NY4 uses a 240-second limit for both the report's
generation time and its saved-state time. Box R typically publishes every ten
seconds and uses a 195-second publication deadline. NY4 verifies the original
JSON against Box R's receipt after decoding the compressed report.

Box R's Slack relay waits for five minutes of degraded observations before
alerting about a live source. Another warning for that source requires ten
minutes of observed recovery followed by a new issue. Archive coverage and
delayed analysis alerts use a two-minute alert delay and a three-minute
recovery period. A stale overall feed is reported immediately and provides no
evidence of source recovery. A feed recovery does not send a new armed notice.
Check each source's last successful read in SSI.

The relay reports an open archive coverage issue once across trading sessions
until coverage recovers. Live source failures still alert separately. An
archive request denied with HTTP 403 or 429 pauses archive requests for that
publisher for at least one hour and honors a longer Retry-After. Live feeds,
other publishers and verification of already discovered articles continue.
Leave the gap open until the original release inventory and documents establish
coverage.

An urgent candidate review requires a mapped ticker, a future effective date,
verified split terms and prior split history, and a passing financial screen.
At the open it also requires completed pre-open research. Other detections
and their reasons remain in SSI Execution. Watchdog and order alerts retain
immediate priority.

## Deploy a read-only release

1. Use a tested commit on SSI `main` and the current Gateway client registry.
   Compare the registry bytes and source pins with the running NY4 release and
   the protected systems before a cutover. Stage a checksum-verified archive
   into each immutable release directory. Keep the existing settings, secrets,
   journal, and account claims in place.
2. Before cutover, verify both candidates under the service identities with
   the read-only pilot status and evidence-status commands. Confirm the
   observer denies loopback and the watchdog denies all network access.
3. Outside 07:45–16:20 ET on weekdays, record the previous links and unit
   drop-ins, and pause the three RS observation/reporting timers. Verify no
   related one-shots are active. Change the release links atomically, apply the
   checked-in `deploy/ny4-observation` drop-ins when they changed, and reload
   systemd. Restart the local watchdog and restart any running read-only
   observer whose code changed. Activate readers that support both formats
   before enabling compressed publication on Box R. Verify working directories
   and deny rules, then restore the read-only timers. Keep readers that support
   both formats in service while Box R's latest report is compressed.
4. Verify the active links, timer schedule, status output, and absent arm file.
   During the next session, confirm incoming Box R receipts in NY4's
   observation and the private dashboard update. The NY4 status display
   labels status observations older than 120 seconds as dated. Check the saved
   state age and the publication receipt in the Feed timing panel.
5. If a check fails, restore the previous links and drop-ins, then repeat the
   same read-only checks. Roll back the RS observation/reporting services only.

Leave the Gateway, SPX, the other trading systems, and ThetaData alone. An
off-hours connection refusal from an old log is expected when IBKR is closed.
No connection test, test order, or new broker session is part of this release.

## Enable automatic tickets

1. Record the shared policy exception `ny4_rs_client60_automatic.v1` in SSI,
   SPX, and ls-algo. Stage the exact tested SSI commit. Pause the automatic
   path and wait for any active ticket to finish before changing the release
   links. Use the off-hours release checks with the arm file absent.
2. Point `/srv/rs-live/protected-publisher` at the tested release. Install
   `rs-live-auto.path` and `rs-live-auto.service` from `deploy/ny4-observation`.
   Verify the path watches local files, the service runs once with loopback
   access, and the protected publisher has all network access denied.
3. Verify the configured live account, journal, policy digest, one-name
   limit, and $10,000 entry sizing cap in preflight. Install an owner-written
   `rs_live_arm.v2` with `launch_mode: "automatic"`,
   `gateway_rules: "ny4_rs_client60_automatic.v1"`, the account, client ID,
   policy hash, owner, expiration, and the exact target, per-name, gross, and
   name-count limits. Then enable the path and verify that local pilot status
   reports `armed: true` and `launch_mode: "automatic"`. A supervised
   `rs_live_arm.v1` applies to manual tickets.
4. The launcher selects the first locally qualified ticket by original
   receipt time. It rereads the published evidence before connecting and
   before submitting. The canonical live journal allows one durable attempt
   per ET trading day, including an attempt rejected by borrow or margin.
   All sessions share the client-60 lock. The executor closes a running
   session after completing the ticket. The watchdog alerts if ownership
   or settlement becomes uncertain. Recovery uses the existing operator
   handoff.

Disarm future entries by removing the authorization file. Let an in-progress
ticket finish its existing settlement path. To roll back the release, stop
the path after settlement and restore the previous release and publisher
links before restoring a matching authorization.

## Protected account data

Install the checked-in `rs-protected-state.service` and timer under
`deploy/ny4-observation`. Point `/srv/rs-live/protected-publisher` at the verified
release. Give `/var/lib/rs-live/protected` owner `spx`, group `rs-live`, and mode
`2750`. The publisher can traverse the parent through group `rs-live`. The
pilot reads its configured `book_margin_root`. Verify both accounts can use
the directory without granting the pilot access to the SPX home directory.
The publisher keeps `spx` as its primary group to read the Gateway service's
process descriptors. The set-group-ID output directory makes each copy
readable by the pilot's group.

During a session, verify a fresh snapshot and run
`require_protected_health()` and the book margin read as `rs-live`. The copy
omits account identifiers and writes the heartbeats and margin claims in a
single atomic snapshot. Entry requires a mirror refreshed within 45 seconds
and current source timestamps for the active executors. A missing or stale
expected heartbeat or margin claim blocks entry. The publisher runs
independently of the execution services.

The publisher also verifies ownership of the local IB Gateway listener using
Linux's kernel socket table and the installed `ibc.service` process group.
The automatic executor matches the current socket identifiers against that
fresh file before opening its ticket session.

TSLA can be absent on a day the reviewed NY4 options calendar identifies as
`no_expiry`. The publisher needs the previous scheduled session's verified
close with zero open positions and zero possible stock delivery. A same-day
TSLA heartbeat takes precedence and requires its own fresh margin claim.
If the schedule is unavailable or the prior close is unverified, TSLA's
missing heartbeat continues to block entry.

## Deploy the telemetry reporter independently

The network-isolated watchdog publishes masked ticket details from the same
SQLite read transaction it uses to check the journal. The reporter uses that
snapshot for SSI and Slack. It accepts a snapshot from the current ET session
up to 40 seconds old. If the view is unavailable, it reports unknown position
state and blocks a displayed readiness decision until the view returns.

Stage the tested archive at `/srv/rs-live/telemetry-releases/<commit>`. Compare
its Gateway registry with the active release and run the read-only status
check from the staged directory. Record the current arm and the previous
reporting pins.

When both the ticket snapshot and the reporter change, set `WorkingDirectory=`
in `/etc/systemd/system/rs-live-watchdog.service.d/30-report-release.conf` and
`/etc/systemd/system/rs-pilot-telemetry.service.d/30-report-release.conf`.
Wait for an idle watchdog and inactive ticket service before restarting the
network-isolated watchdog. Keep the existing arm in place. Reload systemd
and verify a current ticket snapshot before the next reporter run. The timer
uses the existing read-only reporter with Box R as its permitted IP destination.

Check several timer runs. Match each NY4 send to the Box R upload and the
latest stored report. Verify the active pilot and observer release links and
the original arm. To roll back reporting, restore the prior pins, reload
systemd, and restart the local watchdog if its working directory changed.
Include both pins in the rollback record when moving these services back to
the shared release.

## Portfolio Hub ownership and protection

The live Portfolio Hub checkout is the unversioned copy under
`/home/spx/single-stock-investments`. Deploy its vetted package separately from
the two reverse-split release links. Keep the Hub's existing paper route, client
91 allocation, systemd user manager, configuration, and local ledger. The Hub
waits for human tickets over D1 HTTPS, and Flex supplies broker positions.
Do not use the obsolete system-services installation under `/opt`.

Verify the `spx` service account can read the configured RS claims and the
package rejects a claimed stock, an option on that stock, and any order when a
configured claims file is unreadable. Use signed read-only queue counts and the
local ledger before replacing the running package, then compare package hashes
and check the bridge's startup log for its paper route. Validate allocations
using a saved Flex statement or fixture. An unavailable D1 write should be
reported separately from package installation. Follow the existing Hub
publisher path when verifying the next fresh portfolio statement.

## No-order rehearsal

Use a dedicated shadow journal and the live account configuration. Start
`run --shadow` before the open to record verified feed heartbeats. The
observation path only reads local receipts. It can run with all network access
denied.

Use the ticket ID in SSI Execution for the candidate review. A candidate that
passes the local checks can still appear in the existing review reminder
while its supervised broker checks are pending. Obtain owner approval for
that specific ticket before any Gateway action during market hours. Pause the
observation process only while the one-shot holds the journal lock. Use
`run --shadow --once --connect-live --shadow-ticket <candidate-id>` with the
same journal and evidence paths. Resume the observation promptly and confirm
its heartbeats. The one-shot checks exactly the selected issuer and action,
opens at most one new session per day, and closes it after the check or
timeout. The broker adapter forbids order submission and cancellation. A
WhatIf is a margin preview and never routes to an exchange.

Count only fully checked opportunities from the shadow report. Feed
observations, live-alert candidates, failed checks, and repeated reports for
the same split do not count. Keep the pilot disarmed throughout.

## Opening window and live-ticket readiness

On Monday–Friday exchange sessions, a verified announcement published from
04:00 ET until the open can enter from 09:30 until 15:30 ET when a passing
research decision was recorded before the open. Earlier closes shorten the
window to preserve the same-day cover budget. A regular-session release expires
15 minutes after the earlier of publication and first receipt, capped by the
same 15:30 deadline.
A duplicate or rescore keeps the original clocks. Set
`premarket_entry_window_seconds` to 21600 and `entry_cutoff_et` to `"15:30"`
in both the live policy and the evidence producer configuration. A policy
change requires a new arm.

Set `allow_overnight_entries` to true in both configurations to carry a
verified post-close release into the next exchange session. Releases before
04:00 ET and on exchange holidays or weekends use the same rule. Entry can
start at the next regular open as soon as the research and execution checks
pass. The entry deadline is 15:30 ET, shortened when the cover reserve needs
more time. A late decision keeps the original publication and receipt
clocks. A split already effective on the entry day blocks entry.

With `terms_mode: "sec_verified"`, the observer automatically approves the
terms when a verified Box R receipt binds a complete SEC 8-K or 6-K to the
issuer, listed share class, exact selected ratio, effective date, trading date
and new CUSIP. A late Nasdaq notice can corroborate those terms. An observed
conflict or cancellation withdraws the approval. NY4 still independently
verifies the common-share contract and requires fresh eligibility and borrow
evidence. A multi-class filing can supply terms when the filing explicitly
identifies one listed class for split-adjusted trading under the ticker and
binds an unambiguous CUSIP to that security. A supervised ticket starts with
an operator. The automatic path
starts a ticket under the standing owner arm and the same entry rules.
Use a new shadow journal for the changed policy and retain the earlier
journal for audit.

Paper mechanics and the broker-aware shadow report have separate evidence.
The shadow report requires one complete broker-aware session and three fully
checked opportunities from distinct issuers. Scheduled observations do not
count toward that broker-aware qualification.

To start a live attempt under the owner's active arm, select the exact SSI
Execution ticket with `run --connect-live --once --live-ticket <candidate-id>`.
That action applies to one issuer and split. Verify identity, quotes, borrow, halt and short-sale
status, shared-account capacity, and the recovery plan before releasing the
order. The pilot permits one name and at most $10,000 per name and in total.
It sizes the short against the current ask, available borrow, displayed
liquidity, and account limits, with a same-session cover. Consult
[the settlement and recovery handoff](TICKET_SETTLEMENT.md) for any outstanding
owned ticket. Preserve the journal and claims. Never use a periodic executor
or automatic broker reconnect to recover it.
