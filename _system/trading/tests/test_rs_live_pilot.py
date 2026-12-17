"""Exercise the actual live CLI with a simulated broker and local files."""

from datetime import timedelta
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from _system.trading.rs_paper_executor import __main__ as cli, pilot, protected_state, safety
from _system.trading.rs_paper_executor.arm import AUTOMATIC_SCHEMA, AUTOMATIC_GATEWAY_RULES
from _system.trading.rs_paper_executor.book import BookMargin
from _system.trading.rs_paper_executor.ibkr import LiveIBKR
from _system.trading.rs_paper_executor.pilot_status import candidate_status, read_ticket
from _system.trading.rs_paper_executor.pilot_timing import entry_window
from _system.trading.rs_paper_executor.policy import Calendar, Policy, SCORED_REPEATS, SCREEN_VERSION, score_multiplier
from _system.trading.rs_paper_executor import watchdog
from _system.trading.rs_paper_executor.journal import Journal, acquire_file_lock
from _system.trading.rs_paper_executor.pilot_telemetry import alert_state
from _system.trading.tests.test_rs_live_guards import (
    LIVE, NOW, LiveBroker, live_config, no_network, run, signal, spx_file, write_arm,
)


class TicketBroker(LiveBroker):
    connected = False
    partial = False
    confirm_cancel = True

    def __init__(self):
        super().__init__()
        self.calls = []

    async def connect(self):
        self.calls.append("connect")
        self.connected = True

    def prove(self):
        assert self.connected

    def watch_orders(self, orders, quotes):
        self.updates = orders

    async def snapshot(self):
        self.prove()
        self.calls.append("snapshot")
        self.snap["at"] = self.now()
        return await super().snapshot()

    async def quote(self, conid):
        self.book.update({key: self.now() for key in self.book if key.endswith("_at")})
        return await super().quote(conid)

    async def exit_eligibility(self, conid):
        return {**self.proof, "at": self.now()}

    async def submit(self, intent):
        ack = await super().submit(intent)
        if self.partial and intent["side"] == "SELL":
            self.execute(shares=17)
            self.clock = (safety.timestamp(NOW) + timedelta(seconds=31)).isoformat()
        else:
            self.execute(len(self.sent) - 1, exec_id=f"fill-{len(self.sent)}")
            self.updates.set()
        return ack

    async def cancel(self, row):
        await super().cancel(row)
        if self.confirm_cancel:
            next(order for order in self.snap["orders"] if order["ref"] == row["ref"])["state"] = "cancelled"
            self.updates.set()
        else:
            self.clock = (safety.timestamp(self.clock) + timedelta(seconds=31)).isoformat()

    def close(self):
        if self.connected:
            self.calls.append("disconnect")
            self.connected = False


def test_protected_account_mirror_supplies_current_health_and_book_claims(tmp_path):
    day = "2026-12-10"
    now = "2026-12-10T15:00:00-05:00"
    heartbeat = {
        "ts": now, "state": "trading", "fill_state": "verified",
        "connection_health": {
            "upstream_down": False, "resubscribe_required": False, "farm_degraded": False,
        },
    }
    products = ("spx", "spy", "qqq")
    snapshot = {
        "schema": "rs_protected_account.v1", "day": day, "captured_at": now,
        "heartbeats": {product: heartbeat for product in products},
        "claims": {
            product: {"schema": 1, "today": day, "product": product, "ts": now,
                      "claim": claim, "account_nav": 1_000_000}
            for product, claim in zip(products, (50_000, 20_000, 10_000))
        },
        "tsla_off_session": {"reason": "no_expiry", "previous_session": "2026-12-09"},
    }
    mirror = tmp_path / "protected_account.json"
    mirror.write_text(json.dumps(snapshot))

    pilot.require_protected_health(tmp_path, now)
    book = BookMargin(tmp_path, tmp_path / "owned", Policy(), 0.5)
    assert book.others(now, for_entry=True) == ({"spx": 50_000, "spy": 20_000, "qqq": 10_000}, 1_000_000)

    snapshot["claims"]["spx"]["entry_reservation"] = True
    mirror.write_text(json.dumps(snapshot))
    with pytest.raises(safety.SafetyError, match="outstanding entry reservation"):
        pilot.require_protected_health(tmp_path, now)
    del snapshot["claims"]["spx"]["entry_reservation"]

    snapshot["heartbeats"]["tsla"] = heartbeat
    mirror.write_text(json.dumps(snapshot))
    with pytest.raises(safety.SafetyError, match="TSLA.*margin"):
        pilot.require_protected_health(tmp_path, now)
    del snapshot["heartbeats"]["tsla"]

    del snapshot["claims"]["qqq"]
    mirror.write_text(json.dumps(snapshot))
    with pytest.raises(safety.SafetyError, match="QQQ.*margin"):
        pilot.require_protected_health(tmp_path, now)
    with pytest.raises(safety.SafetyError, match="QQQ.*margin"):
        book.others(now, for_entry=True)

    snapshot["tsla_off_session"] = None
    mirror.write_text(json.dumps(snapshot))
    with pytest.raises(safety.SafetyError, match="TSLA"):
        pilot.require_protected_health(tmp_path, now)
    with pytest.raises(safety.SafetyError, match="stale"):
        pilot.require_protected_health(tmp_path, "2026-12-10T15:01:00-05:00")


