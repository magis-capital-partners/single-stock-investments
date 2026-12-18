"""RS paper state machine: proposals are inputs, never order authority."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import timedelta
import json
import math
from zoneinfo import ZoneInfo

from .borrow_budget import project as project_borrow_budget
from .execution_quality import quote_observation
from .inbox import require_eligibility, require_entry_eligibility, require_local_market_evidence
from .rule201 import entry_pricing
from .pilot_timing import require_entry_window
from .clipping import open_entry_plans
from .journal import TERMINAL
from .policy import Calendar
from .safety import (
    PROTECTED_SYMBOLS,
    SafetyError,
    fresh,
    integer,
    number,
    owned_order,
    timestamp,
)

class BrokerSnapshotMismatch(SafetyError):
    """Account and execution responses disagree on a quantity."""


class Executor:
    def __init__(
        self,
        endpoint,
        policy,
        journal,
        broker,
        calendar=None,
        kill_switch=lambda: False,
        transmit=lambda: (True, "paper"),
        claims=None,
        book=None,
    ):
        self.endpoint = endpoint.validate()
        # Live needs every account-sharing guard wired; paper may run without.
        if endpoint.live and (claims is None or book is None):
            raise SafetyError("live executor requires symbol claims and book margin")
        self.transmit, self.claims, self.book = transmit, claims, book
        # Input freshness the run loop measured (operations feed clocks); the
        # heartbeat carries it so shadow-report can tell a live process with a
        # dead feed from a session where both were up.
        self.source_status = {}
        self.policy = policy.validate()
        if self.endpoint.live and self.policy.entry_clip_notional is not None:
            raise SafetyError("clipped entries require the paper executor")
        self.policy.require_quote_capacity(getattr(broker, "max_data_lines", 0))
        self.journal, self.broker = journal, broker
        self.calendar = calendar or Calendar()
        self.kill_switch = kill_switch
        identity = {
            "account": endpoint.account,
            "client_id": endpoint.client_id,
            "port": endpoint.port,
        }
        if journal.get("endpoint", identity) != identity:
            raise SafetyError("journal belongs to another paper endpoint")
        journal.set("endpoint", identity)

    def alert(self, now, kind, detail):
        self.journal.event(now, kind, detail)

    def halt(self, now, reason):
        if self.journal.get("entry_halt") != reason:
            self.journal.set("entry_halt", reason)
            self.alert(now, "entry_halt", {"reason": reason})

    def killed(self):
        if self.kill_switch():
            self.journal.set("kill", True)
        return self.journal.get("kill", False)

    async def resume_entries(self, now):
        await self.reconcile(now)
        day = timestamp(now).astimezone(ZoneInfo("America/New_York")).date().isoformat()
        if self.killed() or self.journal.get("daily_loss_day") == day:
            raise SafetyError("kill/daily-loss halt cannot be resumed")
        if any(o["state"] not in TERMINAL for o in self.journal.rows("orders")):
            raise SafetyError("resolve orders before acknowledging a recovery halt")
        self.journal.set("entry_halt", None)
        self.alert(now, "operator_resume", {"paper_only": True})

    async def reconcile(self, now):
        # IBKR reports fills, orders and positions independently. Re-read a
        # complete snapshot before acting on a quantity mismatch. A persistent
        # mismatch or an identity failure still stops the caller.
        for delay in (0.25, 0.5):
            try:
                return self._reconcile_snapshot(await self.broker.snapshot(), now)
            except BrokerSnapshotMismatch:
                await asyncio.sleep(delay)
                now = self.broker.now()
        return self._reconcile_snapshot(await self.broker.snapshot(), now)

    def _reconcile_snapshot(self, snap, now):
        if (
            snap.get("account") != self.endpoint.account
            or snap.get("complete") is not True
        ):
            raise SafetyError("incomplete/wrong-account broker snapshot")
        fresh(snap.get("at"), now, self.policy.evidence_age_seconds)
        known = {o["ref"]: o for o in self.journal.rows("orders")}
        expected = {}
        for pos in self.journal.rows("positions"):
            if pos["shares"]:
                expected[pos["conid"]] = expected.get(pos["conid"], 0) - pos["shares"]
        fills, seen = [], set()
        for fill in snap.get("executions", []):
            if not owned_order(fill, self.endpoint, known):
                continue
            row = known[fill["ref"]]
            if fill.get("conid") != row["conid"] or fill.get("side") != row["side"]:
                raise SafetyError("execution contract/side mismatch")
            if row["order_id"] and fill.get("order_id") != row["order_id"]:
                raise SafetyError("execution broker order identity conflict")
            fresh(fill.get("at"), now, 366 * 86400)
            exec_id = str(fill["exec_id"])
            shares = integer(fill["shares"], minimum=1)
            fills.append((
                fill["ref"],
                exec_id,
                shares,
                number(fill["price"], minimum=0.000001),
                fill["at"],
                number(fill["commission"], minimum=0),
                fill.get("commission_source", "unknown"),
                fill.get("quote_observation"),
            ))
            if exec_id not in seen and not self.journal.db.execute(
                "SELECT 1 FROM fills WHERE exec_id=?", (exec_id,)
            ).fetchone():
                conid = row["conid"]
                change = shares if row["side"] == "BUY" else -shares
                expected[conid] = expected.get(conid, 0) + change
            seen.add(exec_id)
        # Confirm the resulting position (including a final cover to zero)
        # before recording the fill. A retry still knows which fills are new.
        for conid, qty in expected.items():
            if snap.get("positions", {}).get(conid, 0) != qty:
                raise BrokerSnapshotMismatch(
                    "paper position mismatch; automatic entries/covers suspended"
                )
        for fill in fills:
            self.journal.fill(*fill, observed_at=now)
            if fill[-1] is not None and hasattr(self.broker, "release_fill_quote"):
                self.broker.release_fill_quote(fill[1])
        for row in snap.get("orders", []):
            if not owned_order(row, self.endpoint, known):
                continue
            local = self.journal.db.execute(
                "SELECT *FROM orders WHERE ref=?", (row["ref"],)
            ).fetchone()
            if row.get("conid") != local["conid"] or row.get("side") != local["side"]:
                raise SafetyError("order identity conflict")
            if local["order_id"] and row.get("order_id") != local["order_id"]:
                raise SafetyError(
                    "duplicate broker orders share an operation reference"
                )
            if integer(row["shares"], minimum=1) != local["shares"]:
                raise SafetyError("broker/local order quantity conflict")
            if integer(row.get("filled", 0)) != local["filled"]:
                raise BrokerSnapshotMismatch("broker fill quantity not reconciled to executions")
            state = row["state"]
            if state == "filled" and local["filled"] != local["shares"]:
                raise SafetyError("broker reports a filled order without full executions")
            if state not in TERMINAL | {"working"}:
                state = "uncertain"
            self.journal.reconcile_order(row["ref"], state, row["order_id"], row.get("perm_id", 0), now)
            if state == "rejected" and local["state"] != state and local["side"] == "SELL":
                self.alert(now, "entry_rejected", {"ref": row["ref"], "retry": False})
        # Absence from an open-orders response does not prove rejection or no fill.
        if any(
            o["state"] not in TERMINAL
            and not any(r.get("ref") == o["ref"] for r in snap.get("orders", []))
            for o in self.journal.rows("orders")
        ):
            raise SafetyError("previous order outcome remains uncertain")
        return snap

    def cushion(self, snap):
        nav = number(snap.get("nav"), "NAV", minimum=1)
        return number(snap.get("excess_liquidity"), "ExcessLiquidity", minimum=0) / nav

    def release_flat_claims(self, now):
        """A flat name with no unresolved order is released after the NEXT session
        close, so a late cover fill or a recall settles before another system
        may trade it. Never released immediately."""
        if self.claims is None:
            return
        open_conids = {x["conid"] for x in self.journal.rows("positions") if x["shares"]}
        open_conids |= {
            x["conid"] for x in self.journal.rows("orders") if x["state"] not in TERMINAL
        }
        if self.policy.entry_clip_notional is not None:
            plans = open_entry_plans(self.journal, self.journal.rows("orders"), now)
            open_conids.update(plan.original["conid"] for plan in plans.values())
        for symbol, row in self.claims.load()["claims"].items():
            if row.get("release_after") is None and row["conid"] not in open_conids:
                self.claims.release(symbol, self.calendar.next_close_after(now), now)

    def validate_signal(self, signal, now, *, live_pilot=False, continuing=False):
        p = self.policy
        if not self.calendar.session(now):
            raise SafetyError("outside regular trading session")
        for field in (
            "id",
            "action_id",
            "cik",
            "ticker",
            "source_sha256",
            "published_at",
            "first_seen_at",
        ):
            if not signal.get(field):
                raise SafetyError("signal field missing: " + field)
        import re

        if not re.fullmatch(r"[a-f0-9]{64}", signal["source_sha256"]):
            raise SafetyError("primary source hash required")
        if not re.fullmatch(r"[A-Z][A-Z0-9.]{0,11}", signal["ticker"]):
            raise SafetyError("invalid common-share symbol")
        if signal["ticker"] in PROTECTED_SYMBOLS:
            raise SafetyError("symbol belongs to another system's product")
        if integer(signal["cik"], "CIK", minimum=1) <= 0:
            raise SafetyError("invalid CIK")
        if signal.get("status") != "scheduled" or signal.get("instrument_type") != "CS":
            raise SafetyError("selected common-share split required")
        if (
            signal.get("currency") != "USD"
            or signal.get("identity_verified") is not True
        ):
            raise SafetyError("verified USD common-share identity required")
        if signal.get("conditions_resolved") is not True:
            raise SafetyError("implementation conditions unresolved")
        integer(signal.get("ordinal_min"), "split ordinal", minimum=2)
        number(signal.get("ratio"), "split ratio", minimum=1.000001)
        score = number(signal.get("score"), "financial score", minimum=0)
        if score > 100:
            raise SafetyError("invalid financial score")
        integer(signal.get("signal_count"), "supported factors", minimum=3)
        period = timestamp(signal["period"] + "T00:00:00Z")
        age = (timestamp(now) - period).total_seconds() / 86400
        if live_pilot and p.split_five:
            age = (timestamp(signal["trading_date"] + "T00:00:00Z") - period).days
        if not 0 <= age <= p.max_financial_age_days:
            raise SafetyError("financial period stale or future")
        if live_pilot:
            require_entry_window(signal, self.calendar, p, now)
        else:
            fresh(signal["published_at"], now, p.entry_window_seconds)
            fresh(signal["first_seen_at"], now, p.entry_window_seconds)
        for field in (
            "identity_known_at",
            "financial_known_at",
            "terms_known_at",
            "history_known_at",
        ):
            if timestamp(signal[field]) > timestamp(now):
                raise SafetyError("future knowledge cannot authorize entry")
        if timestamp(signal["first_seen_at"]) < timestamp(
            signal["published_at"]
        ) - timedelta(seconds=2):
            raise SafetyError("receipt precedes publication")
        effective = signal.get("action_day")
        if live_pilot and p.split_five:
            if not effective or effective > signal["trading_date"] or not signal.get("split_decision"):
                raise SafetyError("post-split proof required")
        elif (
            not effective
            or effective
            <= timestamp(now)
            .astimezone(ZoneInfo("America/New_York"))
            .date()
            .isoformat()
        ):
            raise SafetyError("research must precede split action day")
        for previous in self.journal.rows("signals"):
            if continuing and previous["id"] == signal["id"]:
                continue
            if previous["issuer"] != signal["cik"]:
                continue
            old = json.loads(previous["payload"])
            same_terms = (
                old.get("ratio") == signal["ratio"]
                and old.get("action_day") == effective
            )
            same_day = (
                timestamp(old["first_seen_at"])
                .astimezone(ZoneInfo("America/New_York"))
                .date()
                == timestamp(signal["first_seen_at"])
                .astimezone(ZoneInfo("America/New_York"))
                .date()
            )
            if old.get("action_id") == signal["action_id"] or same_terms or same_day:
                raise SafetyError("issuer/action already attempted")

    def quote(self, q, now, conid):
        if (
            q.get("conid") != conid
            or q.get("market_data_type") != 1
            or q.get("size_units") != "shares"
        ):
            raise SafetyError("live identified share-size quote required")
        for field in ("bid_at", "ask_at", "bid_size_at", "ask_size_at"):
            fresh(q.get(field), now, self.policy.quote_age_seconds)
        bid, ask = (
            number(q.get("bid"), minimum=0.000001),
            number(q.get("ask"), minimum=0.000001),
        )
        if ask < bid:
            raise SafetyError("crossed quote")
        integer(q.get("bid_size"), minimum=1)
        integer(q.get("ask_size"), minimum=1)
        return bid, ask

    def eligibility(self, proof, now, conid, *, require_ssr_clear=True):
        require_eligibility(proof, now, conid, self.policy.evidence_age_seconds, require_ssr_clear=require_ssr_clear)

    @staticmethod
    def _conditional_key(signal):
        return "shadow_conditional:%s:%s" % (
            signal["cik"], signal.get("action_id") or signal["id"])

    def shadow_eligibility(self, proof, now, conid):
        """SHADOW ONLY (owner 2026-11-19, option B). No source available today
        can say "SSR clear" intraday, so every strict eligibility check fails and
        shadow would never reach the later gates. This returns the halt/SSR
        inputs that are unknown, so the later gates can still run and be
        recorded as a conditional would-be entry.

        It never makes an input clear. A known halt or SSR restriction, a stale
        proof (the producers stopped writing) or a contract mismatch still
        refuses. `enter` never submits an order on its result."""
        if proof.get("conid") != conid:
            raise SafetyError("eligibility contract mismatch")
        fresh(proof.get("at"), now, self.policy.evidence_age_seconds)
        for field in ("halted", "ssr"):
            if proof.get(field) not in (None, False):
                raise SafetyError("halt/SSR unknown or restricted")
        unknown = [f for f in ("halted", "ssr") if proof.get(f) is not False]
        if "halted" not in unknown and proof.get("halt_at") is not None:
            # An incomplete row's `at` is the producer's write time, so a
            # cleared halt is labelled by its own clock.
            try:
                fresh(proof["halt_at"], now, self.policy.evidence_age_seconds)
            except SafetyError:
                unknown.insert(0, "halted")
        return unknown or ["source_unverified"]

    async def submit(self, signal, side, shares, price, now, *, decision_quote=None):
        count = sum(
            timestamp(json.loads(o["payload"])["at"])
            .astimezone(ZoneInfo("America/New_York"))
            .date()
            == timestamp(now).astimezone(ZoneInfo("America/New_York")).date()
            for o in self.journal.rows("orders")
        )
        if side == "SELL" and count >= self.policy.max_orders_per_session:
            raise SafetyError("session order budget exhausted")
        if (
            side == "BUY"
            and sum(
                x["side"] == "BUY" and x["signal_id"] == signal["id"]
                for x in self.journal.rows("orders")
            )
            >= self.policy.max_cover_attempts
        ):
            raise SafetyError(
                "bounded cover retries exhausted; operator action required"
            )
        if decision_quote is not None:
            decision_quote["quote_age_seconds"] = self.policy.quote_age_seconds
        # The strategy tick used for order expiry can predate a cover decision.
        # Record the actual intent clock independently without changing that expiry.
        ref = self.journal.intent(signal, side, shares, price, now, decision_quote, self.broker.now())
        pop_quote = getattr(self.broker, "pop_submit_quote", None)
        submit_quote = None
        try:
            ack = await self.broker.submit(
                {
                    "ref": ref,
                    "conid": signal["conid"],
                    "ticker": signal["ticker"],
                    "side": side,
                    "shares": shares,
                    "limit": price,
                    "account": self.endpoint.account,
                }
            )
            submit_quote = pop_quote(ref) if pop_quote else None
            self.journal.acknowledge(
                ref, integer(ack["order_id"], minimum=1), integer(ack.get("perm_id", 0)),
                submit_quote=submit_quote,
            )
        except Exception:
            if submit_quote is None and pop_quote:
                submit_quote = pop_quote(ref)
            self.journal.uncertain(ref, now, submit_quote=submit_quote)
            self.halt(now, "submission_uncertain")
            raise
        self.alert(
            now, "paper_order_submitted", {"ref": ref, "side": side, "shares": shares}
        )
        return ref

    async def cancel_entries(self, now):
        refs = {x["ref"] for x in self.journal.rows("orders")}
        snap = await self.broker.snapshot()
        for row in snap.get("orders", []):
            if (
                row.get("side") == "SELL"
                and row.get("state") == "working"
                and owned_order(row, self.endpoint, refs)
            ):
                await self.request_cancel(row, now)

    async def request_cancel(self, row, now):
        key = "cancel_requested:" + row["ref"]
        previous = self.journal.get(key)
        if previous:
            if (timestamp(now) - timestamp(previous)).total_seconds() > 30:
                self.halt(now, "cancellation_unconfirmed")
            return
        # Persist BEFORE requesting cancellation; repeated ticks cannot storm it.
        self.journal.set(key, now)
        await self.broker.cancel(row)
        self.alert(now, "order_cancel_requested", {"ref": row["ref"]})

    async def expire_orders(self, snap, now):
        refs = {o["ref"]: o for o in self.journal.rows("orders")}
        for row in snap.get("orders", []):
            if row.get("state") != "working" or not owned_order(
                row, self.endpoint, refs
            ):
                continue
            order = refs[row["ref"]]
            intent = json.loads(order["payload"])
            created = timestamp(intent["at"])
            ttl = (
                self.policy.entry_order_ttl_seconds
                if order["side"] == "SELL"
                else self.policy.cover_order_ttl_seconds
            )
            deadline = created + timedelta(seconds=ttl)
            plan = intent["signal"].get("entry_plan") if order["side"] == "SELL" else None
            if plan:
                deadline = min(deadline, timestamp(plan["deadline"]))
            if timestamp(now) >= deadline:
                await self.request_cancel(row, now)

    async def protect(self, snap, now, *, pilot_deadline=None, allow_carry=False):
        positions = [x for x in self.journal.rows("positions") if x["shares"]]
        cash = sum(
            (1 if o["side"] == "SELL" else -1) * f["shares"] * f["price"]
            - f["commission"]
            for f in self.journal.rows("fills")
            for o in self.journal.rows("orders")
            if o["ref"] == f["ref"]
        )
        details, mark_value, marks_complete = [], 0, True
        ladder = ""
        p = self.policy
        if p.cushion_flatten is not None and self.cushion(snap) < p.cushion_flatten:
            # Lowest rung of the account ladder: RS flattens before anything else.
            ladder = "cushion_flatten"
            self.halt(now, "cushion_flatten")
        if self.book is not None and positions and self.book.must_yield(snap, now, self):
            ladder = ladder or "book_margin_yield"
            self.halt(now, "book_margin_yield")
        for pos in positions:
            signal = json.loads(pos["payload"])
            try:
                await self.broker.qualify(signal)
                q = await self.broker.quote(pos["conid"])
                observed_at = self.broker.now() if pilot_deadline is not None else now
                _, ask = self.quote(q, observed_at, pos["conid"])
                get_exit_proof = getattr(
                    self.broker, "exit_eligibility", self.broker.eligibility
                )
                proof = await get_exit_proof(pos["conid"])
                self.eligibility(proof, observed_at, pos["conid"], require_ssr_clear=False)
            except (SafetyError, KeyError) as exc:
                marks_complete = False
                self.halt(now, "position_not_currently_protectable:" + str(exc))
                continue  # a halted name must not prevent other names' exits
            self.journal.execution_mark(pos["signal_id"], ask, q["ask_at"], "live_ask")
            mark_value += pos["shares"] * ask
            key = "borrow_bound:" + signal["id"]
            bound = self.journal.get(
                key, {"price": pos["entry_price"], "apr": signal["entry_borrow_apr"]}
            )
            bound["price"] = max(bound["price"], ask)
            reason = "pilot_cover" if pilot_deadline is not None and not allow_carry else ""
            if timestamp(now) >= timestamp(pos["exit_at"]):
                reason = "time_exit"
            if not p.split_five and ask >= pos["entry_price"] * (1 + self.policy.stop_fraction):
                reason = "stop_trigger"
            if proof.get("recall") is True:
                reason = "borrow_recall"
            try:
                loan = await self.broker.borrow(pos["conid"])
                fresh(loan.get("at"), now, self.policy.borrow_age_seconds)
                current_apr = number(loan.get("apr"), minimum=0)
                bound["apr"] = max(bound["apr"], current_apr)
                if current_apr > self.policy.max_borrow_apr:
                    reason = "borrow_rate_exit"
            except (SafetyError, KeyError, FileNotFoundError, PermissionError):
                bound["apr"] = max(bound["apr"], self.policy.max_borrow_apr)
                self.halt(now, "current_borrow_rate_unknown")
            self.journal.set(key, bound)
            if ladder:
                reason = ladder
            if self.killed():
                reason = "operator_flatten"
            details.append((pos, signal, ask, reason, q))
        # Upper-bound paper cost estimate, retained after a cover. It is not a
        # settled loan ledger, a broker rate guarantee or an actual charged fee.
        borrow_reserve = 0
        orders = {o["ref"]: o for o in self.journal.rows("orders")}
        fills = self.journal.rows("fills")
        for pos in self.journal.rows("positions"):
            signal = json.loads(pos["payload"])
            related = [
                f for f in fills if orders[f["ref"]]["signal_id"] == signal["id"]
            ]
            sold = sum(
                f["shares"] for f in related if orders[f["ref"]]["side"] == "SELL"
            )
            end = now if pos["shares"] else max(f["at"] for f in related)
            days = max(
                1, (timestamp(end).date() - timestamp(pos["entry_at"]).date()).days + 1
            )
            bound = self.journal.get(
                "borrow_bound:" + signal["id"],
                {"price": pos["entry_price"], "apr": signal["entry_borrow_apr"]},
            )
            price = max(bound["price"], *(f["price"] for f in related))
            borrow_reserve += sold * math.ceil(1.02 * price) * bound["apr"] * days / 360
        pnl = cash - mark_value - borrow_reserve
        day = timestamp(now).astimezone(ZoneInfo("America/New_York")).date().isoformat()
        if marks_complete and self.journal.get("risk_day") != day:
            self.journal.set("risk_day", day)
            self.journal.set("day_start_pnl", self.journal.get("last_pnl", 0))
        loss = self.journal.get("day_start_pnl", 0) - pnl
        if marks_complete:
            self.journal.set("last_pnl", pnl)
        if marks_complete and loss >= self.policy.daily_loss_limit:
            self.journal.set("daily_loss_day", day)
            self.halt(now, "daily_loss_limit")
            details = [
                (pos, signal, ask, "daily_loss_limit", q)
                for pos, signal, ask, _, q in details
            ]
        for pos, signal, ask, reason, decision_book in details:
            if not reason:
                continue
            decision = quote_observation(decision_book, self.broker.now(), "cover_decision")
            decision["reason"] = reason
            if signal.get("entry_plan") and not self.journal.get("clip_stop:" + signal["id"]):
                self.journal.set("clip_stop:" + signal["id"], reason)
            # An entry cancellation is not a cancellation confirmation.
            if any(
                x["conid"] == pos["conid"] and x["state"] not in TERMINAL
                for x in self.journal.rows("orders")
            ):
                await self.cancel_entries(now)
                continue
            if pilot_deadline is not None:
                now = self.broker.now()
                if timestamp(now) >= pilot_deadline:
                    raise SafetyError("ticket cover deadline reached")
                if (timestamp(now) - timestamp(snap["at"])).total_seconds() >= p.evidence_age_seconds:
                    # Refresh account position proof only for an actionable
                    # cover. Quote changes alone do not request a snapshot.
                    snap = await self.reconcile(now)
                    q = await self.broker.quote(pos["conid"])
                    now = self.broker.now()
                    try:
                        _, ask = self.quote(q, now, pos["conid"])
                        proof = await get_exit_proof(pos["conid"])
                        self.eligibility(proof, now, pos["conid"], require_ssr_clear=False)
                    except (SafetyError, KeyError) as exc:
                        self.halt(now, "position_not_currently_protectable:" + str(exc))
                        continue
                    if timestamp(now) >= pilot_deadline:
                        raise SafetyError("ticket cover deadline reached")
            if p.split_five and (snap.get("foreign_open_conids") is None
                                 or pos["conid"] in snap["foreign_open_conids"]):
                raise SafetyError("cover ownership uncertain")
            if snap.get("positions", {}).get(pos["conid"], 0) != -pos["shares"]:
                raise SafetyError("cover position proof failed")
            self.alert(
                now, "cover_trigger", {"signal_id": signal["id"], "reason": reason}
            )
            # A marketable LIMIT protects against an unbounded market submission.
            await self.submit(signal, "BUY", pos["shares"], ask, now, decision_quote=decision)

    def validate_local_entry(self, proposal, evidence, now, *, live_pilot=False):
        if proposal.get("synthetic_control") or str(proposal.get("id")).startswith("synthetic-control:"):
            raise SafetyError("synthetic control cannot open a broker check")
        self.validate_signal(proposal, now, live_pilot=live_pilot)
        return require_local_market_evidence(proposal, evidence, now, self.policy)

    async def enter(self, proposal, snap, now, *, allow_conditional_shadow=True, pilot_guard=None):
        if (
            snap.get("account") != self.endpoint.account
            or snap.get("complete") is not True
        ):
            raise SafetyError("fresh pinned account proof required")
        fresh(snap.get("at"), now, self.policy.evidence_age_seconds)
        if self.journal.get("entry_halt") or self.killed():
            raise SafetyError("entries halted")
        if any(
            o["state"] in ("submitting", "uncertain")
            for o in self.journal.rows("orders")
        ):
            raise SafetyError("unresolved submission blocks entries")
        signal = dict(proposal)
        signal.pop("entry_plan", None)
        p = self.policy
        active = [pos for pos in self.journal.rows("positions") if pos["shares"]]
        orders = self.journal.rows("orders")
        pending = [
            order for order in orders
            if order["side"] == "SELL" and order["state"] not in TERMINAL
        ]
        plans = open_entry_plans(self.journal, orders, now) if p.entry_clip_notional is not None else {}
        continuation = plans.get(signal.get("id"))
        self.validate_signal(signal, now, live_pilot=pilot_guard is not None, continuing=continuation is not None)
        names = {entry["issuer"] for entry in active + pending}
        names.update(plan.original["cik"] for plan in plans.values())
        if continuation:
            continuation.check_next(signal, now, p.entry_clip_wait_seconds)
        elif signal["cik"] in names:
            raise SafetyError("issuer already open or reserved")
        elif len(names) >= p.max_names:
            raise SafetyError("name count limit")
        contract = await self.broker.qualify(signal)
        if (
            contract.get("ticker"),
            contract.get("sec_type"),
            contract.get("currency"),
        ) != (signal["ticker"], "STK", "USD"):
            raise SafetyError("qualified instrument mismatch")
        signal["conid"] = integer(contract.get("conid"), minimum=1)
        if signal["conid"] != integer(signal.get("expected_conid"), minimum=1):
            raise SafetyError("proposal/IB contract identity mismatch")
        own = None
        if continuation:
            own = next((pos for pos in active if pos["signal_id"] == signal["id"]), None)
        if snap.get("positions", {}).get(signal["conid"], 0) != (-own["shares"] if own else 0):
            raise SafetyError("existing broker stock position is not owned by this entry")
        foreign_orders = snap.get("foreign_open_conids")
        if foreign_orders is None and self.endpoint.live:
            raise SafetyError("account-wide open-order proof missing")
        if signal["conid"] in (foreign_orders or ()):
            raise SafetyError("another system has a working order in this contract")
        if self.claims is not None:
            held = self.claims.foreign(now)
            if signal["ticker"] in held:
                raise SafetyError("symbol claimed by " + held[signal["ticker"]])
        floor = self.policy.cushion_halt
        if floor is not None and self.cushion(snap) < floor:
            raise SafetyError("account cushion below the RS entry floor")
        proof = await self.broker.eligibility(signal["conid"])
        eligibility_checked_at = self.broker.now()
        unknown = []
        route = None
        try:
            route = require_entry_eligibility(proof, eligibility_checked_at, signal["conid"], signal["ticker"], p)
        except SafetyError:
            # Shadow only: an armed executor refuses exactly as before.
            if not allow_conditional_shadow or self.transmit()[0]:
                raise
            unknown = self.shadow_eligibility(proof, eligibility_checked_at, signal["conid"])
            if self.journal.get(self._conditional_key(signal)):
                # Recorded once per issuer/action, whichever publisher record
                # carries it. Re-running would repeat quote, borrow and WhatIf
                # requests on the shared Gateway every cycle.
                return None
        smart_rule = None
        if p.tick_pricing:
            smart_rule = await self.broker.smart_price_rule(signal["conid"])
            if not smart_rule:
                raise SafetyError("SMART order price rule missing")
        borrow = await self.broker.borrow(signal["conid"])
        if borrow.get("conid") != signal["conid"]:
            raise SafetyError("borrow contract mismatch")
        fresh(borrow.get("at"), self.broker.now(), p.borrow_age_seconds)
        apr = number(borrow.get("apr"), "borrow APR", minimum=0)
        if apr > self.policy.max_borrow_apr:
            raise SafetyError("borrow APR exceeds policy")
        quote = await self.broker.quote(signal["conid"])
        quoted_at = self.broker.now()
        try:
            bid, ask = self.quote(quote, quoted_at, signal["conid"])
        except SafetyError as exc:
            self.quote_observed(quoted_at, signal, False, str(exc))
            raise
        self.quote_observed(quoted_at, signal, True, None)
        pricing = (entry_pricing(route, quote, proof.get("rule201_reference"), smart_rule=smart_rule)
                   if p.price_unknown_ssr else None)
        entry_limit = pricing["limit"] if pricing else bid
        if 10000 * (ask - bid) / ((ask + bid) / 2) > self.policy.max_spread_bps:
            raise SafetyError("spread exceeds policy")
        nav = number(snap.get("nav"), "NAV", minimum=1)
        marks = defaultdict(float)
        working = defaultdict(float)
        for position in active:
            book = await self.broker.quote(position["conid"])
            _, marked_ask = self.quote(book, self.broker.now(), position["conid"])
            marks[position["signal_id"]] += position["shares"] * max(position["entry_price"], marked_ask)
        for order in pending:
            reserve_price = order["limit_price"]
            if p.entry_clip_notional is not None:
                intent = json.loads(order["payload"])["signal"]
                reserve_price = max(reserve_price, intent["entry_evidence"]["quote"]["ask"])
            working[order["signal_id"]] += (order["shares"] - order["filled"]) * reserve_price
        gross, reserved = sum(marks.values()), sum(working.values())
        unused_reservations = sum(
            max(0, plan.terms["notional"] - marks[signal_id] - working[signal_id])
            for signal_id, plan in plans.items()
            if signal_id != signal["id"]
        )
        remaining = (
            min(p.max_gross_notional, nav * p.nav_gross_fraction)
            - gross - reserved - unused_reservations
        )
        limits = p.entry_limits(signal["score"])
        name_cap = min(limits["target"], nav * limits["nav_fraction"])
        if p.score_sizing:
            signal["score_sizing"] = {**limits, "name_cap": name_cap}
        notional = min(name_cap - marks[signal["id"]], remaining)
        parent_share_room = p.max_shares_per_order
        size_price = ask if pilot_guard is not None else bid
        if p.entry_clip_notional is not None:
            # Charge the displayed cover price against the dollar caps even
            # though the SELL limit stays at the bid.
            size_price = ask
            if continuation:
                continuation.check_bid(quote)
                signal["entry_plan"] = continuation.terms
                parent_share_room = continuation.terms["max_shares"] - sum(x["filled"] for x in continuation.children)
                notional = min(notional, continuation.terms["notional"] - marks[signal["id"]])
            else:
                deadline = min(
                    timestamp(signal[key]) + timedelta(seconds=p.entry_window_seconds)
                    for key in ("published_at", "first_seen_at")
                )
                deadline = min(deadline, timestamp(self.calendar.session(now)["close"]))
                parent_share_room = math.floor(notional / size_price)
                signal["entry_plan"] = {
                    "notional": notional, "max_shares": parent_share_room, "minimum_bid": bid,
                    "max_clips": p.entry_max_clips, "deadline": deadline.isoformat(),
                }
            notional = min(notional, p.entry_clip_notional)
        shares = min(
            math.floor(notional / size_price),
            math.floor(quote["bid_size"] * limits["depth_fraction"]),
            integer(borrow.get("available_shares"), minimum=0),
            p.max_shares_per_order,
            parent_share_room,
        )
        if shares < 1:
            raise SafetyError("no supported capacity")
        # This is a broker preview for the exact proposed stock short, not an
        # options multiplier or a guessed percentage of stock notional.
        margin = await self.broker.margin(signal["conid"], shares, entry_limit)
        fresh(margin.get("at"), self.broker.now(), p.evidence_age_seconds)
        if (
            margin.get("account") != self.endpoint.account
            or margin.get("what_if") is not True
            or margin.get("warning")
        ):
            raise SafetyError("margin preview not verified")
        initial = max(0, number(margin.get("initial_change"), "initial margin"))
        maintenance = max(
            0, number(margin.get("maintenance_change"), "maintenance margin")
        )
        number(margin.get("initial_after"), "post-trade initial margin", minimum=0)
        number(
            margin.get("maintenance_after"), "post-trade maintenance margin", minimum=0
        )
        # Pending orders reserve the full notional plus the larger preview margin.
        # Conservative stock squeeze loss is separate from broker margin.
        pending_margin = sum(
            number(json.loads(x["payload"])["signal"].get("margin_reserve"), minimum=0)
            for x in pending
        )
        protected = p.spx_reserve + p.cash_buffer
        after_initial = (
            number(snap.get("available_funds"), minimum=0) - initial - pending_margin
        )
        stressed = (
            number(snap.get("excess_liquidity"), minimum=0)
            - p.margin_stress_multiple * maintenance
            - pending_margin
            - (p.margin_stress_multiple - 1)
            * sum(
                number(
                    json.loads(x["payload"]).get("entry_maintenance_margin"), minimum=0
                )
                for x in active
            )
            - p.squeeze_loss_multiple * (gross + reserved + shares * ask)
        )
        if min(after_initial, stressed) < protected:
            raise SafetyError("SPX reserve/stressed margin headroom insufficient")
        if p.cushion_halt is not None and stressed / nav < p.cushion_halt:
            raise SafetyError("entry would leave the account cushion below the RS floor")
        if self.book is not None:
            self.book.require_fit(
                snap, now, self, p.squeeze_loss_multiple * shares * ask + maintenance
            )
        signal["margin_reserve"] = max(initial, maintenance) + shares * ask
        signal["entry_maintenance_margin"] = maintenance
        signal["entry_evidence"] = {
            "quote": quote,
            "borrow": borrow,
            "eligibility": proof,
            "margin": margin,
            "account": {
                k: snap[k]
                for k in ("account", "at", "nav", "available_funds", "excess_liquidity")
            },
        }
        signal["entry_borrow_apr"] = apr
        if p.split_five and pilot_guard is None:
            raise SafetyError("split-open policy requires the bounded pilot")
        sessions = 1 if pilot_guard is not None and not p.split_five else p.hold_sessions
        signal["planned_exit_at"] = self.calendar.exit_at(now, sessions)
        if p.pre_action_exit:
            signal["planned_exit_at"] = min(
                signal["planned_exit_at"],
                self.calendar.before_action(signal["action_day"]),
            )
        if continuation:
            signal["planned_exit_at"] = continuation.original["planned_exit_at"]
        if signal.get("entry_plan"):
            deadline = min(timestamp(signal["entry_plan"]["deadline"]), timestamp(signal["planned_exit_at"]))
            signal["entry_plan"] = {**signal["entry_plan"], "deadline": deadline.isoformat()}
        if timestamp(signal["planned_exit_at"]) <= timestamp(now):
            raise SafetyError("pre-action exit already due")
        # A margin preview may outlast the first quote. Read the existing book again.
        final_quote = quote
        if pilot_guard is not None:
            final_quote = await self.broker.quote(signal["conid"])
            proof = await self.broker.eligibility(signal["conid"])
            signal["entry_evidence"]["eligibility"] = proof
        # Expiry is rechecked after all asynchronous data/margin work.
        current = self.broker.now()
        if pilot_guard is not None:
            local_route = pilot_guard(current)
            current = self.broker.now()
            if p.price_unknown_ssr and local_route != route:
                raise SafetyError("local SSR pricing decision changed during preview")
            require_entry_window(signal, self.calendar, p, current)
        else:
            fresh(signal["published_at"], current, p.entry_window_seconds)
        if signal.get("entry_plan") and timestamp(current) >= timestamp(signal["entry_plan"]["deadline"]):
            raise SafetyError("entry clip plan expired")
        fresh(margin["at"], current, p.evidence_age_seconds)
        fresh(snap["at"], current, p.evidence_age_seconds)
        fresh(borrow["at"], current, p.borrow_age_seconds)
        if unknown:
            self.shadow_eligibility(proof, current, signal["conid"])
        elif require_entry_eligibility(proof, current, signal["conid"], signal["ticker"], p) != route:
            raise SafetyError("SSR pricing decision changed during preview")
        final_bid, final_ask = self.quote(final_quote, current, signal["conid"])
        if pricing:
            confirmed = entry_pricing(route, final_quote, proof.get("rule201_reference"), smart_rule=smart_rule)
            if (confirmed["limit"] != entry_limit or confirmed["pricing"] != pricing["pricing"]
                    or confirmed["bid"] != pricing["bid"] or confirmed.get("order_tick") != pricing.get("order_tick")
                    or final_quote.get("min_tick") != quote.get("min_tick")):
                raise SafetyError("Rule 201 limit changed during margin preview")
            signal["entry_evidence"]["rule201"] = {"preview": pricing, "confirmed": confirmed}
        if pilot_guard is not None:
            if (final_bid < bid or final_ask > ask
                    or final_quote["bid_size"] * limits["depth_fraction"] < shares):
                raise SafetyError("refreshed quote no longer supports the planned entry")
            signal["entry_evidence"]["confirming_quote"] = final_quote
        if self.killed() or self.journal.get("entry_halt"):
            raise SafetyError("entry stopped during pretrade checks")
        armed, why = self.transmit()
        if unknown:
            if armed:  # an arm file appeared mid-evaluation
                raise SafetyError("halt/SSR unknown; an armed executor never enters on it")
            self.journal.set(self._conditional_key(signal), current)
            self.alert(current, "shadow_entry_conditional", {
                "id": signal["id"], "ticker": signal["ticker"], "shares": shares,
                "limit": bid, "reason": why,
                "initial_margin": initial, "maintenance_margin": maintenance,
                "fully_gated": False,
                "eligibility_unknown": unknown,
                "eligibility_missing": proof.get("missing"),
                # The same deduplication keys as shadow_entry (issuer/action).
                "cik": signal["cik"], "action_id": signal.get("action_id"),
                "conid": signal["conid"], "action_day": signal.get("action_day"),
                "source_sha256": signal.get("source_sha256"),
                "published_at": signal["published_at"],
                "first_seen_at": signal["first_seen_at"],
                "synthetic_control": bool(
                    signal.get("synthetic_control")
                    or str(signal.get("id", "")).startswith("synthetic-control:")),
                # A public indication capped by the live shortable tick. Not
                # an allocation, and the WhatIf above does not prove a borrow.
                "borrow_indication": {
                    "apr": apr, "available_shares": borrow.get("available_shares"),
                    "at": borrow.get("at"),
                    "locate_approved": borrow.get("locate_approved") is True,
                },
            })
            return None
        if not armed:
            key = "shadow:" + signal["id"]
            if not self.journal.get(key):
                self.journal.set(key, current)
                self.alert(current, "shadow_entry", {
                    "id": signal["id"], "ticker": signal["ticker"], "shares": shares,
                    "limit": entry_limit, "reason": why,
                    "initial_margin": initial, "maintenance_margin": maintenance,
                    # Deduplication keys for shadow acceptance (issuer/action).
                    "cik": signal.get("cik"), "action_id": signal.get("action_id"),
                    "conid": signal["conid"], "published_at": signal.get("published_at"),
                    "action_day": signal.get("action_day"), "source_sha256": signal.get("source_sha256"),
                    "first_seen_at": signal.get("first_seen_at"),
                    "synthetic_control": bool(
                        signal.get("synthetic_control")
                        or str(signal.get("id", "")).startswith("synthetic-control:")),
                })
            return None
        if self.claims is not None:
            # Durable claim BEFORE the first order in the name.
            self.claims.claim(signal["ticker"], signal["conid"], current)
        if not self.endpoint.live and p.entry_clip_notional is None:
            signal["borrow_budget_shadow"] = project_borrow_budget(
                self.calendar, current, signal["planned_exit_at"], shares, bid, apr, borrow["at"]
            )
        return await self.submit(signal, "SELL", shares, entry_limit, current,
                                 decision_quote=quote_observation(final_quote, current, "entry_decision"))

    async def tick(self, proposals, now):
        try:
            snap = await self.reconcile(now)
            await self.expire_orders(snap, now)
            await self.protect(snap, now)
        except Exception as exc:
            self.halt(now, type(exc).__name__ + ":" + str(exc))
            return
        try:
            # Published every cycle, halted or not: other systems read it.
            self.release_flat_claims(now)
            if self.book is not None:
                self.book.publish(self, snap, now)
        except Exception as exc:
            self.halt(now, "account_guard_publish:" + type(exc).__name__)
        if self.killed() or self.journal.get("entry_halt"):
            await self.cancel_entries(now)
            return
        for proposal in proposals:
            try:
                # Re-read broker state after each submitted proposal; pending
                # journal reservations protect against delayed acknowledgements.
                await self.enter(
                    proposal, await self.reconcile(self.broker.now()), self.broker.now()
                )
            except (SafetyError, KeyError, TypeError) as exc:
                self.note_blocked(now, proposal, exc)
        if self.book is not None and proposals:
            try:
                self.book.publish(self, snap, self.broker.now())  # new reservations
            except Exception as exc:  # never let a file error end position protection
                self.halt(now, "account_guard_publish:" + type(exc).__name__)
        self.journal.event(
            now,
            "heartbeat",
            {"paper_only": not self.endpoint.live,
             "live_orders_allowed": self.endpoint.live and self.transmit()[0],
             **self.source_status},
        )

    def note_blocked(self, now, proposal, error):
        key = "blocked:" + str(proposal.get("id"))
        # Persist a revised source even if its refusal reason stayed the same.
        # A pre-upgrade journal stored only the reason and is enriched once.
        detail = {name: proposal[name] for name in (
            "id", "cik", "ticker", "action_id", "action_day", "expected_conid",
            "published_at", "first_seen_at", "source_sha256", "synthetic_control",
        ) if name in proposal}
        detail["reason"] = str(error)
        if self.journal.get(key) != detail:
            self.alert(now, "proposal_blocked", detail)
            self.journal.set(key, detail)

    def quote_observed(self, now, signal, ok, reason):
        """Security-level quote availability, journalled only when it changes
        per name and ET day (an evaluation every cycle would flood the journal)."""
        day = timestamp(now).astimezone(ZoneInfo("America/New_York")).date().isoformat()
        key = "quote_seen:" + day + ":" + str(signal["conid"])
        state = [bool(ok), reason]
        if self.journal.get(key) == state:
            return
        self.journal.set(key, state)
        self.journal.event(now, "quote_check", {
            "conid": signal["conid"], "ticker": signal.get("ticker"),
            "cik": signal.get("cik"), "available": bool(ok), "reason": reason})
