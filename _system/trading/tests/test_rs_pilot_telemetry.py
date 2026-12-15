from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import sqlite3
from types import SimpleNamespace

import pytest

from _system.trading.rs_paper_executor import pilot_status, pilot_telemetry as telemetry, watchdog


def sample(now):
    return {
        "schema": "rs_pilot_status.v1", "account": "U***5366", "client_id": 60,
        "max_names": 1, "armed": False, "target_notional": 2500,
        "observed_at": now.isoformat(), "session_day": now.date().isoformat(),
        "feed": {"fresh": True, "recent_count": 0}, "evidence": {"ssr_clear_current": 0},
        "watchdog_state": "idle",
        "ticket": {"orders": [{"ref": "private-order-id", "ticker": "PRIVATE"}]},
    }


def test_reader_summary_excludes_trade_identity_and_invalidates_old_observations():
    now = datetime.now(timezone.utc)
    report = sample(now - timedelta(seconds=130))
    public = telemetry.bot_summary(report, now=now)
    assert public["current"] is False
    assert public["order_count"] == 1
    for sensitive in ("5366", "PRIVATE", "private-order-id", "target_notional"):
        assert sensitive not in json.dumps(public)


def test_upload_replay_keeps_newer_object_and_rejects_unmasked_account():
    now = datetime.now(timezone.utc)
    report = sample(now)
    encoded = json.dumps(report).encode()
    calls = []

    class MemoryR2:
        def open(self, request, timeout):
            calls.append((request.full_url, request.get_method()))
            return BytesIO(encoded)

    assert telemetry.publish(encoded, token="test", account=telemetry.ACCOUNT, opener=MemoryR2()) is False
    assert calls == [(f"https://api.cloudflare.com/client/v4/accounts/{telemetry.ACCOUNT}/"
                      f"r2/buckets/single-stock-reverse-splits-evidence/objects/{telemetry.KEY}", "GET")]
    with pytest.raises(ValueError, match="Invalid masked pilot report"):
        telemetry.checked(json.dumps({**report, "account": "U1234567"}).encode())


def test_receiver_accepts_ten_thousand_and_rejects_a_larger_pilot():
    report = {**sample(datetime.now(timezone.utc)), "target_notional": 10_000}
    assert telemetry.checked(json.dumps(report).encode())[0]["target_notional"] == 10_000
    with pytest.raises(ValueError, match="Invalid masked pilot report"):
        telemetry.checked(json.dumps({**report, "target_notional": 10_001}).encode())


def test_slack_transition_uses_only_redacted_text_and_deduplicates(tmp_path):
    now = datetime.now(timezone.utc)
    report = {**sample(now), "watchdog_state": "recovery_required"}
    webhook = "https://hooks.slack.com/services/TTEST/BTEST/synthetic"
    calls = []

    class MemorySlack:
        def open(self, request, timeout):
            calls.append(json.loads(request.data))
            return BytesIO(b"ok")

    for _ in range(2):
        telemetry.notify_slack(report, webhook, tmp_path / "last", opener=MemorySlack())
    assert calls == [{"text": "RS pilot needs attention. The NY4 watchdog flagged the local journal."}]

@pytest.mark.parametrize("existing_state", [False, True])
def test_slack_arm_alert_does_not_repeat_after_feed_recovers(tmp_path, existing_state):
    start = datetime(2026, 12, 11, 14, 35, tzinfo=timezone.utc)
    webhook = "https://hooks.slack.com/services/TTEST/BTEST/synthetic"
    path = tmp_path / "last"
    calls = []

    class MemorySlack:
        def open(self, request, timeout):
            calls.append(json.loads(request.data)["text"])
            return BytesIO(b"ok")

    if existing_state:
        path.write_text(json.dumps({
            "day": start.date().isoformat(), "observed_at": start.isoformat(), "sources": {},
            "last_alert": "RS announcement feed is overdue. Check SSI Execution for the saved and received times.",
        }))

    def observe(minute, *, armed=True, fresh=True):
        report = {**sample(start + timedelta(minutes=minute)), "ticket": {},
                  "armed": armed, "feed": {"fresh": fresh}}
        telemetry.notify_slack(report, webhook, path, opener=MemorySlack())

    observe(1)
    observe(2, fresh=False)
    observe(3, fresh=False)
    observe(4)
    observe(5, fresh=False)
    observe(6)
    assert calls.count(telemetry.ARMED_ALERT) == (0 if existing_state else 1)
    assert sum("feed is overdue" in message for message in calls) == 2
    observe(7, armed=False)
    observe(8)
    assert calls.count(telemetry.ARMED_ALERT) == (1 if existing_state else 2)