def test_mirror_requires_a_scheduled_tsla_skip_and_verified_zero_delivery(tmp_path):
    calendar = Calendar()
    day = "2026-12-10"
    prior = tmp_path / "tsla" / "2026-12-09"
    prior.mkdir(parents=True)
    (prior / "heartbeat.json").write_text(json.dumps({
        "state": "session_end", "fill_state": "verified", "open_count": 0,
        "ts": "2026-12-09T16:00:45",
    }))
    receipt = prior / "expected_delivery_fixture.json"
    delivery = {"written_at": "2026-12-09T16:00:43", "shares": {"TSLA": 0}, "possible": {"TSLA": [0, 0]}}
    receipt.write_text(json.dumps(delivery))

    def verdict(date):
        return (False, "no_expiry") if date == day else (True, "open")

    now = "2026-12-10T15:00:00-05:00"
    snapshot = protected_state.capture(tmp_path, now, calendar, verdict)
    assert snapshot["tsla_off_session"] == {"reason": "no_expiry", "previous_session": "2026-12-09"}
    assert "tsla" not in snapshot["heartbeats"]
    assert protected_state.capture(tmp_path, now, calendar, lambda _: (True, "open"))["tsla_off_session"] is None
    assert protected_state.capture(tmp_path, now, calendar, lambda _: (False, "review_lapsed"))["tsla_off_session"] is None

    delivery["possible"]["TSLA"][0] = 100
    receipt.write_text(json.dumps(delivery))
    assert protected_state.capture(tmp_path, now, calendar, verdict)["tsla_off_session"] is None


@pytest.fixture
def ticket(tmp_path, monkeypatch, request):
    session_day = getattr(request, "param", NOW[:10])
    config = live_config(
        tmp_path, target_notional=2500, max_name_notional=2500,
        max_gross_notional=2500, max_names=1,
    )
    (tmp_path / "config.json").write_text(json.dumps(config))
    write_arm(tmp_path / "arm_file", cli.Policy(**config["policy"]))
    approval = tmp_path / "rs-live-approved"
    approval.touch()
    monkeypatch.setattr(safety, "LIVE_APPROVAL", approval)
    lock = tmp_path / "client-60.lock"
    monkeypatch.setattr(cli, "LIVE_GATEWAY_LOCK", lock)
    broker = TicketBroker()
    monkeypatch.setattr(cli, "LiveIBKR", lambda *args, **kwargs: broker)
    monkeypatch.setattr(pilot, "require_local_ib_listener", lambda port: broker.calls.append("listener"))
    monkeypatch.setattr(pilot, "require_protected_gateway_listener", lambda *args: None)

    root = tmp_path / "book_margin_root"
    spx_file(root, 1_000_000, today=session_day)
    hb = {
        "ts": f"{session_day}T10:00:00", "state": "trading", "fill_state": "verified",
        "connection_health": {
            "upstream_down": False, "resubscribe_required": False, "farm_degraded": False,
        },
    }
    for path in [root, *(root / product for product in ("spy", "qqq", "tsla"))]:
        day = path / session_day
        day.mkdir(parents=True, exist_ok=True)
        (day / "heartbeat.json").write_text(json.dumps(hb))

    name = signal()
    operations = {
        "generated_at": NOW, "state_at": NOW,
        "candidates": [{
            **name, "analyzed_at": name["history_known_at"],
            "checks": {"announcement": {"state": "pass"}, "repeat": {"state": "pass"}},
            "source_urls": [{"sha256": name["source_sha256"]}],
            "financials": {key: name[key] for key in ("score", "signal_count", "period")},
        }],
    }
    evidence = {
        "identities": {"TEST": {
            "cik": name["cik"], "source_url": "https://example.com", "source_sha256": "b" * 64,
            "action_source_sha256": name["source_sha256"], "at": name["identity_known_at"],
            "valid_until": (safety.timestamp(f"{session_day}T00:00:00Z") + timedelta(days=1)).isoformat(),
            "conid": 1001, "type": "CS",
            "verified": True, "conditions_resolved": True, "currency": "USD",
            "ratio": name["ratio"], "action_day": name["action_day"], "action_id": name["action_id"],
        }},
        "eligibility": {"1001": broker.proof}, "borrow": {"1001": broker.loan},
    }
    state = tmp_path / "pilot.sqlite"
    meta = tmp_path / "operations.meta.json"
    meta.write_text(json.dumps({"publish_receipt": {"publication_id": "test"}}))
    operations_file = tmp_path / "operations.json"
    monkeypatch.setattr(cli, "NY4_AUTOMATIC_PATHS", {
        "config": tmp_path / "config.json", "arm_file": tmp_path / "arm_file",
        "state": state, "operations_file": operations_file, "evidence": tmp_path / "evidence.json",
        "kill_file": tmp_path / "kill",
    })

    def publish_generation():
        body = json.dumps(operations).encode()
        digest = hashlib.sha256(body).hexdigest()
        location = f"versions/{digest}.json"
        (tmp_path / "versions").mkdir(exist_ok=True)
        (tmp_path / location).write_bytes(body)
        meta.write_text(json.dumps({"generation_file": location, "sha256": digest,
                                    "publish_receipt": {"publication_id": "test", "report_sha256": digest}}))

    def launch(*, recover_only=False, ticket_id=name['id'], automatic=False):
        (tmp_path / "evidence.json").write_text(json.dumps(evidence))
        args = ["run", "--once", "--connect-live", "--config", str(tmp_path / "config.json"),
                "--state", str(state), "--evidence", str(tmp_path / "evidence.json"),
                "--kill-file", str(tmp_path / "kill")]
        if recover_only:
            args.append("--recover-only")
        else:
            operations_file.write_text(json.dumps(operations))
            args.extend(("--operations-file", str(operations_file)))
            if automatic:
                args.append("--automatic-ticket")
            elif ticket_id is not None:
                args.extend(("--live-ticket", ticket_id))
        return cli.main(args)

    return SimpleNamespace(launch=launch, broker=broker, state=state, meta=meta,
                           evidence=evidence, operations=operations, root=root,
                           publish_generation=publish_generation, gateway_lock=lock)


@pytest.mark.parametrize("blocked_by", ["no-name", "ssr", "freshness", "receipt", "spx", "tsla", "reservation"])
def test_armed_pilot_does_not_even_probe_the_listener_without_local_qualification(ticket, blocked_by):
    if blocked_by == "no-name":
        ticket.operations["candidates"].clear()
    elif blocked_by == "ssr":
        ticket.evidence["eligibility"]["1001"] = {**ticket.broker.proof, "ssr": None}
    elif blocked_by == "freshness":
        ticket.operations["state_at"] = (safety.timestamp(NOW) - timedelta(seconds=241)).isoformat()
    elif blocked_by == "receipt":
        ticket.meta.unlink()
    elif blocked_by == "reservation":
        file = ticket.root / "2026-11-18" / "book_margin_spx.json"
        file.write_text(json.dumps({**json.loads(file.read_text()), "entry_reservation": {"client": 17}}))
    else:
        root = ticket.root / "tsla" if blocked_by == "tsla" else ticket.root
        (root / "2026-11-18" / "heartbeat.json").unlink()
    assert ticket.launch() == 0
    assert ticket.broker.calls == []
    assert ticket.broker.sent == []


