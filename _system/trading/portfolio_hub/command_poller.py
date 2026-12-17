"""Hub-side command loop: pull requests, decide locally, transmit locally.

Direction of trust matters more than the mechanics here. The edge never calls
the hub; the hub calls the edge. A compromised Cloudflare function, a stolen
session cookie, or a bug in a Worker can at most create a *request* row. It
cannot reach IB Gateway, cannot approve, and cannot transmit, because the
approval secret and the broker socket both live only on this machine.

The loop is a translation between two state machines:

    edge request row              hub GuardedOrderService
    ----------------              -----------------------
    requested        ->           create()  -> Draft
                                  preview() -> Previewed   (live NBBO + whatIf)
    previewed        <-           issue_approval()          (token stays here)
    approved         ->           approve() + submit()      -> Acknowledged
    acknowledged     <-           broker status / executions

Timing is the constraint that shapes everything. GuardedOrderService enforces
`quote_max_age_seconds` (10s) and `approval_ttl_seconds` (120s), so the preview
cannot be precomputed or cached, and the whole preview -> human -> submit round
trip has to fit inside two minutes *including* both poll latencies. A cron would
miss every time. While a ticket is *recently* open the loop runs at
ACTIVE_POLL_SECONDS; otherwise it backs off to IDLE_POLL_SECONDS.

Every tick peeks before it claims. A claim is a signed POST that reserves a nonce
row in D1 before it looks for work, so claiming both queues on every idle tick
wrote two rows every 15 seconds -- ~34k billed row writes a day plus ~10k more
when retention deleted them, most of the free tier's 100k, to learn that there
was nothing to do. The peek is signed but read-only and reserves no nonce (see
dashboard/functions/api/v2/portfolio/ingest/peek.js for why a replay is
harmless), so an idle tick now writes nothing. A queue is claimed only when the
peek says it has claimable work, which is exactly when the claim would have
returned something, so the loop's behaviour with work in hand is unchanged.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from contextlib import contextmanager

from _system.trading.sleeves.symbol_claims import SymbolClaims

from .allocation_policy import etf_0dte_ticket_refusal, load_rs_symbol_claims, reverse_split_ticket_refusal
from .orders import GuardedOrderService, OrderIntent
from .publisher import signed_headers

ACTIVE_POLL_SECONDS = 1.0
IDLE_POLL_SECONDS = 15.0

PEEK_PATH = "/api/v2/portfolio/ingest/peek"
# The peek reserves no nonce, so it must never be a valid request anywhere else.
# It signs under its own domain (the edge verifies "peek\n<ts>\n<nonce>\n<body>"
# only on the peek route) and says what it is in the signed body; the claim
# routes refuse a "peek" body even if it were somehow signed the claim way.
PEEK_SIGNATURE_DOMAIN = "peek"
PEEK_PURPOSE = "peek"
CLAIM_PURPOSE = "claim"
# How long to stop asking once the edge says it has no peek route (404/405, or
# a Pages fallback page instead of JSON). Until the edge half deploys, the loop
# claims directly -- exactly its old behaviour -- and re-probes this often, so
# the two halves can ship in either order and the saving starts on its own.
PEEK_RETRY_SECONDS = 600.0
# States where a human or the broker still owes us something, so the desk is
# "open" and the loop must stay responsive.
OPEN_STATES = {"requested", "drafting", "previewed", "approved", "submitting"}
# The subset this loop can advance by itself. Everything else in OPEN_STATES is
# waiting on somebody who is not this process.
ACTIONABLE_STATES = {"requested", "approved"}

# How long an open ticket may hold the loop at ACTIVE_POLL_SECONDS.
#
# The fast cadence exists for one thing: the preview -> human -> submit round
# trip, which GuardedOrderService bounds at approval_ttl_seconds (120s). Nothing
# legitimate needs 1 Hz polling after that window closes. Membership in
# OPEN_STATES cannot be the test, because `previewed` and `submitting` are open
# but not actionable -- no tick can move them -- so one ticket parked in either
# used to pin the loop at 1 Hz for as long as the row existed. Each of those
# ticks is two signed calls, each inserting a row into portfolio_ingest_nonces:
# ~86k ticks a day against a free tier that allows 100k row writes. On Sunday
# 2026-09-06, with no CI data lane running and only this loop and the 5-minute
# publisher touching D1, the quota reset at 00:00 UTC and was exhausted again by
# 04:39 UTC, which left `d1 migrations apply` unable to land 0014-0016 for three
# days running. A live desk is a *recent* desk; this is the clock that says so.
LIVE_REQUEST_SECONDS = 300.0


def row_age_seconds(row: dict[str, Any], now: datetime) -> float | None:
    """Seconds since `row` was created, or None when that cannot be read.

    D1 stamps `created_at` with `new Date().toISOString()`, so the value is UTC
    with a trailing `Z`. Callers treat an unreadable stamp as *not* live: the
    failure being guarded against is a loop that never slows down, so a broken
    clock has to fall back to the slow cadence, never to the fast one.
    """
    raw = row.get("created_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (now - stamp).total_seconds()


def is_live_work(row: dict[str, Any], now: datetime) -> bool:
    """True while `row` is recent enough to justify ACTIVE_POLL_SECONDS."""
    age = row_age_seconds(row, now)
    return age is not None and age <= LIVE_REQUEST_SECONDS


class PeekUnavailable(RuntimeError):
    """The edge has no peek route yet, or answered with something that is not a peek."""


@dataclass(frozen=True)
class ChannelConfig:
    base_url: str
    token: str
    account_alias: str
    timeout: int = 15


class OrderCommandChannel:
    """Signed HTTP client for the edge command tables."""

    def __init__(self, config: ChannelConfig):
        if not config.base_url.startswith("https://") and not config.base_url.startswith("http://127.0.0.1"):
            raise ValueError("command channel requires HTTPS outside loopback")
        if len(config.token) < 32:
            raise ValueError("command channel token must be at least 32 characters")
        self.config = config

    def _call(self, path: str, payload: dict[str, Any] | None = None, method: str = "POST",
              domain: str | None = None) -> dict[str, Any]:
        body = json.dumps(payload or {}, sort_keys=True, separators=(",", ":")).encode()
        request = urllib.request.Request(
            f"{self.config.base_url.rstrip('/')}{path}",
            data=body if method != "GET" else None,
            method=method,
            headers=signed_headers(self.config.token, body, domain=domain),
        )
        with urllib.request.urlopen(request, timeout=self.config.timeout) as response:
            return json.loads(response.read() or b"{}")

    def peek(self) -> dict[str, int]:
        """Ask whether a claim would find work, without reserving a nonce.

        Raises PeekUnavailable when the edge predates the route: Pages answers a
        POST to a path with no Function 405 (404 is treated the same), and a GET
        would get the SPA's index.html with 200, which is why this is a POST and
        why a non-JSON answer also counts as "not deployed".
        """
        try:
            payload = self._call(PEEK_PATH, {"account_alias": self.config.account_alias, "purpose": PEEK_PURPOSE},
                                 domain=PEEK_SIGNATURE_DOMAIN)
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 405):
                raise PeekUnavailable(f"peek route answered HTTP {exc.code}") from exc
            raise
        except ValueError as exc:  # json.JSONDecodeError: a page, not a peek
            raise PeekUnavailable("peek route answered with a non-JSON body") from exc
        claimable = payload.get("claimable") if isinstance(payload, dict) else None
        if not isinstance(claimable, dict):
            raise PeekUnavailable("peek response carried no claimable counts")
        return {
            "order_requests": int(claimable.get("order_requests") or 0),
            "contract_lookups": int(claimable.get("contract_lookups") or 0),
        }

    def claim(self) -> list[dict[str, Any]]:
        """Take pending requests for this account. Claiming is idempotent."""
        payload = self._call("/api/v2/portfolio/ingest/order-requests/claim",
                             {"account_alias": self.config.account_alias, "purpose": CLAIM_PURPOSE})
        return payload.get("requests") or []

    def publish(self, request_id: str, update: dict[str, Any]) -> None:
        self._call("/api/v2/portfolio/ingest/order-requests/publish",
                   {"account_alias": self.config.account_alias, "request_id": request_id, **update})

    def claim_lookups(self) -> list[dict[str, Any]]:
        """Take pending contract questions. Same pull-only direction as orders."""
        payload = self._call("/api/v2/portfolio/ingest/contract-lookups/claim",
                             {"account_alias": self.config.account_alias, "purpose": CLAIM_PURPOSE})
        return payload.get("lookups") or []

    def publish_lookup(self, lookup_id: str, update: dict[str, Any]) -> None:
        self._call("/api/v2/portfolio/ingest/contract-lookups/publish",
                   {"account_alias": self.config.account_alias, "lookup_id": lookup_id, **update})


class OrderCommandLoop:
    def __init__(self, service: GuardedOrderService, channel: OrderCommandChannel, *,
                 account_alias: str, live_enabled: bool = False, options_enabled: bool = False,
                 sessions: Any = None, clock=time.monotonic,
                 symbol_claims: Callable[[], SymbolClaims] | None = None):
        # reverse-split's claims, re-read for every ticket at draft and again
        # before submit: RS can claim a name inside the approval window. A file
        # read, never a socket. Default: IB_ACCOUNT_SYMBOL_CLAIMS_DIR.
        self.symbol_claims = symbol_claims or load_rs_symbol_claims
        # `sessions` is a GatewaySessionFactory. When present the loop holds NO
        # standing IB connection: it polls D1 over HTTPS, and opens a Gateway
        # session only around the broker work a claimed ticket actually needs
        # (CLAUDE.md rule 10). When absent the service's broker is used directly,
        # which is how the drills and tests run without ib_async.
        self.sessions = sessions
        self.service = service
        self.channel = channel
        self.account_alias = account_alias
        self.live_enabled = live_enabled
        # Deliberately separate from live_enabled. Turning on live stock trading
        # is a decision about this desk; turning on options is a decision about a
        # different instrument with different failure modes, and one flag for
        # both would mean the second decision got made by accident.
        self.options_enabled = options_enabled
        # Monotonic time before which the peek is not tried again, after the
        # edge said it has no peek route. 0 means "try it".
        self._clock = clock
        self._peek_retry_at = 0.0

    # ------------------------------------------------------------------ loop

    def run_forever(self, *, sleep=time.sleep) -> None:  # pragma: no cover - long running
        while True:
            try:
                busy = self.tick()
            except Exception as exc:
                # A channel or broker fault must not kill the loop; the next tick
                # re-reads authoritative state from the ledger and the broker.
                print(f"order command loop error: {exc}", flush=True)
                busy = False
            sleep(ACTIVE_POLL_SECONDS if busy else IDLE_POLL_SECONDS)

    def tick(self) -> bool:
        """Advance every claimable request one step. Returns True while the desk is live.

        Both claims are HTTPS calls to D1. Nothing here touches IB, and on a
        quiet desk -- which is nearly always -- this function returns having made
        no Gateway contact whatsoever. That is the whole design: the connection
        follows a human action, never a timer.

        The return value only chooses the next sleep. Work is still advanced on
        every tick regardless of cadence, so a ticket that has aged out of the
        fast window is not abandoned -- it is served at IDLE_POLL_SECONDS, which
        is still well inside the 120s approval TTL.
        """
        work = self._peek()
        if work is None:
            # No peek available (edge not deployed yet, or it failed this tick):
            # claim both queues, which is what every tick used to do.
            requests = self.channel.claim()
            lookups = self._claim_lookups()
        else:
            # Claim only a queue the peek says has claimable work. When it says
            # zero, the claim would have returned nothing, so skipping it changes
            # no outcome -- it only skips the nonce row the claim would write.
            requests = self.channel.claim() if work["order_requests"] > 0 else []
            lookups = self._claim_lookups() if work["contract_lookups"] > 0 else []
        actionable = [row for row in requests if row.get("state") in ACTIONABLE_STATES]
        now = datetime.now(timezone.utc)
        live_desk = any(
            is_live_work(row, now)
            for row in (*(r for r in requests if r.get("state") in OPEN_STATES), *lookups)
        )

        if not actionable and not lookups:
            return live_desk

        # One session for everything this tick needs, then released. Opening one
        # per call would multiply connection events by the number of tickets.
        purpose = f"{len(actionable)} ticket(s), {len(lookups)} lookup(s)"
        try:
            with self._broker(purpose) as broker:
                self._resolve_lookups(broker, lookups)
                for row in actionable:
                    try:
                        if row.get("state") == "requested":
                            self._draft_and_preview(row, broker)
                        else:
                            self._approve_and_submit(row, broker)
                    except Exception as exc:
                        # Reject the request rather than leaving a ticket that looks live.
                        self.channel.publish(row["request_id"], {"state": "rejected", "reject_reason": str(exc)})
        except Exception as exc:
            # The session itself could not be opened -- budget spent, breaker
            # open, or the Gateway refused. Every waiting ticket is told why and
            # nothing is retried. A human resubmitting is the retry mechanism.
            for row in actionable:
                self.channel.publish(row["request_id"], {"state": "rejected", "reject_reason": str(exc)})
            for row in lookups:
                self.channel.publish_lookup(row["lookup_id"], {"state": "failed", "error": str(exc)})
        return live_desk

    @contextmanager
    def _broker(self, purpose: str):
        """The broker for this tick: a short-lived session, or the injected one."""
        if self.sessions is None:
            yield self.service.broker
            return
        with self.sessions.session(purpose) as broker:
            # GuardedOrderService holds its broker for the length of a call, so
            # the session's broker is swapped in for the duration and removed
            # after. Leaving it attached would give the service a handle to a
            # disconnected object between ticks.
            previous = self.service.broker
            self.service.broker = broker
            try:
                yield broker
            finally:
                self.service.broker = previous

    def _peek(self) -> dict[str, int] | None:
        """The peek's claimable counts, or None to fall back to claiming both queues."""
        peek = getattr(self.channel, "peek", None)
        if peek is None or self._clock() < self._peek_retry_at:
            return None
        try:
            return peek()
        except PeekUnavailable as exc:
            self._peek_retry_at = self._clock() + PEEK_RETRY_SECONDS
            print(f"order command peek unavailable ({exc}); claiming directly for "
                  f"{PEEK_RETRY_SECONDS:.0f}s", flush=True)
            return None
        except Exception as exc:
            # Anything else (a 5xx, a timeout): this tick claims directly, which is
            # never worse than the loop before the peek existed.
            print(f"order command peek failed: {exc}; claiming directly this tick", flush=True)
            return None

    def _claim_lookups(self) -> list[dict[str, Any]]:
        try:
            return self.channel.claim_lookups()
        except Exception as exc:
            print(f"contract lookup claim failed: {exc}", flush=True)
            return []

    def _resolve_lookups(self, broker: Any, lookups: list[dict[str, Any]]) -> bool:
        """Answer contract questions on an already-open session.

        A failed lookup is published as `failed` with its reason rather than
        left to time out. A picker that spins forever teaches people to retype
        the conId by hand, which is the habit this whole path exists to remove.
        """
        for row in lookups:
            try:
                matches = broker.resolve(row)
                if not matches:
                    self.channel.publish_lookup(row["lookup_id"], {
                        "state": "failed",
                        "error": f"IBKR returned no contract for {row.get('symbol')}.",
                    })
                    continue
                self.channel.publish_lookup(row["lookup_id"], {"state": "resolved", "matches": matches})
            except Exception as exc:
                self.channel.publish_lookup(row["lookup_id"], {"state": "failed", "error": str(exc)})
        return bool(lookups)

    # ----------------------------------------------------------------- steps

    def _draft_and_preview(self, row: dict[str, Any], broker: Any = None) -> None:
        """Draft in the ledger, then price it against the live book right now."""
        if row.get("mode") == "live" and not self.live_enabled:
            self.channel.publish(row["request_id"], {
                "state": "rejected",
                "reject_reason": "Live transmission is disabled on the hub (interlock off).",
            })
            return
        if str(row.get("sec_type") or "").upper() == "OPT" and not self.options_enabled:
            self.channel.publish(row["request_id"], {
                "state": "rejected",
                "reject_reason": "Option orders are disabled on the hub (options interlock off).",
            })
            return

        # Identity comes from IBKR, never from the row. The browser supplied the
        # conId; asking the broker what that conId actually is turns the ticket
        # from "what the page claimed" into "what would be sent", and any
        # disagreement between the two shows up in the fingerprint the human is
        # asked to confirm.
        identity = self._identity(row, broker)
        # Judged on what IBKR says the conId is, never on the form. A SPY / QQQ /
        # TSLA / NVDA / AMZN contract is etf-0dte's, and nothing is drafted for it.
        refusal = etf_0dte_ticket_refusal(identity)
        if refusal:
            self.channel.publish(row["request_id"], {"state": "rejected", "reject_reason": refusal})
            return
        # A reverse-split claimed name, any side -- a short_framework cover is
        # reduce-only against the account-wide position, which RS's short
        # satisfies -- and every ticket while the claims cannot be read.
        refusal = reverse_split_ticket_refusal(identity, self.symbol_claims())
        if refusal:
            self.channel.publish(row["request_id"], {"state": "rejected", "reject_reason": refusal})
            return
        intent = OrderIntent(
            account_alias=self.account_alias,
            conid=int(row["conid"]),
            contract_fingerprint=identity["fingerprint"],
            action=row["action"],
            quantity=Decimal(str(row["quantity_decimal"])),
            limit_price=Decimal(str(row["limit_price_decimal"])),
            owner=row["owner"],
            strategy=row.get("strategy") or "single_stock",
            mode=row.get("mode") or "dry_run",
            tif=row.get("tif") or "DAY",
            outside_rth=bool(row.get("outside_rth")),
            reduce_only=(row["action"] == "BUY") if row.get("strategy") == "short_framework" else None,
        )
        if row.get("strategy") == "short_framework":
            draft = self.service.create(intent, framework_binding=row.get("rationale"))
        else:
            draft = self.service.create(intent)
        self.channel.publish(row["request_id"], {"state": "drafting", "intent_uuid": draft["intent_uuid"]})

        previewed = self.service.preview(draft["intent_uuid"])
        if previewed["state"] != "Previewed":
            # preview() encodes its own refusal (stale quote, price band, tick,
            # reduce-only, notional) as a Rejected transition with a reason.
            self.channel.publish(row["request_id"], {
                "state": "rejected",
                "intent_uuid": draft["intent_uuid"],
                "reject_reason": self._latest_reason(draft["intent_uuid"]),
            })
            return

        # The HMAC token is issued and stored here and is never published. The
        # browser only ever sees the fingerprint and the expiry.
        approval = self.service.issue_approval(draft["intent_uuid"])
        self.channel.publish(row["request_id"], {
            "state": "previewed",
            "intent_uuid": draft["intent_uuid"],
            "contract_fingerprint": approval["contract_fingerprint"],
            "approval_expires_at": approval["expires_at"],
            "preview": self._preview_payload(draft["intent_uuid"]),
            # Echo the qualified identity back so the ticket shows the contract
            # IBKR named, not the one the form was filled in with.
            "local_symbol": identity.get("local_symbol"),
            "expiry": identity.get("expiry"),
            "strike_decimal": None if identity.get("strike") is None else str(identity["strike"]),
            "right_code": identity.get("right"),
            "multiplier_decimal": None if identity.get("multiplier") is None else str(identity["multiplier"]),
            "trading_class": identity.get("trading_class"),
            "exchange": identity.get("exchange"),
            "currency": identity.get("currency"),
        })

    def _approve_and_submit(self, row: dict[str, Any], broker: Any = None) -> None:
        """Re-verify the approval against the hub's own token, then transmit."""
        intent_uuid = row.get("intent_uuid")
        if not intent_uuid:
            raise ValueError("approved request has no hub intent")
        order = self.service.get(intent_uuid)
        # A stock claim can also block an option with a different conId. Use
        # the broker's identity, including the underlying, when claims exist.
        claims = self.symbol_claims()
        identity = {"conid": order["conid"]}
        if claims.active() and not claims.unreadable:
            identity = self._identity({**row, "conid": order["conid"]}, broker)
        refusal = reverse_split_ticket_refusal(identity, claims)
        if refusal:
            self.service.refuse(intent_uuid, "reverse_split_symbol_claim", {"detail": refusal})
            self.channel.publish(row["request_id"], {"state": "rejected", "reject_reason": refusal})
            return
        # The edge's approval is a human signal. Authority comes from the token
        # this process issued and still holds.
        self.service.approve(
            intent_uuid,
            token=order["approval_hash"],
            contract_fingerprint=row["approved_fingerprint"],
        )
        self.channel.publish(row["request_id"], {"state": "submitting"})
        submitted = self.service.submit(intent_uuid)
        self.channel.publish(row["request_id"], {
            "state": self._edge_state(submitted["state"]),
            "broker_status": submitted["state"],
            "order_ref": submitted.get("order_ref"),
            "client_id": submitted.get("client_id"),
            "order_id": submitted.get("order_id"),
            "perm_id": submitted.get("perm_id"),
            "reject_reason": self._latest_reason(intent_uuid) if submitted["state"] == "Rejected" else None,
        })

    # --------------------------------------------------------------- helpers

    def _identity(self, row: dict[str, Any], broker: Any = None) -> dict[str, Any]:
        """Ask the broker what this conId is, and refuse if it is not what was asked for.

        The old version built the fingerprint from the request row itself, which
        made it a restatement of the browser's claim rather than a check on it:
        every stock ticket fingerprinted as "<conid>|STK||SMART" because the
        table has no exchange column and the form never set a currency.

        The security type cross-check matters more than it looks. A form that
        says STK while the conId is an option would otherwise sail through --
        conId is what actually gets sent, so the ticket would have been priced,
        approved and transmitted as an option while every screen said stock.
        """
        identity = (broker or self.service.broker).contract_identity(int(row["conid"]))
        wanted = str(row.get("sec_type") or "").upper()
        got = str(identity.get("sec_type") or "").upper()
        if wanted and got and wanted != got:
            raise ValueError(f"conId {row['conid']} is a {got}, not the {wanted} this ticket claims")
        return identity

    @staticmethod
    def _edge_state(hub_state: str) -> str:
        return {
            "Acknowledged": "acknowledged", "PartiallyFilled": "acknowledged",
            "Filled": "filled", "Cancelled": "cancelled", "Rejected": "rejected",
            "SubmitUncertain": "submitting",
        }.get(hub_state, "submitting")

    def _latest_reason(self, intent_uuid: str) -> str | None:
        row = self.service.ledger.connection.execute(
            "SELECT event_type, payload_json FROM order_events WHERE intent_uuid=? ORDER BY rowid DESC LIMIT 1",
            (intent_uuid,),
        ).fetchone()
        return dict(row)["event_type"] if row else None

    def _preview_payload(self, intent_uuid: str) -> dict[str, Any]:
        row = self.service.ledger.connection.execute(
            "SELECT payload_json FROM order_events WHERE intent_uuid=? AND event_type='preview_completed' ORDER BY rowid DESC LIMIT 1",
            (intent_uuid,),
        ).fetchone()
        return json.loads(dict(row)["payload_json"]) if row else {}