def test_slack_source_incidents_debounce_and_track_recovery_independently(tmp_path):
    start = datetime(2026, 12, 7, 14, 5, tzinfo=timezone.utc)
    webhook = "https://hooks.slack.com/services/TTEST/BTEST/synthetic"
    path = tmp_path / "last"
    calls = []

    class MemorySlack:
        def open(self, request, timeout):
            calls.append(json.loads(request.data)["text"])
            return BytesIO(b"ok")

    def observe(minute, names, *, fresh=True):
        report = {**sample(start + timedelta(minutes=minute)), "ticket": {},
                  "feed": {"fresh": fresh}, "sources_behind": [{"source": name} for name in names]}
        telemetry.notify_slack(report, webhook, path, opener=MemorySlack())

    wires = ["businesswire", "prnewswire"]
    for minute in range(5):
        observe(minute, wires + (["sec-8-K"] if minute else []))
    assert calls == []
    observe(5, wires)
    assert len(calls) == 1 and "businesswire, prnewswire" in calls[0]
    for minute in range(6, 9):
        observe(minute, wires)

    observe(9, ["prnewswire"])
    observe(10, ["prnewswire"], fresh=False)
    observe(11, wires)
    assert len(calls) == 2 and "feed is overdue" in calls[1]

    # A source that flaps after six healthy minutes stays on the same warning.
    for minute in range(12, 18):
        observe(minute, ["prnewswire"])
    for minute in range(18, 24):
        observe(minute, wires)
    assert len(calls) == 2

    for minute in range(24, 35):
        observe(minute, ["prnewswire"])
    for minute in range(35, 40):
        observe(minute, wires)
    assert len(calls) == 2
    observe(40, wires)
    assert len(calls) == 3 and "businesswire" in calls[2] and "prnewswire" not in calls[2]

    # A gap in the reports cannot count as confirmed source downtime.
    observe(50, ["sec-6-K"])
    for minute in range(53, 58):
        observe(minute, ["sec-6-K"])
    assert len(calls) == 3
    observe(58, ["sec-6-K"])
    assert len(calls) == 4 and "sec-6-K" in calls[3]


def test_delayed_filing_analysis_keeps_the_two_minute_alert():
    start = datetime(2026, 12, 7, 14, 5, tzinfo=timezone.utc)
    operations = {"dependencies": [{"id": "document_analysis", "delayed_jobs": 1}]}
    state = {"sources": {}}

    def observe(minute):
        at = start + timedelta(minutes=minute)
        issues = pilot_status.source_lag(operations, at.isoformat())
        return telemetry.sustained_source_issues({"sources_behind": issues, "feed": {"fresh": True}}, state, at)

    assert observe(0) == observe(1) == []
    assert observe(2) == ["announcement analysis"]


def test_slack_keeps_an_open_archive_warning_across_sessions_and_alerts_on_live_failure(tmp_path):
    start = datetime(2026, 12, 14, 14, 5, tzinfo=timezone.utc)
    webhook = "https://hooks.slack.com/services/TTEST/BTEST/synthetic"
    path = tmp_path / "last"
    calls = []

    class MemorySlack:
        def open(self, request, timeout):
            calls.append(json.loads(request.data)["text"])
            return BytesIO(b"ok")

    def observe(day, minute, *, gap=True, timed_out=False):
        at = start + timedelta(days=day, minutes=minute)
        source = {"id": "prnewswire", "kind": "news", "last_success": at.isoformat(),
                  "coverage_gap": int(gap)}
        if timed_out:
            source.update(status="degraded", error="Source request timed out")
        report = {**sample(at), "ticket": {}, "armed": True,
                  "sources_behind": pilot_status.source_lag({"sources": [source]}, at.isoformat())}
        telemetry.notify_slack(report, webhook, path, opener=MemorySlack())

    for minute in range(4):
        observe(0, minute)
    assert len(calls) == 2

    for minute in range(4):
        observe(1, minute)
    assert calls.count(telemetry.ARMED_ALERT) == 2
    assert len(calls) == 3
    assert sum("archive coverage" in message for message in calls) == 1

    for minute in range(4, 9):
        observe(1, minute, timed_out=True)
    assert sum("sources need attention" in message for message in calls) == 0
    observe(1, 9, timed_out=True)
    assert sum("sources need attention" in message for message in calls) == 1

    for minute in range(10, 14):
        observe(1, minute)
    assert sum("archive coverage" in message for message in calls) == 1

    for minute in range(14, 18):
        observe(1, minute, gap=False)
    for minute in range(18, 21):
        observe(1, minute)
    assert sum("archive coverage" in message for message in calls) == 2