@pytest.mark.parametrize("partial", [False, True])
def test_first_live_ticket_uses_one_connection_and_covers_only_confirmed_shares(ticket, partial):
    broker = ticket.broker
    broker.partial = partial
    assert ticket.launch() == 0
    sell, cover = broker.sent
    assert sell["side"] == "SELL" and cover["side"] == "BUY"
    assert sell["shares"] * broker.book["ask"] <= 2500
    assert cover["shares"] == (17 if partial else sell["shares"])
    assert broker.snap["positions"][1001] == 0
    assert len(broker.cancelled) == int(partial)
    assert broker.calls == [
        "listener", "connect", *["snapshot"] * (4 if partial else 3), "disconnect",
    ]
    with sqlite3.connect(ticket.state) as db:
        assert db.execute("SELECT shares FROM positions").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM events WHERE kind='live_ticket_flat'").fetchone() == (1,)
    assert ticket.launch() == 2
    assert broker.calls.count("connect") == 1


@pytest.mark.parametrize(("ceiling", "exit_code"), [(10_000, 0), (10_001, 2)])
def test_live_ten_thousand_limit_is_checked_before_the_broker(ticket, ceiling, exit_code):
    config_path = ticket.root.parent / "config.json"
    config = json.loads(config_path.read_text())
    for key in ("target_notional", "max_name_notional", "max_gross_notional"):
        config["policy"][key] = ceiling
    config_path.write_text(json.dumps(config))
    write_arm(ticket.root.parent / "arm_file", Policy(**config["policy"]))

    assert ticket.launch() == exit_code
    if exit_code:
        assert ticket.broker.calls == []
        assert ticket.broker.sent == []
    else:
        sell, cover = ticket.broker.sent
        ask = ticket.broker.book["ask"]
        assert sell["shares"] * ask <= 10_000 < (sell["shares"] + 1) * ask
        assert cover["shares"] == sell["shares"]
        assert ticket.broker.calls.count("connect") == 1


@pytest.mark.parametrize(("ticket_id", "exit_code"), [(None, 2), ("unapproved:other", 0)])
def test_pilot_requires_the_selected_ticket_even_if_another_is_ready(ticket, ticket_id, exit_code):
    assert ticket.launch(ticket_id=ticket_id) == exit_code
    assert ticket.broker.calls == []
    assert ticket.broker.sent == []


def arm_automatic(ticket, ceiling=10_000, **changes):
    base = ticket.root.parent
    config_path = base / "config.json"
    config = json.loads(config_path.read_text())
    names = ("target_notional", "max_name_notional", "max_gross_notional")
    config["policy"].update(dict.fromkeys(names, ceiling))
    config_path.write_text(json.dumps(config))
    authorization = {"schema": AUTOMATIC_SCHEMA, "launch_mode": "automatic",
                     "gateway_rules": AUTOMATIC_GATEWAY_RULES, "max_names": 1,
                     **dict.fromkeys(names, ceiling), **changes}
    write_arm(base / "arm_file", Policy(**config["policy"]), **authorization)
    row = ticket.operations["candidates"][0]
    row["result"] = "passes_screen"
    row["checks"]["fundamentals"] = {"state": "pass"}
    row["financials"]["score"] = 65
    ticket.publish_generation()


def scored_ticket(ticket, score, weight):
    config_path = ticket.root.parent / "config.json"
    config = json.loads(config_path.read_text())
    config["policy"]["version"] = SCORED_REPEATS
    config_path.write_text(json.dumps(config))
    arm_automatic(ticket)
    row = ticket.operations["candidates"][0]
    row["financials"].update(score=score, status="scored")
    row["checks"].update(timing={"state": "pass"}, fundamentals={
        "state": "pass", "policy": SCREEN_VERSION, "score": score, "multiplier": weight,
    })
    ticket.publish_generation()
    return row


@pytest.mark.parametrize(("score", "weight"), [
    (0, 1), (49.9, 1), (50, 1.25), (59.9, 1.25), (60, 1.5), (69.9, 1.5), (70, 2), (100, 2),
])
def test_scored_repeat_sizes_both_limits_before_preview(ticket, score, weight):
    row = scored_ticket(ticket, score, weight)
    policy = Policy(**json.loads((ticket.root.parent / "config.json").read_text())["policy"])
    status = candidate_status(row, ticket.operations, ticket.evidence, policy, Calendar(), NOW)
    assert status["target_ceiling"] == weight * 5000 and status["score_multiplier"] == weight
    assert policy.entry_limits(score)["depth_fraction"] == pytest.approx(.05 * weight)
    assert policy.entry_limits(score)["nav_fraction"] == pytest.approx(.0025 * weight)
    assert ticket.launch(automatic=True) == 0
    sell, cover = ticket.broker.sent
    assert sell["shares"] == int(5000 * weight / ticket.broker.book["ask"])
    assert cover["shares"] == sell["shares"]
    assert ticket.launch(automatic=True) == 0
    assert ticket.broker.calls.count("connect") == 1


def test_scored_repeat_respects_displayed_size(ticket):
    scored_ticket(ticket, 49, 1)
    ticket.broker.book["bid_size"] = 1000
    assert ticket.launch(automatic=True) == 0
    assert ticket.broker.sent[0]["shares"] == 50


