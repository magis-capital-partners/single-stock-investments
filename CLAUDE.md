# CLAUDE.md — single-stock-investments

## IB Gateway coexistence (five systems, one Gateway) — DO NOT VIOLATE

The NY4 Gateway is shared by **spx-0dte**, **ls-algo**, this repo, and
**etf-0dte** (SPY/QQQ/TSLA/NVDA/AMZN 0DTE; yields to SPX), and **reverse-split**
(small-cap stock shorts from this repo; yields to everyone). SPX 0DTE
is the protected party. The allocation source of truth is
`_system/trading/ib_gateway_client_registry.v1.json`, registry version
`2026-11-30.1`, canonical SHA-256
`96fdaf93bdd1278b45b3e1c1778e8421eb0e94f5262e7248b7b1e8c59ffceedb`.
The same version/hash is mirrored in the other two repos. Prose is explanatory,
not an allocation authority.

| System | IDs |
|---|---|
| spx-0dte | 17 live executor; 18 ibc_guard probe; 19 off-hours line probe; 87 basis sampler; 88 off-hours what-if; 97 emergency watchdog |
| ls-algo | 0 disabled-reserved; 83 read-only stale-order interlock; 41 rebalance; 77 flow; 90 screener; 198 contract probe; leased pool 100–123 (124–129 freed 2026-11-30, when ls-algo's process ceiling `MAX_TWS_CLIENTS` went 26 → 16) |
| single-stock-investments | 71 Drew legacy sleeve; 72 Michael legacy sleeve; 73 legacy read-only sync; 81 disabled/reserved collector; 82 reserved/no-connect observer; **91 event-driven hub bridge and sole hub transmitter** |
| etf-0dte | 50 SPY 0DTE live executor; 51 QQQ 0DTE live executor; 52 TSLA 0DTE live executor; 53 NVDA 0DTE live executor; 54 AMZN 0DTE live executor; 130 SPY dead-executor watchdog; 131 QQQ dead-executor watchdog; 132 TSLA dead-executor watchdog; 133 NVDA dead-executor watchdog; 134 AMZN dead-executor watchdog; 150 SPY / 151 QQQ / 152 TSLA / 153 NVDA / 154 AMZN morning unwind of delivered shares (off the socket by 09:45 ET; stamps its product's prefix). Order-ref prefixes `SPY0DTE|` / `QQQ0DTE|` / `TSLA0DTE|` / `NVDA0DTE|` / `AMZN0DTE|` |
| reverse-split | 60 live stock-short executor (`_system/trading/rs_paper_executor`, `--connect-live`; shadow until the owner arm file is valid; at most 8 streaming stock lines); 140 dead-executor watchdog, **reserved, not built**. Order-ref prefix `RSLIVE|`. Yields to every other system: fits only after SPX's reserve in the book margin limit, flattens first on the account cushion ladder, and claims its names in `ib_account_symbol_claims.v1` before the first order |

**Rule 0 — the one that governs the rest. During market hours on a market day
(09:30–16:00 ET, Mon–Fri, US holidays excluded) no agent initiates anything that
touches the Gateway.** Not a connect, not a probe, not a "quick read-only check",
not a unit restart. Diagnose from logs, the local ledger, D1 and the committed
payload — none of which need a socket. If a task truly requires the Gateway
during RTH, stop and ask the user in chat and say why it cannot wait until after
16:15 ET; approval for one such action never carries to the next. Off-hours, and
after 16:15 ET on a weekday, is the normal window. This is mirrored for Cursor in
`.cursor/rules/ib-gateway-safety.mdc` (`alwaysApply: true`); the two must agree.

**NY4 reverse-split exception (`ny4_rs_client60_automatic.v1`).** The owner
may arm the deployed reverse-split executor for automatic entry on the configured
account using registered client 60. One verified local candidate event may
start a bounded session for one specific ticket, subject to the existing
entry window, with 15:30 ET as the latest cutoff. Require the current
owner arm, a shared client lock, and one durable Gateway attempt per ET
trading day. Apply the complete pretrade checks, the $10,000 per-name and total
entry sizing cap, the one-name limit, `RSLIVE|` ownership, and the same-session
cover rules. Consume the attempt before connecting. Release the session when
that work ends. Gateway polling, scheduled or standing sessions, automatic
reconnect and automatic recovery are prohibited. The exception confers no
authority on any other NY4 process or client.

Rules that keep SPX safe (test-enforced where noted):

1. **Never `reqGlobalCancel`** — cancels every working order account-wide,
   including SPX's. No call site may exist (`test_ib_bridge.py` enforces).
   Cancellation requires a `MAGIS|` orderRef, the configured account, and
   `clientId == 91`.
2. **Never take another system's client ID** — the hazard is grabbing an ID
   while its owner is mid-reconnect. Every SSI socket path must call
   `_system.trading.ib_gateway_registry.assert_ssi_client_id` immediately
   before connecting. The CI scanner rejects unguarded connects and foreign,
   retired, disabled, or role-mismatched defaults.
3. **Connection slots:** the Gateway accepts ~32 API connections total; the
   idle hub holds **zero** sessions. Client 91 opens only for a specific human
   ticket, is released at the end of that work, and is rate-limited by the
   persistent budget/circuit breaker. Client 81 stays disabled; client 82 may
   not connect. Scheduled or recurring Gateway sessions are prohibited.
4. **Market-data lines are one account-wide pool** shared with SPX's option
   NBBO stream. The bridge uses `snapshot=True` only, cancels in `finally`,
   and is leak-tested (50 quotes → 0 open lines, ≤1 concurrent). Keep it
   that way; never add a streaming subscription to the hub.

   **Measured 2026-11-09 17:07-17:10 ET** (spx-0dte
   `scripts/probe_market_data_lines.py --max-expiries 3`, client 19,
   off-hours, owner-approved): no error 101 at 720, 760 and **800**
   simultaneous lines (600/640/680 on 11-07; 504 on 10-27). Nothing above 800
   is proven. spx-0dte's live set streams SPX 440 + SPY/QQQ/TSLA 80 each + at
   most 6 QQQ condor pins = **686** (summed in spx-0dte's IB safety gate,
   `live/test_account_line_budget.py`, PR #787), so every other streaming
   line on the account comes out of the remaining ~114.
5. **`reqAutoOpenOrders` must never appear in this repo** (test-enforced) —
   binding TWS orders is how a hub session could end up owning SPX orders.
6. **Never stop/restart the Gateway process** or flip its global Read-Only
   API toggle. A failed client-18 handshake alone does **not** prove all clients
   are disconnected. spx-0dte's `ibc_guard` restart carve-out requires
   independent evidence that the protected executor is dead, in addition to
   its handshake checks and restart cap. SSI never invokes that carve-out.
   It never restarts where a bounce would only cut another executor: outside
   SPX's session (after SPX's dated option close, 16:00 / 13:00 on an early
   close, or on a day SPX does not trade, stands down or is killed) while any
   other product's executor holds a live lock (2026-11-13), and inside SPX's
   session while another product's executor is demonstrably trading through
   the Gateway (a live lock, its own heartbeat under 60 s old in a trading
   state, IB upstream not lost): it pages a P0 manual decision instead
   (2026-11-30).

   *Note (spx-0dte plan W7, 2026-10-27; a reading of the carve-out, not a
   change to it):* the executor-dead evidence is the **SPX** executor's
   (client 17) and only its. The etf-0dte executors (50-54) and their
   watchdogs (130-134) share this Gateway, and `ibc_guard` reads their lock
   and heartbeat for PAGING only: a dead ETF heartbeat, a missing ETF lock or
   a failed ETF connect never counts toward the one remedial restart, because
   the restart hits SPX (spx-0dte
   `live/test_etf_watchdog.py::GuardEtfEvidenceIsPagingOnly`). An ETF
   watchdog's dead-executor response never touches the Gateway process either.
7. **Background jobs deployed to NY4** (Whisper backfill and other non-Gateway
   batch work) run
   `Nice≥15` + `CPUQuota` + `IOSchedulingClass=idle` so the SPX executor never
   waits on CPU. The host has **2 vCPUs**. Enforced with systemd drop-ins at
   `~/.config/systemd/user/<unit>.service.d/10-spx-coexistence.conf`. Retry loops
   need a real backoff: at the stock `RestartSec=5` the collector produced
   **6,785 restarts and ~315k journal lines in one day** against a Gateway that
   was intentionally down.
9. **NEVER POLL THE GATEWAY FROM THIS REPO. This rule has no exceptions.**
   Broker truth arrives via **IBKR Flex**, which is an HTTPS report service and
   touches no Gateway, no TWS API socket and no client ID. There is no
   `collect` command in this repo and there must never be one again.

   Why this is a rule and not a preference: the hub collector (client 81) held
   a *single* connection at a time and so passed rule 3 for months, while
   opening and closing that connection **every 30 seconds** -- about 780
   connects per session. On Monday 2026-08-24, an ordinary day with no outage,
   systemd logged **213 restarts of it during RTH alone**; on 2026-08-25 it
   logged 1,057 start/stop events before the SPX side masked it. It was a
   standing denial-of-service against the Gateway carrying the live SPX 0DTE
   executor, and it read as healthy the entire time because the thing being
   counted (concurrent sockets) was not the thing doing the harm.

   The three failures that combined, all of which any future design must avoid:
   * **Churn.** A session opened and closed per poll. One bounded session may
     follow a human ticket or the Rule 0 reverse-split exception. Timer-driven
     or repeating connections are prohibited.
   * **Crash-to-restart.** A failed connect escaped and killed the process, so
     an upstream outage became a restart loop. Connection failure must be
     caught in-process with real backoff and a daily cap.
   * **Polling at all.** Nothing on this dashboard needs sub-daily broker
     truth. It is a research and allocation surface, not an execution screen.
     Intraday state belongs to the systems that own it.

   Applies to any future component, in any language, under any name. If a
   design needs a repeating Gateway connection to work, the design is wrong.
   Gateway order actions are single-shot and scoped to a human ticket or the
   verified reverse-split event authorized by Rule 0 (see rule 10).

10. **Order placement, if it exists, is event-driven and never scheduled.**
    No standing Gateway session, no poll loop against IB. A connection may be
    opened only for a specific human ticket or the verified reverse-split
    ticket authorized by Rule 0. Release it when that ticket reaches a terminal
    state and enforce the persistent attempt limit and fail-closed circuit
    breaker. The Hub reads commands from D1 over HTTPS. Reverse-split reads
    its verified local feed and evidence receipts.

11. **`ibc.service` is a session service.** It starts, runs a few hours, and exits
   `0/SUCCESS` after the close; weekends it is down entirely. A
   `ConnectionRefusedError` on 127.0.0.1:**7496** is therefore normal off-hours,
   **not a fault**. Never "fix" it by restarting anything, and never by touching
   `ibc.service` (see rule 6).

**Deployment layout.** The `/opt` + system-systemd runbook under
`portfolio_hub/deploy/README.md` is deprecated and must not be used. The known
NY4 layout is `/home/spx` under `spx` user systemd; its repo is an unversioned
file copy, so a merge does not deploy it. Client 81's collector is disabled and
must not be restored. Broker truth is Flex over HTTPS. The command process may
poll D1, but an idle process holds no Gateway socket.

Local checks that do not touch the Gateway:

```bash
python _system/scripts/check_ib_gateway_registry.py --skip-mirrors --scan-ssi
python _system/scripts/check_ib_gateway_registry.py  # manual cross-repo mirror check
```

## ThetaData seat (one key, one terminal) — DO NOT VIOLATE

The ThetaData key is **shared with spx-0dte, and spx-0dte is the protected
party** — the same standing as the Gateway contract above. Mirrored
machine-wide in `~/.claude/CLAUDE.md`, in spx-0dte's `AGENTS.md` (Rule 0T) and
in ls-algo's `CLAUDE.md`; they must agree.

**One key holds ONE terminal session and the NEWEST login wins.** A second
login invalidates the first one's session: the loser keeps answering
`/v3/terminal/mdds/status` with `CONNECTED` while every data endpoint returns
**HTTP 478**. That is not a crash, so `Restart=always` never fires and the
terminal serves nothing for hours behind green health checks (2026-09-08
twice, 2026-09-10). During the session NY4's terminal is the **live SPX
executor's market-data source**; taking it blinds live trading, and running SPX
on its IB fallback flips its skew gate on ~12.8% of minutes.

**RULE: during the seat window — 07:45–16:15 ET, Mon–Fri, US holidays
excluded — nothing in this repo touches ThetaData**, and **never start a local
ThetaTerminal, at any hour**. The window is wider than RTH on purpose: it runs
from 07:45 (the owner moved it from 08:40 on 2026-09-29, because spx-0dte's
early-ORB pre-open job reads NY4's terminal from 07:55) through spx-0dte's
16:15 pull. If a pull genuinely cannot wait, stop and ask the user in chat and
say why it cannot wait until after 16:15 ET; approval for one such action never
carries to the next.

**What takes or shares the seat here:**

- `_system/research/systematic_flows_volatility/`: `scripts/check_data_access.py`
  and `scripts/collect_and_analyze_event.py` (both `from thetadata import
  ThetaClient` with `THETADATA_API_KEY`: running either is a login, and a login
  takes the seat), and the vendored
  `internal_ls_algo/code_and_config/bucket5_theta.py` (same hazard). Research
  scripts with no schedule, which is exactly why they are easy to run without
  thinking.
- `_external/single_stock_options/pull_greeks_eod.py` (+ `run_overnight.py`,
  `pull_entry_snapshots.py`, `speed_test*.py`; git-ignored): BORROWS NY4's seat
  through spx-0dte's `theta_seat.borrowed_seat()`, never a local terminal, and
  stands aside for the seat window, 16:00–19:00, and while spx-0dte's nightly is
  still running. Halt it with a `STOP` file in that folder.

**The etf-0dte executors are consumers too, through ONE lane.** spx-0dte's
`etf-executor@spy` (client 50), `@qqq` (client 51) and `@tsla` (client 52) read
NY4's terminal for their DECISIONS only, through spx-0dte's
`live/etf_vendor_lane.py` (owner design 2026-10-25, spx-0dte `notes/etf_decision_timing_2026-10-26.md`); IB keeps
their orders, stops and rails. The budget is the STANDARD tier's 4 concurrent
requests: SPX's spot worker, SPX's chain worker (its aligned rounds ride it),
SPX's executor-thread snapshots, and ONE ETF lane. The lane is enforced, not
scheduled:

- an OS lock, `live_paths.etf_vendor_lane_lock_path()`
  (`data/live/etf_vendor_lane.lock` on NY4, flock), held from before a burst to
  its last answer, so only one ETF request is ever out. A lane that cannot take
  it by its first round yields that slot to IB;
- one request in flight per process; 5 whole-expiry snapshots per slot at the
  product's planned second (SPX's S +20 s SPY, +40 s QQQ, +30 s TSLA, mod 60), 24 slots =
  120 requests a product a session, capped at 150; a timeout stops the burst
  and holds the lock 3 s more, because the abandoned request still runs on the
  terminal;
- it needs SPX's vendor-row capture shadow OFF (disarmed in ACTIVE since
  spx-0dte #437).

**The lane ships DISARMED.** Its arming pair,
`enable_vendor_decision_lane_live` (False) and
`vendor_decision_lane_shadow_only` (True), is elided from spx-0dte's release
train at those pins and is armed only on an ETF config
(`live/etf_live_strategy.py`); SPX's config is refused. Arming it (shadow,
then on) is the owner's decision.

**The yield rule (SPX is the protected party).** Before every read the ETF
reads SPX's `heartbeat.json` `risk.data_source.theta_health` and decides that
slot on IB if SPX's feed looks stressed or cannot be seen: heartbeat missing or
older than 20 s, SPX not trading, no vendor witness, terminal unreachable or
disconnected, a new 478, a stall in the last 60 s, a tick older than 5 s, p50
over 80 ms or p95 over 450 ms (3x the 2026-10-23 26/149 ms), p50 over 1.5x its
session baseline, or an SPX tranche due. Three transport failures, three
timeouts, any 478 on its own request, or two SPX stalls overlapping its bursts
switch it off for the session. `DISABLE_ETF_VENDOR_LANE` in `data/live/` (both)
or `data/live/<product>/` stops it without a restart. The lane is live
trading's own use of the seat, like SPX's: it is never a pull, never an agent's
tool, and no test of it may reach the terminal (its tests use fakes).