@pytest.mark.parametrize("stale", [False, True])
def test_sender_uses_the_local_watchdog_ticket_even_when_its_sandbox_cannot_open_wal(tmp_path, monkeypatch, stale):
    from _system.trading.tests.test_rs_live_guards import live_config, signal
    from _system.trading.rs_paper_executor.journal import Journal
    from _system.trading.rs_paper_executor.policy import Policy

    config = live_config(tmp_path, target_notional=10_000, max_name_notional=10_000,
                         max_gross_notional=10_000, max_names=1)
    state_path = tmp_path / "state.sqlite"
    checked = datetime.now(timezone.utc) - timedelta(seconds=90 if stale else 2)
    journal = Journal(state_path, Policy(**config["policy"]).validate().digest, "RSLIVE|")
    journal.set("endpoint", {key: config["endpoint"][key] for key in ("account", "client_id", "port")})
    journal.set("journal_role", "live")
    journal.intent(signal(conid=1001), "SELL", 25, 10, checked.isoformat())
    journal.close()
    status = watchdog.observe(config, state_path, tmp_path / "halt", owner_present=lambda _: True,
                              now=checked.isoformat())

    def open_wal(*args):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(pilot_status, "read_ticket", open_wal)
    monkeypatch.setattr(pilot_status, "read_json", lambda _: config)
    monkeypatch.setattr(pilot_status, "read_local", lambda _: ({}, {}))
    monkeypatch.setattr(pilot_status, "load_if_present",
                        lambda path: status if str(path).endswith("watchdog.json") else {})
    sent = []

    def send_to_test_receiver(argv, *, input, **kwargs):
        sent.append(json.loads(input))
        return SimpleNamespace(stdout=b"RS report accepted")

    monkeypatch.setattr(telemetry.subprocess, "run", send_to_test_receiver)
    telemetry.send(force=True)

    [report] = sent
    assert report["ticket"]["journal_status"] == ("unavailable" if stale else "current")
    if stale:
        assert report["ticket"]["shares_short"] is None
        assert report["ticket"]["orders"] == []
        assert report["ticket"]["broker_confirmed_flat"] is False
    else:
        assert report["ticket"]["orders"][0]["shares"] == 25
        assert report["watchdog_state"] == "watching_ticket"


def test_legacy_candidate_report_only_alerts_for_a_passing_future_action():
    now = datetime(2026, 12, 7, 14, 25, tzinfo=timezone.utc)
    future = {"review_due_at": "2026-12-07T14:30:00Z", "effective_date": "2026-12-18"}
    report = {**sample(now), "ticket": {}, "candidates": [
        {**future, "ticker": "BOLD", "result": "needs_review", "score": None},
        {**future, "ticker": "HAO", "result": "filtered", "score": 25},
        {**future, "ticker": "LABT", "result": "passes_screen", "score": 80, "effective_date": "2026-12-07"},
        {**future, "ticker": None, "result": "passes_screen", "score": 80},
        {**future, "ticker": "YMAT", "result": "needs_review", "score": None},
    ]}
    assert telemetry.alert_state(report) is None
    report["candidates"].append({**future, "ticker": "READY", "result": "passes_screen", "score": 80})
    assert telemetry.alert_state(report) == "RS review due within five minutes for READY. Check SSI Execution for the remaining checks."
