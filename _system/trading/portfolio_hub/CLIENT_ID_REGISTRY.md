# IB Gateway client and order ownership ADR

Status: implemented. The machine-readable registry is authoritative.

## Canonical registry

Source: `_system/trading/ib_gateway_client_registry.v1.json`

- Registry version: `2026-11-30.1`
- Canonical SHA-256: `96fdaf93bdd1278b45b3e1c1778e8421eb0e94f5262e7248b7b1e8c59ffceedb`
- Local validation:
  `python _system/scripts/check_ib_gateway_registry.py --skip-mirrors`
- Manual cross-repo mirror validation:
  `python _system/scripts/check_ib_gateway_registry.py`

Prose tables do not allocate IDs. A new or changed ID must land in the canonical
JSON and all repo mirrors before first use.

| SSI role | Client ID | Access/status | Connection rule |
|---|---:|---|---|
| Legacy Drew sleeve | 71 | transmit / active | Legacy sleeve path only |
| Legacy Michael sleeve | 72 | transmit / active | Legacy sleeve path only |
| Legacy sleeve sync | 73 | read-only / active | Must connect with `readonly=True` |
| Retired collector | 81 | none / disabled-reserved | **Never connect or re-enable** |
| Future observer | 82 | none / reserved | Reservation metadata; **never connect** |
| Portfolio hub order bridge | 91 | transmit / active | Exact human ticket only; sole hub transmitter |

The cross-system allocation is SPX 17/18/19/87/88/97; LS client 0 is
disabled-reserved because `ib_insync` auto-binds open orders for client zero.
LS client 83 is the read-only stale-order interlock, with 41/77/90/198 plus leased pool 100–123
(124–129 freed in `2026-11-30.1`, when LS's process ceiling `MAX_TWS_CLIENTS` went 26 → 16);
etf-0dte uses 50/51/52/53/54 (SPY/QQQ/TSLA/NVDA/AMZN executors),
130/131/132/133/134 (their +80 watchdogs) and 150/151/152/153/154 (their +100
morning unwinds of delivered shares), with order-ref prefixes `SPY0DTE|` /
`QQQ0DTE|` / `TSLA0DTE|` / `NVDA0DTE|` / `AMZN0DTE|`;
reverse-split (small-cap stock shorts, `_system/trading/rs_paper_executor` and its
live successor) uses 60 (executor) and 140 (reserved dead-executor watchdog), with
order-ref prefix `RSLIVE|` -- that allocation lands in the canonical JSON through
its own change, and until it does these two IDs are not allocated;
SSI uses 71/72/73/81/82/91. Retired
IDs and ranges are recorded in the same JSON and may not be reused.

## Connection invariant

`_system.trading.ib_gateway_registry.assert_ssi_client_id` runs immediately
before both SSI raw Gateway connect paths. It proves ownership, role, status,
access, and read-only requirements before a socket opens. The CI scanner also
covers raw connects, Python CLI/environment defaults, TOML/YAML/JSON config,
shell defaults, and systemd settings. Historical Markdown prose is excluded
from allocation scanning.

The idle portfolio hub holds zero Gateway sessions. Client 91 is created only
in response to a specific human ticket, is bounded to that work, and is closed
in a `finally`. The command loop polls D1 over HTTPS, not Gateway. Broker truth
comes from Flex over HTTPS. There is no collector and no recurring Gateway
session.

Gateway restart authority remains outside SSI. A failed ibc_guard handshake
does not establish that every client is disconnected. Any spx-0dte remedial
restart requires independent evidence that the protected executor is dead in
addition to the guard's other limits.

## Recovery invariant

Before accepting commands, startup recovery reads open orders, classifies each
one by positive ownership, and refuses an unresolved `MAGIS|` namespace.
Uncertain-send reconciliation also checks completed orders. Manual,
foreign, and legacy orders are visible and never bound, modified, or cancelled.
`reqGlobalCancel` is prohibited. etf-0dte's `SPY0DTE|` / `QQQ0DTE|` / `TSLA0DTE|` /
`NVDA0DTE|` / `AMZN0DTE|` orders (clients 50-54, watchdogs 130-134, and the
morning unwind of a delivery on 150-154) are foreign by the same rule, even on client 91,
with no special case in the bridge (`tests/test_ib_bridge.py`); the order loop
also refuses to draft any SPY, QQQ, TSLA, NVDA or AMZN ticket
(`allocation_policy.etf_0dte_ticket_refusal`).

reverse-split's `RSLIVE|` orders (client 60, watchdog 140) are foreign by the
same rule, also with no special case in the bridge (`tests/test_ib_bridge.py`).
The Rule 0 exceptions `ny4_rs_client60_automatic.v1` (same session) and
`ny4_rs_client60_split_open_five.v1` (separate owner arm, post-split entry,
fifth session cover) apply exclusively to the reverse-split executor.
The [NY4 operating agreement](../rs_paper_executor/NY4_SPLIT_FIVE.md) binds
the latter to one shared daily attempt and a confirmed carry. Client 91
continues to require a human ticket.
Its positions carry no ref, so RS names them in a symbol-claims file
(`<IB_ACCOUNT_SYMBOL_CLAIMS_DIR>/reverse-split.json`, default
`/var/lib/ib-account-claims`, schema `ib_account_symbol_claims.v1`, reader
`sleeves/symbol_claims.py`). The order loop refuses any ticket -- either side,
any sec type, a reduce-only `short_framework` cover included, since that check
reads the account-wide position RS's short satisfies -- whose conId or symbol /
underlying an active claim names, once at draft and again before submit
(`allocation_policy.reverse_split_ticket_refusal`). While that file is
configured but unreadable, the loop drafts nothing at all.

Positive hub ownership requires all three: a `MAGIS|` orderRef, the configured
account, and client ID 91. `find_owned_order`, startup recovery, and cancellation
enforce the same tuple. If transport fails after `placeOrder` and before
acknowledgement, the intent becomes `SubmitUncertain`. Retry is prohibited until
reconciliation by that ownership tuple plus broker IDs and executions resolves
the state.

## Live gate

Live mode remains disabled until SPX and LS stamp and soak positive orderRefs, all working orders classify, Gateway restart/cancel-fill-race/partial-fill/uncertain-send scenarios pass, the watchdog and backups are active, and a capped allowlisted live canary is explicitly approved.