@pytest.mark.parametrize("broken", ["prior_policy", "mispriced", "too_few", "stale", "unverified", "unknown", "conflict"])
def test_scored_repeat_rejects_bad_decision_before_broker(ticket, broken):
    row = scored_ticket(ticket, 35, 1)
    if broken == "prior_policy":
        row["checks"]["fundamentals"]["policy"] = "reverse_split_live.v1"
    elif broken == "mispriced":
        row["checks"]["fundamentals"]["multiplier"] = 2
    elif broken == "too_few":
        row["financials"]["signal_count"] = 2
    elif broken == "stale":
        row["financials"]["period"] = "2025-01-01"
    elif broken == "unverified":
        row["checks"]["repeat"]["state"] = "unknown"
    elif broken == "unknown":
        row["financials"]["score"] = None
    else:
        row["financials"]["status"] = "financial_source_conflict"
    ticket.publish_generation()
    assert ticket.launch(automatic=True) == 0
    assert not ticket.broker.calls


def test_scored_policy_requires_distinct_authorization():
    from dataclasses import replace
    assert Policy().digest != replace(Policy(), version=SCORED_REPEATS).digest
    for bad in (None, True, float("nan"), -1, "45", 101):
        with pytest.raises(safety.SafetyError):
            score_multiplier(bad)


def test_automatic_ticket_uses_exact_cap_and_one_attempt_without_an_operator(ticket):
    arm_automatic(ticket)
    assert ticket.launch(automatic=True) == 0
    sell, cover = ticket.broker.sent
    assert sell["side"] == "SELL" and cover["side"] == "BUY"
    assert sell["shares"] * ticket.broker.book["ask"] <= 10_000
    assert cover["shares"] == sell["shares"]
    assert ticket.broker.calls.count("connect") == 1
    assert ticket.broker.calls[-1] == "disconnect"


def test_automatic_ticket_selects_first_verified_receipt_from_an_unordered_feed(ticket):
    arm_automatic(ticket)
    first = ticket.operations["candidates"][0]
    later = {**first, "id": "sec:later", "cik": "58732", "ticker": "LATER",
             "first_seen_at": (safety.timestamp(first["first_seen_at"]) + timedelta(seconds=2)).isoformat()}
    ticket.operations["candidates"].insert(0, later)
    ticket.evidence["identities"]["LATER"] = {**ticket.evidence["identities"]["TEST"], "cik": "58732", "conid": 1002}
    for key in ("eligibility", "borrow"):
        ticket.evidence[key]["1002"] = {**ticket.evidence[key]["1001"], "conid": 1002}
    ticket.publish_generation()
    assert ticket.launch(automatic=True) == 0
    with sqlite3.connect(ticket.state) as database:
        value = database.execute("SELECT value FROM meta WHERE key='live_pilot_checked:2026-11-18'").fetchone()[0]
    attempt = json.loads(value)
    assert attempt["id"] == first["id"] and attempt["launch_mode"] == "automatic"
    assert ticket.launch(automatic=True) == 0
    assert ticket.broker.calls.count("connect") == 1


@pytest.mark.parametrize("block", ["supervised-arm", "rule-mismatch", "expired-arm", "after-hours",
                                  "missing-receipt", "screen", "score", "ssr", "listener", "cap"])
def test_automatic_ticket_refuses_before_connect(ticket, monkeypatch, block):
    arm_automatic(ticket, ceiling=10_001 if block == "cap" else 10_000)
    base = ticket.root.parent
    if block == "supervised-arm":
        config = json.loads((base / "config.json").read_text())
        write_arm(base / "arm_file", Policy(**config["policy"]))
    elif block == "rule-mismatch":
        arm_automatic(ticket, gateway_rules="wrong")
    elif block == "expired-arm":
        arm_automatic(ticket, valid_until=NOW)
    elif block == "after-hours":
        ticket.broker.clock = "2026-11-18T21:00:01Z"
    elif block == "missing-receipt":
        ticket.meta.unlink()
    elif block == "screen":
        ticket.operations["candidates"][0]["result"] = "needs_review"
        ticket.publish_generation()
    elif block == "score":
        ticket.operations["candidates"][0]["financials"]["score"] = 59
        ticket.publish_generation()
    elif block == "ssr":
        ticket.evidence["eligibility"]["1001"]["ssr"] = True
    elif block == "listener":
        def changed_listener(*_):
            raise safety.SafetyError("local Gateway listener ownership is missing or changed")
        monkeypatch.setattr(pilot, "require_protected_gateway_listener", changed_listener)
    assert ticket.launch(automatic=True) == (2 if block == "cap" else 0)
    assert ticket.broker.calls == []
    assert ticket.broker.sent == []


def test_automatic_and_supervised_share_one_client_lock(ticket):
    arm_automatic(ticket)
    with acquire_file_lock(ticket.gateway_lock, "held"):
        assert ticket.launch(automatic=True) == 2
    assert ticket.broker.calls == []
    assert ticket.launch() == 2  # An automatic arm only opens automatic entries.
    assert ticket.launch(automatic=True) == 0
    assert ticket.broker.calls.count("connect") == 1


@pytest.mark.parametrize("change", [
    {"result": "needs_review"},
    {"original_publication_blocker": "Original press release publication time is unverified"},
], ids=["financial-screen", "publication-clock"])
def test_automatic_rechecks_changed_candidate_after_margin(ticket, monkeypatch, change):
    arm_automatic(ticket)

    async def change_during_preview(conid, shares, price):
        ticket.operations["candidates"][0].update(change)
        ticket.publish_generation()
        return ticket.broker.preview

    monkeypatch.setattr(ticket.broker, "margin", change_during_preview)
    assert ticket.launch(automatic=True) == 2
    assert ticket.broker.calls.count("connect") == 1
    assert ticket.broker.sent == []
    assert ticket.launch(automatic=True) == 0
    assert ticket.broker.calls.count("connect") == 1


def test_automatic_lost_order_ack_uses_the_attempt_and_requires_recovery(ticket):
    arm_automatic(ticket)
    ticket.broker.fail_submit = True
    assert ticket.launch(automatic=True) == 2
    assert ticket.broker.calls.count("connect") == 1
    assert [order["side"] for order in ticket.broker.sent] == ["SELL"]
    assert ticket.launch(automatic=True) == 0
    assert ticket.broker.calls.count("connect") == 1
    with sqlite3.connect(ticket.state) as database:
        assert database.execute("SELECT state FROM orders").fetchone()[0] == "uncertain"


