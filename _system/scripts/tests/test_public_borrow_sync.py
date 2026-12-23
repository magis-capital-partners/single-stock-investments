import json
import sqlite3
from datetime import datetime, timezone

import pytest

from _system.scripts.reverse_splits import profit_borrow as b, public_borrow_sync as sync

NOW = datetime(2026, 12, 17, 1, tzinfo=timezone.utc)


def archive(path, day, time="14:00:00", symbol="ABC"):
    when = f"{day}T{time}Z"
    key = b.digest(("ibkr_public_ftp|" + when).encode())
    source = dict(id=key, source="ibkr_public_ftp", as_of=when, captured_at=when,
                  source_sha256=b.digest(when.encode()), source_rows=100, checksum_verified=1,
                  time_basis="IBKR_BOF_US_Eastern", source_url=b.URL)
    row = dict(source_id=key, symbol=symbol, as_of=when, fee_apr=.25, available_at_least=0,
               quality="public_indication", locate_approved=False)
    dest = path / (day + ".json")
    doc = json.loads(dest.read_text()) if dest.exists() else {"snapshots": []}
    doc["snapshots"].append({"source": source, "rows": [row]})
    b.write(dest, doc)
    return key


@pytest.fixture
def database():
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.executescript(b.SCHEMA)
        yield (lambda sql: [dict(r) for r in db.execute(sql)],
               lambda p: db.executescript(p.read_text(encoding="utf-8")))
    db.close()


def test_cross_day_gaps_skip_receipted_sources_and_keep_latest(tmp_path, database):
    query, execute = database
    latest = archive(tmp_path, "2026-12-17", "00:05:00")
    path = tmp_path / "d1.sql"
    sync.sync(tmp_path, path, query, execute, NOW)
    archive(tmp_path, "2026-12-16")
    archive(tmp_path, "2026-12-10", symbol="XYZ")
    sync.sync(tmp_path, path, query, execute, NOW)
    assert "INSERT INTO short_borrow_current" not in path.read_text()
    assert len(query("SELECT id FROM short_borrow_sources")) == 3
    assert query("SELECT source_id FROM short_borrow_current") == [{"source_id": latest}]
    sync.sync(tmp_path, path, query, lambda _: pytest.fail("Unexpected reimport"), NOW)


def test_current_first_then_yesterday_then_oldest_within_budget(tmp_path, database):
    query, _ = database
    old = archive(tmp_path, "2026-12-01")
    early = archive(tmp_path, "2026-12-16")
    newest = archive(tmp_path, "2026-12-16", "21:03:15")
    assert list(sync.plan(tmp_path, query, NOW, 14)[0]) == [newest, early]
    assert list(sync.plan(tmp_path, query, NOW, 20)[0]) == [newest, early, old]
    with pytest.raises(ValueError, match="budget"):
        sync.plan(tmp_path, query, NOW, 7)


def test_replay_leaves_room_for_todays_dashboard_import(tmp_path, database):
    query, execute = database
    execute_sql = tmp_path / "runs.sql"
    execute_sql.write_text("CREATE TABLE pipeline_runs (imported_at TEXT, status TEXT);")
    execute(execute_sql)
    seed_writes, retention = 3 * 12_756, 5_000
    assert sync.allowance(query, NOW, 69_400) + seed_writes + retention < 69_400
    # A partial valuation refresh or yesterday's import does not release the claim.
    query("INSERT INTO pipeline_runs VALUES ('2026-12-17T00:40:00+00:00', 'partial')")
    query("INSERT INTO pipeline_runs VALUES ('2026-12-16T23:59:59Z', 'complete')")
    assert sync.allowance(query, NOW, 69_400) == 69_400 - sync.SEED_CLAIM
    archive(tmp_path, "2026-12-16")
    path = tmp_path / "d1.sql"
    sync.sync(tmp_path, path, query, lambda _: pytest.fail("Import must wait"), NOW,
              sync.allowance(query, NOW, 45_000))
    assert not path.exists()
    query("INSERT INTO pipeline_runs VALUES ('2026-12-17T00:59:00Z', 'complete')")
    assert sync.allowance(query, NOW, 45_000) == sync.MAX_WRITES
    assert sync.allowance(query, NOW, 30_000) == 30_000
    sync.sync(tmp_path, path, query, execute, NOW, sync.allowance(query, NOW, 45_000))
    assert len(query("SELECT id FROM short_borrow_sources")) == 1


def test_interrupted_import_replays_without_partial_receipt(tmp_path, database):
    query, execute = database
    archive(tmp_path, "2026-12-16")
    path = tmp_path / "d1.sql"

    def interrupt(file):
        file.write_text(file.read_text().split("INSERT OR IGNORE INTO short_borrow_sources")[0])
        execute(file)

    with pytest.raises(ValueError, match="receipt"):
        sync.sync(tmp_path, path, query, interrupt, NOW)
    assert not query("SELECT id FROM short_borrow_sources")
    sync.sync(tmp_path, path, query, execute, NOW)
    assert len(query("SELECT symbol FROM short_borrow_observations")) == 1
    query("UPDATE short_borrow_sources SET source_sha256='conflict'")
    with pytest.raises(ValueError, match="conflicting"):
        sync.sync(tmp_path, path, query, execute, NOW)


def test_unverified_mismatched_and_missing_rows(tmp_path, database):
    query, execute = database
    archive(tmp_path, "2026-12-16")
    path = tmp_path / "2026-12-16.json"
    d = json.loads(path.read_text())
    snap = d["snapshots"][0]
    snap["source"]["checksum_verified"] = 0
    b.write(path, d)
    assert not sync.plan(tmp_path, query, NOW)[0]
    snap["source"]["checksum_verified"] = 1
    snap["rows"][0]["source_id"] = "unrelated"
    b.write(path, d)
    with pytest.raises(ValueError, match="observation"):
        sync.plan(tmp_path, query, NOW)
    snap["rows"][0]["source_id"] = snap["source"]["id"]
    b.write(path, d)

    def omit_row(file):
        execute(file)
        query("DELETE FROM short_borrow_observations")

    with pytest.raises(ValueError, match="Incomplete"):
        sync.sync(tmp_path, tmp_path / "file.sql", query, omit_row, NOW)
    sync.sync(tmp_path, tmp_path / "file.sql", query, execute, NOW)
    assert len(query("SELECT symbol FROM short_borrow_observations")) == 1


def test_prune_at_most_one_and_keep_archive(tmp_path, database):
    query, execute = database
    archive(tmp_path, "2026-08-01")
    archive(tmp_path, "2026-08-02")
    path = tmp_path / "d1.sql"
    sync.sync(tmp_path, path, query, execute, NOW.replace(month=8))
    archive(tmp_path, "2026-12-16")
    assert sync.plan(tmp_path, query, NOW, 8)[3] is None
    sync.sync(tmp_path, path, query, execute, NOW)
    assert len(query("SELECT id FROM short_borrow_sources")) == 2
    assert len(query("SELECT symbol FROM short_borrow_observations")) == 2
    assert len(list(tmp_path.glob("*.json"))) == 3
