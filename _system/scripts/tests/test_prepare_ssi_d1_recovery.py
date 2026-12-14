import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from _system.scripts import prepare_ssi_d1_recovery as recovery


def make_export(path: Path, *, foreign_migration: bool = False, letter_revisions: int = 0) -> tuple[str, bytes]:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE d1_migrations (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, applied_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        for migration in sorted(recovery.MIGRATIONS.glob("*.sql")):
            db.executescript(migration.read_text(encoding="utf-8"))
            db.execute("INSERT INTO d1_migrations (name) VALUES (?)", (migration.name,))
        if foreign_migration:
            db.execute("INSERT INTO d1_migrations (name) VALUES ('untracked.sql')")
        for run, hour in [("older", 12), ("close", 21)]:
            db.execute("""
                INSERT INTO portfolio_source_runs
                (source_run_id, schema_version, source, account_alias, as_of, complete, completeness_json,
                 content_sha256, object_key)
                VALUES (?, 'account_snapshot.v1', 'ibkr', 'test', ?, 1, '{"session_date":"2026-01-05"}',
                        'fixture', 'fixture/key')
            """, (run, f"2026-01-05T{hour}:00:00Z"))
        db.execute("""
            INSERT INTO portfolio_account_values (source_run_id, tag, value_decimal, source, as_of)
            VALUES ('close', 'example', '0', 'ibkr', '2026-01-05T21:00:00Z')
        """)
        db.execute("INSERT INTO portfolio_ingest_nonces VALUES ('fresh', CURRENT_TIMESTAMP), ('old', '2025-01-01')")
        db.execute("INSERT INTO sleeve_realized_generations VALUES ('g', 'test', '2026-01-05', 'complete', '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)")
        db.execute("INSERT INTO sleeve_realized_current (account, generation_id, through_date) VALUES ('test', 'g', '2026-01-05')")
        db.execute("INSERT INTO sleeve_realized_batches VALUES ('g', 0, 'page', 1)")
        text = "Line one\r\n-- this is data; ' café\n" * 4_000
        blob = b"\x00\xff\xff" * 40_000
        db.execute("""
            INSERT INTO sleeve_realized_pages
            VALUES ('page', 1, 1, '2026-01-05', '2026-01-05', '2026-01-05', '2026-01-05', ?, ?)
        """, (text, blob))
        db.execute("INSERT INTO sleeve_realized_pages VALUES ('orphan', 1, 1, '2026-01-05', '2026-01-05', '2026-01-05', '2026-01-05', '[]', '[]')")
        db.execute("UPDATE sqlite_sequence SET seq = seq + 101 WHERE name = 'd1_migrations'")
        if letter_revisions:
            db.execute("INSERT INTO fl_funds(id,name) VALUES ('example','Synthetic Fund')")
            db.execute("""
                INSERT INTO fl_letters(id,fund_id,content_hash,pipeline_version,ingested_at,published_revision)
                VALUES ('letter','example','hash','test','2026-01-05',?)
            """, (f"rev-{letter_revisions:03}",))
            db.execute("PRAGMA defer_foreign_keys = ON")
            # The raw SQLite row order is the reverse of the FK order.
            for n in range(letter_revisions, 0, -1):
                db.execute("""
                    INSERT INTO fl_revisions(id,letter_id,created_at,author,status,overview,content_json,checks_json,previous_revision)
                    VALUES (?,'letter','2026-01-05','fixture','published','','{}','{}',?)
                """, (f"rev-{n:03}", f"rev-{n - 1:03}" if n > 1 else None))
            db.execute("INSERT INTO fl_settings VALUES ('entity_resolver','fixture-v1')")
            db.commit()
        with path.open("w", encoding="utf-8", newline="") as handle:
            for statement in db.iterdump():
                handle.write(statement + "\n")
    return text, blob


def test_private_recovery_validates_migrations_retention_and_large_rows(tmp_path):
    raw = tmp_path / "source.sql"
    output = tmp_path / "bundle"
    expected_page = make_export(raw)
    original_digest = hashlib.sha256(raw.read_bytes()).hexdigest()

    report = recovery.prepare(raw, output, limit=180)

    assert hashlib.sha256(raw.read_bytes()).hexdigest() == original_digest
    assert report["book"]["session_date"] == "2026-01-05"
    assert report["before"]["portfolio_source_runs"]["rows"] == 2
    assert report["retained"]["portfolio_source_runs"]["rows"] == 1
    assert report["retained"]["portfolio_ingest_nonces"]["rows"] == 1
    assert report["retained"]["sleeve_realized_pages"]["rows"] == 1
    assert len(report["parts"]) >= 3
    assert (output / "manifest.json").exists()

    with closing(sqlite3.connect(":memory:")) as restored:
        restored.execute("PRAGMA foreign_keys = ON")
        for part in report["parts"]:
            sql = output / part["file"]
            assert part["estimated_writes"] <= 180
            assert hashlib.sha256(sql.read_bytes()).hexdigest() == part["sha256"]
            statements = list(recovery.dump_statements(sql))
            assert max(len(statement.encode("utf-8")) for statement in statements) <= recovery.SQL_LIMIT
            restored.executescript("BEGIN;\n" + sql.read_bytes().decode() + "\nCOMMIT;")
        assert restored.execute("SELECT records_json, daily_json FROM sleeve_realized_pages").fetchone() == expected_page
        assert restored.execute("SELECT count(*) FROM _ssi_restore_parts").fetchone() == (len(report["parts"]),)
        assert restored.execute("SELECT seq FROM sqlite_sequence WHERE name='d1_migrations'").fetchone() == (len(report["migrations"]) + 101,)


def test_recovery_rejects_an_untracked_migration(tmp_path):
    raw = tmp_path / "source.sql"
    make_export(raw, foreign_migration=True)
    with pytest.raises(recovery.RecoveryError, match="migration history"):
        recovery.prepare(raw, tmp_path / "bundle", limit=180)
    assert not (tmp_path / "bundle" / "manifest.json").exists()


def test_recovery_reports_inventory_without_import_files_if_over_target(tmp_path, monkeypatch):
    raw = tmp_path / "source.sql"
    output = tmp_path / "bundle"
    make_export(raw)
    monkeypatch.setattr(recovery, "TARGET_BYTES", 1)
    with pytest.raises(recovery.RecoveryError, match="Review inventory.json"):
        recovery.prepare(raw, output, limit=180)
    assert {path.name for path in output.iterdir()} == {"inventory.json"}


def test_split_restores_all_letter_revisions_to_a_separate_database(tmp_path):
    raw = tmp_path / "source.sql"
    output = tmp_path / "bundle"
    make_export(raw, letter_revisions=64)

    report = recovery.prepare(raw, output, limit=100, split_fund_letters=True)

    assert report["layout"] == "split-fund-letters"
    assert report["book"]["session_date"] == "2026-01-05"
    letters = json.loads((output / report["components"]["fund-letters"]["manifest"]).read_text())
    dashboard = json.loads((output / report["components"]["dashboard"]["manifest"]).read_text())
    assert letters["migrations"] == [
        "0023_fund_letters.sql", "0026_fund_letter_entities.sql", "0029_fund_letter_reader.sql",
    ]
    assert letters["retained"]["fl_settings"]["rows"] == 2
    assert all(table.startswith("fl_") or table == "d1_migrations" for table in letters["retained"])
    assert letters["retained"]["fl_revisions"]["rows"] == 64
    assert dashboard["retained"]["fl_revisions"]["rows"] == 0
    assert dashboard["retained"]["fl_settings"]["rows"] == 1
    assert dashboard["retained"]["portfolio_source_runs"]["rows"] == 1
    assert sum(
        'INSERT INTO "fl_revisions"' in (output / "fund-letters" / part["file"]).read_text()
        for part in letters["parts"]
    ) > 1

def test_catchup_replays_edits_and_removals_with_original_receipts(tmp_path):
    from _system.scripts import prepare_ssi_d1_catchup as catchup

    old_export = tmp_path / "old.sql"
    fresh_export = tmp_path / "fresh.sql"
    baseline = tmp_path / "baseline"
    refreshed = tmp_path / "refreshed"
    reconciled = tmp_path / "reconciled"

    _, blob = make_export(old_export, letter_revisions=3)
    with closing(sqlite3.connect(":memory:")) as db:
        recovery.load_export(db, old_export)
        db.execute("UPDATE fl_settings SET value='fixture-v2' WHERE key='entity_resolver'")
        db.execute("UPDATE fl_revisions SET overview='Synthetic edit' WHERE id='rev-002'")
        db.execute("UPDATE fl_letters SET published_revision='rev-004' WHERE id='letter'")
        db.execute("""
            INSERT INTO fl_revisions(id,letter_id,created_at,author,status,overview,content_json,checks_json,previous_revision)
            VALUES ('rev-004','letter','2026-01-05','fixture','published','','{}','{}','rev-002')
        """)
        db.execute("DELETE FROM fl_revisions WHERE id='rev-003'")
        expected_epoch = db.execute("SELECT value FROM fl_settings WHERE key='reader_epoch'").fetchone()
        assert expected_epoch and len(expected_epoch[0]) == 32
        updated_page = ("UTF-8 résumé and SQL quotes ' \r\n" * 4_000) + "changed"
        db.execute("UPDATE sleeve_realized_pages SET records_json=? WHERE content_sha='page'", (updated_page,))
        db.execute("UPDATE portfolio_account_values SET value_decimal='10' WHERE tag='example'")
        db.commit()
        with fresh_export.open("w", encoding="utf-8", newline="") as handle:
            for statement in db.iterdump():
                handle.write(statement + "\n")
    recovery.prepare(old_export, baseline, 120, split_fund_letters=True)
    recovery.prepare(fresh_export, refreshed, 120, split_fund_letters=True)
    result = catchup.prepare(baseline, refreshed, reconciled, limit=120)

    for role, info in result["components"].items():
        prior = catchup.read_manifest(baseline / role)
        after = catchup.read_manifest(reconciled / role)
        assert info["new_parts"] > 0
        assert after["parts"][:len(prior["parts"])] == prior["parts"]
        assert all(part["estimated_writes"] <= 120 for part in after["parts"][len(prior["parts"]):])
        with closing(sqlite3.connect(":memory:")) as db:
            catchup.load_role(reconciled / role, after, db)
            assert db.execute("SELECT count(*) FROM _ssi_restore_parts").fetchone() == (info["part_count"],)
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            if role == "dashboard":
                assert db.execute("SELECT records_json, daily_json FROM sleeve_realized_pages").fetchone() == (updated_page, blob)
                assert db.execute("SELECT count(*) FROM fl_revisions").fetchone() == (0,)
                assert db.execute("SELECT value_decimal FROM portfolio_account_values").fetchone() == ("10",)
            else:
                assert db.execute("SELECT id FROM fl_revisions ORDER BY id").fetchall() == [
                    ("rev-001",), ("rev-002",), ("rev-004",),
                ]
                assert db.execute("SELECT published_revision FROM fl_letters").fetchone() == ("rev-004",)
                assert db.execute("SELECT value FROM fl_settings WHERE key='reader_epoch'").fetchone() == expected_epoch
                db.execute("UPDATE fl_letters SET published_revision=NULL WHERE id='letter'")
                assert db.execute("SELECT value FROM fl_settings WHERE key='reader_epoch'").fetchone() != expected_epoch