def test_pilot_checks_strict_ssr_again_before_submitting(ticket, monkeypatch):
    async def after_preview(conid, shares, price):
        ticket.broker.proof = {**ticket.broker.proof, "ssr": None}
        return ticket.broker.preview

    monkeypatch.setattr(ticket.broker, "margin", after_preview)
    assert ticket.launch() == 2
    assert ticket.broker.calls == ["listener", "connect", "snapshot", "disconnect"]
    assert ticket.broker.sent == []


def test_live_regular_ticket_rechecks_automatic_sec_approval_after_margin(ticket, monkeypatch):
    candidate = ticket.operations["candidates"][0]
    accession = "0001104659-26-123456"
    source = f"https://www.sec.gov/Archives/edgar/data/{candidate['cik']}/{accession.replace('-', '')}/{accession}.txt"
    day = candidate["action_day"]
    proof = {
        "schema": "rs_sec_split_terms.v1", "cik": candidate["cik"], "ticker": candidate["ticker"],
        "accession": accession, "source_url": source, "source_sha256": candidate["source_sha256"],
        "legal_effective_date": day, "trading_date": day, "ratio": candidate["ratio"],
        "new_cusip": "52187K309", "security_class": "common shares",
        "published_at": candidate["published_at"], "received_at": candidate["first_seen_at"], "captured_at": NOW,
    }
    candidate.update(publication_clock="timestamp", effective_date=day, legal_effective_date=day, trading_date=day,
                     source_urls=[{"url": source, "sha256": candidate["source_sha256"]}], sec_split_terms=proof)
    ticket.evidence["identities"]["TEST"].update(action_id=candidate["id"], terms_basis="sec_verified",
                                                 proof={"sec_terms": proof})

    async def after_preview(conid, shares, price):
        candidate["sec_split_terms"] = None  # A conflicting exchange correction arrived.
        (ticket.meta.parent / "operations.json").write_text(json.dumps(ticket.operations))
        return ticket.broker.preview

    monkeypatch.setattr(ticket.broker, "margin", after_preview)
    assert ticket.launch() == 2
    assert ticket.broker.calls == ["listener", "connect", "snapshot", "disconnect"]
    assert ticket.broker.sent == []


def set_opening_case(ticket, *, now="2026-11-18T14:30:05Z"):
    candidate = ticket.operations["candidates"][0]
    day = now[:10]
    published = f"{day}T13:00:00Z"
    received = f"{day}T13:01:31.670Z"
    analyzed = f"{day}T13:01:58.385Z"
    candidate.update(published_at=published, first_seen_at=received, publication_clock="timestamp",
                     analyzed_at=analyzed, effective_date=candidate["action_day"],
                     trading_date=candidate["action_day"], result="passes_screen")
    candidate["checks"].update(fundamentals={"state": "pass"}, timing={"state": "pass"})
    candidate["financials"]["score"] = 65
    candidate["opening_research"] = {
        "decision_id": "c" * 64, "completed_at": analyzed,
        "source_sha256s": [candidate["source_sha256"]],
    }
    ticket.evidence["identities"]["TEST"]["at"] = analyzed
    ticket.operations.update(generated_at=now, state_at=now)
    ticket.broker.clock = now
    for row in (ticket.broker.proof, ticket.broker.loan, ticket.broker.preview):
        row["at"] = now
    for path in (*ticket.root.rglob("heartbeat.json"), *ticket.root.rglob("book_margin_spx.json")):
        path.write_text(json.dumps({**json.loads(path.read_text()), "ts": now}))
    return candidate


@pytest.mark.parametrize(("now", "expected_outcome", "due"), [
    ("2026-11-18T14:27:00Z", "waiting", "2026-11-18T14:30:00+00:00"),
    ("2026-11-18T14:56:00Z", "ready", "2026-11-18T15:00:00+00:00"),
])
def test_passing_rehearsal_ticket_keeps_review_notice_when_local_checks_pass(ticket, now, expected_outcome, due):
    candidate = set_opening_case(ticket, now=now)
    candidate["id"] = "sec:0001493152-26-054122"
    policy = Policy(premarket_entry_window_seconds=1800)
    row = candidate_status(candidate, ticket.operations, ticket.evidence, policy, Calendar(), now)

    assert row["outcome"] == expected_outcome
    assert row["review_due_at"] == due
    assert row["ticket_id"] == candidate["id"]
    alert = alert_state({"session_day": "2026-11-18", "candidates": [row], "feed": {"fresh": True}})
    assert alert == "RS review due within five minutes for TEST. Check SSI Execution for the remaining checks."


def configure_extended_opening_window(ticket):
    config_file = ticket.root.parent / "config.json"
    config = json.loads(config_file.read_text())
    config["policy"]["premarket_entry_window_seconds"] = 1800
    config_file.write_text(json.dumps(config))
    write_arm(ticket.root.parent / "arm_file", Policy(**config["policy"]))


@pytest.mark.parametrize(("now", "expected_orders"), [
    ("2026-11-18T14:50:00Z", 2),
    ("2026-11-18T15:00:00Z", 0),
])
def test_extended_opening_window_has_an_exclusive_ten_am_cutoff(ticket, now, expected_orders):
    configure_extended_opening_window(ticket)
    set_opening_case(ticket, now=now)
    assert ticket.launch() == 0
    assert len(ticket.broker.sent) == expected_orders
    assert ticket.broker.calls.count("connect") == int(bool(expected_orders))


def test_extended_opening_window_does_not_change_regular_release_timing():
    policy = Policy(premarket_entry_window_seconds=1800)
    regular = signal(published_at="2026-11-18T14:30:00Z", first_seen_at="2026-11-18T14:30:05Z")
    assert entry_window(regular, Calendar(), policy).deadline.isoformat() == "2026-11-18T14:45:00+00:00"
    assert policy.digest != Policy().digest


