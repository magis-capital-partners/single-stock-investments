import json
from pathlib import Path

import pytest

from _system.trading.rs_paper_executor import watchdog
from _system.trading.tests.test_rs_live_guards import live_config, signal, NOW
from _system.trading.rs_paper_executor.journal import Journal
from _system.trading.rs_paper_executor.policy import Policy


def test_idle_has_no_effect(tmp_path):
    stop = tmp_path / "FLATTEN"
    status = watchdog.observe(live_config(), tmp_path / "missing.sqlite", stop)
    assert status["state"] == "idle" and status["broker_recovery_enabled"] is False
    assert not stop.exists()


@pytest.mark.parametrize("writer", [True, False])
def test_watchdog_only_stops_new_sales_when_an_owned_ticket_is_abandoned(tmp_path, writer):
    path, stop = tmp_path / "live.sqlite", tmp_path / "FLATTEN"
    config = live_config()
    journal = Journal(path, Policy(**config["policy"]).validate().digest, "RSLIVE|")
    journal.set("endpoint", {key: config["endpoint"][key] for key in ("account", "client_id", "port")})
    journal.set("journal_role", "live")
    journal.intent(signal(conid=1001), "SELL", 25, 10, NOW)
    journal.close()
    result = watchdog.observe(config, path, stop, owner_present=lambda _: writer)
    assert result["orders_unresolved"] == 1
    assert result["state"] == ("watching_ticket" if writer else "recovery_required")
    assert stop.exists() is (not writer)


def test_a_foreign_journal_is_not_treated_as_an_rs_liability(tmp_path):
    path, stop = tmp_path / "paper.sqlite", tmp_path / "FLATTEN"
    Journal(path, "paper").close()
    result = watchdog.observe(live_config(), path, stop, owner_present=lambda _: False)
    assert result["state"] == "needs_review"
    assert not stop.exists()


def test_watchdog_status_is_atomically_readable(tmp_path):
    path = tmp_path / "watchdog.json"
    watchdog.atomic_json(path, {"state": "idle"})
    watchdog.atomic_json(path, {"state": "recovery_required"})
    assert json.loads(path.read_text()) == {"state": "recovery_required"}
    assert list(tmp_path.iterdir()) == [path]
