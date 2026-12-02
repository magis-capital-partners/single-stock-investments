from datetime import datetime, timedelta, timezone
from io import BytesIO
import json

import pytest

from _system.trading.rs_paper_executor import pilot_telemetry as telemetry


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