def test_three_thirty_cutoff_keeps_the_original_regular_clock_and_short_session_cover_budget():
    policy = Policy(premarket_entry_window_seconds=21600, entry_cutoff_et="15:30")
    calendar = Calendar()
    premarket = signal(published_at="2026-11-18T13:00:00Z", first_seen_at="2026-11-18T13:01:00Z",
                       publication_clock="timestamp")
    window = entry_window(premarket, calendar, policy)
    assert not window.expired("2026-11-18T20:29:59Z")
    assert window.expired("2026-11-18T20:30:00Z")
    late = signal(published_at="2026-11-18T20:20:00Z", first_seen_at="2026-11-18T20:21:00Z")
    assert entry_window(late, calendar, policy).expired("2026-11-18T20:30:00Z")
    normal = signal(published_at="2026-11-18T18:00:00Z", first_seen_at="2026-11-18T18:01:00Z")
    assert entry_window(normal, calendar, policy).deadline.isoformat() == "2026-11-18T18:15:00+00:00"
    early = signal(published_at="2026-11-27T17:45:00Z", first_seen_at="2026-11-27T17:46:00Z")
    assert entry_window(early, calendar, policy).deadline < safety.timestamp("2026-11-27T18:00:00Z")


def test_after_close_carries_to_one_exchange_session_with_an_exclusive_cutoff():
    policy = Policy(allow_overnight_entries=True)
    calendar = Calendar()
    holiday = signal(published_at="2026-11-25T21:05:39Z",
                     first_seen_at="2026-11-25T21:06:52Z", publication_clock="timestamp")
    with pytest.raises(ValueError, match="outside"):
        entry_window(holiday, calendar, Policy())
    window = entry_window(holiday, calendar, policy)
    assert window.kind == "next_session"
    assert window.opens_at.isoformat() == "2026-11-27T14:30:00+00:00"
    assert window.deadline < safety.timestamp("2026-11-27T18:00:00Z")
    after_short_close = signal(published_at="2026-11-27T18:05:39Z",
                               first_seen_at="2026-11-27T18:06:52Z", publication_clock="timestamp")
    monday = entry_window(after_short_close, calendar, policy)
    assert monday.opens_at.isoformat() == "2026-11-30T14:30:00+00:00"
    assert not monday.expired("2026-11-30T20:29:59Z")
    assert monday.expired("2026-11-30T20:30:00Z")


@pytest.mark.parametrize(("now", "publication_blocker", "creates_ticket"), [
    ("2026-11-18T19:00:00Z", None, True),
    ("2026-11-18T19:00:00Z", "Original press release publication time is unverified", False),
    ("2026-11-18T20:30:00Z", None, False),
])
def test_next_session_automatic_ticket_can_enter_when_a_late_passing_decision_arrives(
    ticket, now, publication_blocker, creates_ticket,
):
    config_path = ticket.root.parent / "config.json"
    config = json.loads(config_path.read_text())
    config["policy"].update(allow_overnight_entries=True, entry_cutoff_et="15:30")
    config_path.write_text(json.dumps(config))
    candidate = set_opening_case(ticket, now=now)
    candidate.update(published_at="2026-11-17T21:05:39Z", first_seen_at="2026-11-17T21:06:52Z",
                     analyzed_at="2026-11-18T18:59:00Z", original_publication_blocker=publication_blocker)
    candidate["session_research"] = {**candidate.pop("opening_research"),
                                     "completed_at": candidate["analyzed_at"], "session_day": "2026-11-18"}
    arm_automatic(ticket)
    assert ticket.launch(automatic=True) == 0
    assert ticket.broker.calls.count("connect") == int(creates_ticket)
    assert [order["side"] for order in ticket.broker.sent] == (["SELL", "BUY"] if creates_ticket else [])

def test_preopen_research_reaches_the_supervised_ticket_once(ticket):
    candidate = set_opening_case(ticket)
    assert ticket.launch() == 0
    assert [row["side"] for row in ticket.broker.sent] == ["SELL", "BUY"]
    candidate.update(id="later:headline", published_at="2026-11-18T14:30:00Z",
                     first_seen_at="2026-11-18T14:30:01Z")
    assert ticket.launch() == 2  # Restarting with a duplicate cannot open another ticket.
    assert ticket.broker.calls.count("connect") == 1


@pytest.mark.parametrize("blocker", ["no_screen", "cutoff", "post_split", "unknown_status"])
def test_opening_does_not_relax_any_entry_gate(ticket, blocker):
    now = "2026-11-18T14:45:00Z" if blocker == "cutoff" else "2026-11-18T14:30:05Z"
    candidate = set_opening_case(ticket, now=now)
    if blocker == "no_screen":
        candidate["opening_research"]["completed_at"] = "2026-11-18T14:30:00Z"
    elif blocker == "post_split":
        candidate["trading_date"] = "2026-11-18"
    elif blocker == "unknown_status":
        ticket.broker.proof["ssr"] = None
    assert ticket.launch() == 0
    assert ticket.broker.calls == []
    assert ticket.broker.sent == []


def test_pretrade_work_cannot_extend_the_opening_cutoff(ticket, monkeypatch, capsys):
    set_opening_case(ticket, now="2026-11-18T14:44:55Z")

    async def margin(conid, shares, price):
        ticket.broker.clock = "2026-11-18T14:45:00Z"
        return ticket.broker.preview

    monkeypatch.setattr(ticket.broker, "margin", margin)
    assert ticket.launch() == 2
    assert "Pilot entry window expired" in capsys.readouterr().out
    assert ticket.broker.calls.count("connect") == 1
    assert ticket.broker.sent == []


def test_later_headline_cannot_reset_an_unattempted_window_after_restart(ticket):
    first = set_opening_case(ticket, now="2026-11-18T14:46:00Z")
    ticket.operations["candidates"].append({**first, "id": "wire:duplicate",
        "published_at": "2026-11-18T14:45:55Z", "first_seen_at": "2026-11-18T14:45:59Z"})
    for _ in range(2):
        assert ticket.launch() == 0
    assert ticket.broker.calls == []


@pytest.mark.parametrize("ticket", ["2026-11-20"], indirect=True)
@pytest.mark.parametrize(("research_time", "sides"), [
    ("2026-11-20T14:29:59Z", ["SELL", "BUY"]),
    ("2026-11-20T14:30:00Z", []),
])
def test_friday_premarket_automatic_ticket_requires_pre_open_research(ticket, research_time, sides):
    config_path = ticket.root.parent / "config.json"
    config = json.loads(config_path.read_text())
    config["policy"].update(premarket_entry_window_seconds=21600, entry_cutoff_et="15:30")
    config_path.write_text(json.dumps(config))
    candidate = set_opening_case(ticket, now="2026-11-20T15:50:00Z")
    candidate["opening_research"]["completed_at"] = research_time
    arm_automatic(ticket)

    assert ticket.launch(automatic=True) == 0
    assert [order["side"] for order in ticket.broker.sent] == sides
    assert ticket.broker.calls.count("connect") == int(bool(sides))
    if sides:
        short, cover = ticket.broker.sent
        assert short["shares"] * ticket.broker.book["ask"] <= 10_000
        assert cover["shares"] == short["shares"]
        assert ticket.broker.calls[-1] == "disconnect"
        assert read_ticket(ticket.state, "2026-11-20")["broker_confirmed_flat"]


@pytest.mark.parametrize("day", ["2026-12-05", "2026-11-26"])
def test_weekend_and_holiday_premarket_releases_have_no_window(day):
    candidate = {"published_at": f"{day}T13:00:00Z", "first_seen_at": f"{day}T13:01:00Z",
                 "publication_clock": "timestamp"}
    with pytest.raises(safety.SafetyError):
        entry_window(candidate, Calendar(), Policy())


def test_opnw_observed_financial_conflict_blocks_its_thursday_open():
    opnw = {
        "id": "sec:0001214659-26-015043", "cik": "1104038", "ticker": "OPNW", "status": "scheduled",
        "published_at": "2026-12-03T13:00:00Z", "first_seen_at": "2026-12-03T13:01:31.670Z",
        "publication_clock": "timestamp", "first_analysis_at": "2026-12-03T13:01:58.385Z",
        "effective_date": "2026-12-07", "trading_date": "2026-12-07", "ratio": 10,
        "result": "needs_review", "financials": {"score": None, "status": "financial_source_conflict"},
        "checks": {"announcement": {"state": "pass"}, "repeat": {"state": "pass"},
                   "fundamentals": {"state": "unknown", "reason": "financial_source_conflict"}},
    }
    calendar, policy = Calendar(), Policy()
    at_open = candidate_status(opnw, {}, {}, policy, calendar, "2026-12-03T14:30:00Z")
    assert at_open["outcome"] == "blocked"
    assert at_open["reason"] == "Filed financial sources conflict"
    assert at_open["entry_deadline"] == "2026-12-03T14:45:00+00:00"
    before_open = candidate_status(opnw, {}, {}, policy, calendar, "2026-12-03T14:25:00Z")
    assert before_open["review_due_at"] is None
    late = candidate_status(opnw, {}, {}, policy, calendar, "2026-12-03T14:45:00Z")
    assert late["outcome"] == "expired" and late["reason"] == at_open["reason"]


def test_unconfirmed_entry_cancellation_blocks_cover_and_preserves_liability(ticket, capsys):
    ticket.broker.partial, ticket.broker.confirm_cancel = True, False
    assert ticket.launch() == 2
    assert "live cancellation unconfirmed" in capsys.readouterr().out
    assert [row["side"] for row in ticket.broker.sent] == ["SELL"]
    assert len(ticket.broker.cancelled) == 1
    with sqlite3.connect(ticket.state) as db:
        assert db.execute("SELECT shares FROM positions").fetchone() == (17,)
        assert db.execute("SELECT value FROM meta WHERE key='entry_halt'").fetchone() == ('"live_ticket_requires_attention"',)


def test_recovery_only_refuses_to_start_a_new_ticket_while_armed(ticket, capsys):
    assert ticket.launch(recover_only=True) == 2
    assert "existing live ticket journal" in capsys.readouterr().out
    assert not ticket.state.exists()
    candidates = ticket.operations["candidates"]
    ticket.operations["candidates"] = []
    assert ticket.launch() == 0
    ticket.operations["candidates"] = candidates

    assert ticket.launch(recover_only=True) == 2
    assert "no outstanding RS order or position" in capsys.readouterr().out
    assert ticket.broker.calls == []
    assert ticket.broker.sent == []


def test_recovery_only_covers_confirmed_shares_after_cancel_is_resolved(ticket):
    broker = ticket.broker
    broker.partial = True
    broker.confirm_cancel = False
    assert ticket.launch() == 2
    assert broker.snap["positions"][1001] == -17

    # The next broker session confirms the existing sell order was cancelled.
    order = next(row for row in broker.snap["orders"] if row["ref"] == broker.sent[0]["ref"])
    order["state"] = "cancelled"
    ticket.state.with_name("arm_file").unlink()

    assert ticket.launch(recover_only=True) == 0
    assert [row["side"] for row in broker.sent] == ["SELL", "BUY"]
    assert broker.sent[1]["shares"] == 17
    assert broker.snap["positions"][1001] == 0
    assert broker.calls.count("connect") == broker.calls.count("disconnect") == 2


def test_live_adapter_reconciles_current_ticket_from_owned_order_callbacks():
    own = SimpleNamespace(order=SimpleNamespace(orderRef="owned"))
    foreign = SimpleNamespace(order=SimpleNamespace(orderRef="foreign"))
    fills = [object()]
    ib = SimpleNamespace(trades=lambda: [foreign, own], fills=lambda: fills)
    broker = LiveIBKR(LIVE, lambda: {}, ib=ib)
    broker.ticket_transmitted = True
    broker.known_refs = {"owned"}
    assert run(broker._order_snapshot()) == ([own], fills, [])


def test_late_sell_while_cancel_in_flight_is_included_in_cover(ticket, monkeypatch):
    broker = ticket.broker
    broker.partial = True
    original = broker.cancel

    async def late_fill_before_cancel(row):
        broker.execute(0, shares=8, exec_id="late-sell")
        await original(row)

    monkeypatch.setattr(broker, "cancel", late_fill_before_cancel)
    assert ticket.launch() == 0
    assert [o["side"] for o in broker.sent] == ["SELL", "BUY"]
    assert broker.sent[1]["shares"] == 25  # 17 before expiry plus 8 before confirmation.
    assert broker.snap["positions"][1001] == 0
    assert len(broker.cancelled) == 1


@pytest.mark.parametrize("missing_ack_side", ["SELL", "BUY"])
def test_recovery_reconciles_broker_fill_after_lost_ack(ticket, monkeypatch, missing_ack_side):
    broker = ticket.broker
    original = broker.submit

    async def accept_and_lose_ack(intent):
        ack = await original(intent)
        if intent["side"] == missing_ack_side:
            raise ConnectionError("ack lost after broker fill")
        return ack

    monkeypatch.setattr(broker, "submit", accept_and_lose_ack)
    assert ticket.launch() == 2
    assert not read_ticket(ticket.state, "2026-11-18")["broker_confirmed_flat"]
    ticket.state.with_name("arm_file").unlink()
    monkeypatch.setattr(broker, "submit", original)
    assert ticket.launch(recover_only=True) == 0
    assert [o["side"] for o in broker.sent] == ["SELL", "BUY"]
    assert broker.snap["positions"][1001] == 0
    assert read_ticket(ticket.state, "2026-11-18")["broker_confirmed_flat"]
    assert ticket.launch(recover_only=True) == 2
    assert broker.calls.count("connect") == 2


def test_prior_same_day_flat_cannot_confirm_another_terminal_ticket(ticket):
    assert ticket.launch() == 0
    day = "2026-11-18"
    assert read_ticket(ticket.state, day)["broker_confirmed_flat"]
    with sqlite3.connect(ticket.state) as db:
        db.execute("""INSERT INTO orders(ref,signal_id,issuer,conid,side,shares,limit_price,
                        state,filled,payload)
                      SELECT 'RSLIVE|later','another-action',issuer,conid,'SELL',1,limit_price,
                        'cancelled',0,payload FROM orders LIMIT 1""")
    assert not read_ticket(ticket.state, day)["broker_confirmed_flat"]


def test_disarmed_recovery_covers_only_the_residual_after_late_buy_and_borrow_outage(ticket, monkeypatch):
    broker = ticket.broker
    original = broker.submit

    async def partial_buy_then_disconnect(intent):
        if intent["side"] == "SELL":
            return await original(intent)
        await LiveBroker.submit(broker, intent)
        broker.execute(1, shares=9, exec_id="first-partial-cover")
        raise ConnectionError("lost acknowledgment on a partially filled BUY")

    monkeypatch.setattr(broker, "submit", partial_buy_then_disconnect)
    assert ticket.launch() == 2
    broker.execute(1, shares=4, exec_id="late-partial-cover")
    broker.clock = (safety.timestamp(NOW) + timedelta(seconds=16)).isoformat()
    ticket.state.with_name("arm_file").unlink()
    monkeypatch.setattr(broker, "submit", original)

    async def no_borrow_file(conid):
        raise FileNotFoundError("local borrow evidence unavailable")

    monkeypatch.setattr(broker, "borrow", no_borrow_file)
    assert ticket.launch(recover_only=True) == 0
    sell, first_buy, final_buy = broker.sent
    assert [order["side"] for order in broker.sent] == ["SELL", "BUY", "BUY"]
    assert [row["ref"] for row in broker.cancelled] == [first_buy["ref"]]
    assert final_buy["shares"] == sell["shares"] - 13
    assert broker.snap["positions"][1001] == 0
    report = read_ticket(ticket.state, "2026-11-18")
    assert report["broker_confirmed_flat"] and report["halted"]


def test_crash_after_terminal_fill_requires_independent_flat_confirmation_on_later_checks(ticket, monkeypatch):
    original = Journal.event
    lost = {}

    def crash_before_flat(self, at, kind, payload):
        if kind == "live_ticket_flat":
            lost.update(at=at, payload=payload)
            raise OSError("process died before durable flat receipt")
        return original(self, at, kind, payload)

    monkeypatch.setattr(Journal, "event", crash_before_flat)
    assert ticket.launch() == 2
    assert ticket.broker.snap["positions"][1001] == 0
    assert len(ticket.broker.sent) == 2
    refs = [row["ref"] for row in ticket.broker.sent]
    config = json.loads(ticket.state.with_name("config.json").read_text())
    stop = ticket.state.with_name("kill")
    # A legacy flat receipt or a recent proof for another ticket on this stock is insufficient.
    with sqlite3.connect(ticket.state) as db:
        for payload in ({"conid": 1001}, dict(lost["payload"], last_order_ref=refs[0])):
            db.execute("INSERT INTO events(at,kind,payload) VALUES(?,?,?)",
                       (lost["at"], "live_ticket_flat", json.dumps(payload)))
    for day in (NOW, "2026-11-19T15:00:00Z"):
        result = watchdog.observe(config, ticket.state, stop, owner_present=lambda _: False, now=day)
        assert result["state"] == "needs_review" and result["issue"] == "flat_confirmation_missing"
        assert result["orders_unresolved"] == result["shares_open"] == 0
        assert result["unconfirmed_tickets"] == 1
        assert result["broker_recovery_enabled"] is False
        assert "broker confirmation missing" in result["reason"].lower()
        assert "broker confirmation" in alert_state(
            {"watchdog_state": result["state"], "watchdog_issue": result["issue"]}).lower()
    assert not stop.exists()
    assert ticket.launch(recover_only=True) == 2
    assert ticket.broker.calls.count("connect") == 1 and len(ticket.broker.sent) == 2

    # Restore the actual missing proof in this fault fixture only.
    with sqlite3.connect(ticket.state) as db:
        db.execute("INSERT INTO events(at,kind,payload) VALUES(?,?,?)",
                   (lost["at"], "live_ticket_flat", json.dumps(lost["payload"])))
    assert watchdog.observe(config, ticket.state, stop, owner_present=lambda _: False, now=NOW)["state"] == "idle"
