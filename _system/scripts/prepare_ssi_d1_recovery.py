#!/usr/bin/env python3
"""Prepare and verify a private SSI D1 restore from a trusted Wrangler SQL export.

This program runs SQLite locally. The numbered SQL files are a staged import
plan for a separate D1 database. The original export is opened read-only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import sys
from collections.abc import Iterable, Iterator
from contextlib import closing
from datetime import datetime, timezone
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))
from _system.scripts.prune_cloudflare_d1 import run_retention, table_names  # noqa: E402

MIGRATIONS = ROOT / "dashboard" / "cloudflare" / "migrations"
TARGET_BYTES = 250_000_000
SQL_LIMIT = 100_000
PART_BYTES = 24_000_000
IMPORT_MARKER = "_ssi_restore_parts"
LARGE_VALUE = "_ssi_restore_value"
PROVIDER_OBJECTS = {"_cf_KV", "sqlite_sequence"}


class RecoveryError(RuntimeError):
    """An error whose message can be shared without disclosing source rows."""


def identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def dump_statements(dump: Path) -> Iterator[str]:
    pending: list[str] = []
    with dump.open(encoding="utf-8-sig", newline="") as handle:
        for line in handle:
            if not pending and (not line.strip() or line.lstrip().startswith("--")):
                continue
            pending.append(line)
            if ";" not in line:
                continue
            sql = "".join(pending)
            if sqlite3.complete_statement(sql):
                pending.clear()
                yield sql
    if pending:
        raise RecoveryError("The SQL export ended in an incomplete statement.")


def load_export(db: sqlite3.Connection, dump: Path) -> None:
    # Use one local transaction and work with SQLite's FK checks after the
    # export has loaded. SQLite dumps can put children ahead of their parents.
    db.execute("PRAGMA foreign_keys = OFF")
    with db:
        db.execute("BEGIN")
        for sql in dump_statements(dump):
            normalized = sql.strip().upper()
            keyword = normalized.split(maxsplit=1)[0].rstrip(";")
            if keyword in {"BEGIN", "COMMIT", "END"} or normalized.startswith(("PRAGMA FOREIGN_KEYS", "PRAGMA DEFER_FOREIGN_KEYS")):
                continue
            db.execute(sql)


def schema_objects(db: sqlite3.Connection) -> dict[tuple[str, str, str], str]:
    return {
        (kind, name, table): sql
        for kind, name, table, sql in db.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name"
        )
        if name not in PROVIDER_OBJECTS and table not in PROVIDER_OBJECTS and not name.startswith("sqlite_")
    }


def migrate(db: sqlite3.Connection, migrations: list[Path]) -> list[str]:
    expected = [migration.name for migration in migrations]
    applied = [name for name, in db.execute("SELECT name FROM d1_migrations ORDER BY id")]
    if not applied or applied != expected[:len(applied)]:
        raise RecoveryError("The export's D1 migration history does not match the repository.")

    with closing(sqlite3.connect(":memory:")) as canonical:
        canonical.execute("PRAGMA foreign_keys = ON")
        for migration in migrations:
            canonical.executescript(migration.read_text(encoding="utf-8"))
        for migration in migrations[len(applied):]:
            db.executescript(migration.read_text(encoding="utf-8"))
            db.execute("INSERT INTO d1_migrations (name) VALUES (?)", (migration.name,))
        db.commit()

        actual = schema_objects(db)
        actual.pop(("table", "d1_migrations", "d1_migrations"))
        if actual.keys() != schema_objects(canonical).keys():
            raise RecoveryError("The exported application schema differs from the repository migrations.")
        for table in table_names(canonical) - PROVIDER_OBJECTS - {"sqlite_stat1", "sqlite_stat4"}:
            for pragma in ("table_xinfo", "foreign_key_list", "index_list"):
                sql = f"PRAGMA {pragma}({identifier(table)})"
                # D1 can emit indexes in a different order than SQLite creates
                # them. Compare their names, uniqueness and origin.
                start = 1 if pragma == "index_list" else 0
                if {row[start:] for row in db.execute(sql)} != {row[start:] for row in canonical.execute(sql)}:
                    raise RecoveryError(f"Schema mismatch for {table} ({pragma}).")
    return expected


def verify_integrity(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
        raise RecoveryError("The local database failed its SQLite integrity check.")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise RecoveryError("The local database contains orphaned foreign keys.")


class LocalD1:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def execute(self, sql: str) -> int:
        self.db.execute(sql)
        return self.db.execute("SELECT changes()").fetchone()[0]

    def rows(self, sql: str) -> list[dict]:
        cursor = self.db.execute(sql)
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor]

    def tables(self) -> set[str]:
        return table_names(self.db)


def table_inventory(db: sqlite3.Connection, tables: Iterable[str]) -> dict[str, dict[str, int]]:
    inventory = {}
    for table in sorted(tables):
        columns = [identifier(row[1]) for row in db.execute(f"PRAGMA table_info({identifier(table)})")]
        lengths = " + ".join(f"coalesce(length(CAST({column} AS BLOB)), 0)" for column in columns)
        count, bytes_approx = db.execute(
            f"SELECT count(*), coalesce(sum({lengths}), 0) FROM {identifier(table)}"
        ).fetchone()
        inventory[table] = {"rows": count, "value_bytes": bytes_approx}
    return inventory


def latest_book(db: sqlite3.Connection) -> dict:
    row = db.execute("""
        SELECT json_extract(completeness_json, '$.session_date'),
               (SELECT count(*) FROM portfolio_account_values v WHERE v.source_run_id = r.source_run_id),
               (SELECT count(*) FROM portfolio_positions p WHERE p.source_run_id = r.source_run_id),
               (SELECT count(*) FROM portfolio_allocation_projections a WHERE a.source_run_id = r.source_run_id)
        FROM portfolio_source_runs r
        WHERE source = 'ibkr' AND complete = 1 ORDER BY as_of DESC LIMIT 1
    """).fetchone()
    session = row[0] if row else None
    if not isinstance(session, str) or len(session) != 10 or not row[1]:
        raise RecoveryError("The source or restored database has no dated, complete IBKR book with account values.")
    if datetime.strptime(session, "%Y-%m-%d").date().isoformat() != session:
        raise RecoveryError("The latest complete IBKR book does not have a valid session date.")
    return dict(zip(("session_date", "account_value_rows", "position_rows", "allocation_projections"), row))


def table_order(db: sqlite3.Connection, tables: set[str]) -> list[str]:
    dependencies = {
        table: {row[2] for row in db.execute(f"PRAGMA foreign_key_list({identifier(table)})")} - {table}
        for table in tables
    }
    order: list[str] = []
    included: set[str] = set()
    while dependencies:
        ready = sorted(table for table, required in dependencies.items() if required <= included)
        if not ready:
            raise RecoveryError("The restore contains an unresolved foreign key dependency between tables.")
        for table in ready:
            del dependencies[table]
        included.update(ready)
        order.extend(ready)
    return order


def ordered_rows(db: sqlite3.Connection, table: str) -> sqlite3.Cursor:
    metadata = db.execute("SELECT wr FROM pragma_table_list WHERE schema = 'main' AND name = ?", (table,)).fetchone()
    if table == "sqlite_sequence":
        return db.execute("SELECT name, seq FROM sqlite_sequence ORDER BY name")
    order_by = "id" if table == "fl_revisions" else "rowid"
    if metadata[0]:
        pk = sorted(
            (row[5], row[1]) for row in db.execute(f"PRAGMA table_info({identifier(table)})") if row[5]
        )
        order_by = ", ".join(identifier(name) for _, name in pk)
    return db.execute(f"SELECT * FROM {identifier(table)} ORDER BY {order_by}")



def import_rows(db: sqlite3.Connection, table: str) -> sqlite3.Cursor:
    if table != "fl_revisions":
        return ordered_rows(db, table)
    # Revision parents must already exist when each file commits. The table
    # can be larger than one D1 import part.
    return db.execute("""
        WITH RECURSIVE revision_tree(id, depth) AS (
            SELECT id, 0 FROM fl_revisions WHERE previous_revision IS NULL
            UNION ALL
            SELECT child.id, parent.depth + 1 FROM fl_revisions child
            JOIN revision_tree parent ON parent.id = child.previous_revision
        )
        SELECT r.* FROM fl_revisions r JOIN revision_tree t ON t.id = r.id
        ORDER BY t.depth, r.id
    """)


def literal(value: None | int | float | str | bytes) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bytes):
        return f"X'{value.hex()}'"
    if isinstance(value, str):
        if "\x00" in value:
            return f"CAST({literal(value.encode('utf-8'))} AS TEXT)"
        return "'" + value.replace("'", "''") + "'"
    if isinstance(value, float) and math.isinf(value):
        return "-9e999" if value < 0 else "9e999"
    return repr(value)


def row_sql(table: str, row: tuple, *, on_conflict: str = "") -> tuple[list[str], int]:
    values = [literal(value) for value in row]
    prefix = f"INSERT INTO {identifier(table)} VALUES ("
    sql = prefix + ", ".join(values) + ")" + on_conflict + ";"
    if len(sql.encode("utf-8")) <= SQL_LIMIT:
        return [sql], 0

    # Some realized-history pages contain over 100 KB of JSON. Store chunks
    # of those values as bytes, assemble the original value in SQLite, then
    # delete the scratch rows in the same import transaction.
    statements = []
    for index, value in enumerate(row):
        if len(values[index].encode("utf-8")) <= 1_000:
            continue
        raw = value.encode("utf-8") if isinstance(value, str) else value
        chunks = [literal(raw[offset:offset + 32_000]) for offset in range(0, len(raw), 32_000)]
        statements.append(f"INSERT INTO {LARGE_VALUE} VALUES ({index}, {chunks[0]});")
        statements.extend(
            f"UPDATE {LARGE_VALUE} SET value = CAST(value || {chunk} AS BLOB) WHERE id = {index};"
            for chunk in chunks[1:]
        )
        lookup = f"(SELECT value FROM {LARGE_VALUE} WHERE id = {index})"
        values[index] = f"CAST({lookup} AS TEXT)" if isinstance(value, str) else lookup
    sql = prefix + ", ".join(values) + ")" + on_conflict + ";"
    if len(sql.encode("utf-8")) > SQL_LIMIT or not statements:
        raise RecoveryError(f"The restore cannot represent an oversized row in {table}.")
    # A DELETE can affect one scratch row per source column.
    return statements + [sql, f"DELETE FROM {LARGE_VALUE};"], len(statements) + len(row)


class RestoreFiles:
    def __init__(self, output: Path, write_limit: int):
        self.output = output
        self.write_limit = write_limit
        self.parts: list[dict] = []
        self.statements: list[str] = []
        self.bytes = 0
        self.writes = 0

    def add(self, statements: list[str], writes: int) -> None:
        size = sum(len(statement.encode("utf-8")) + 1 for statement in statements)
        if writes > self.write_limit or size > PART_BYTES:
            raise RecoveryError("A restore unit exceeded the per-file budget. Review its size before import.")
        if self.statements and (self.writes + writes > self.write_limit or self.bytes + size > PART_BYTES):
            self.flush()
        self.statements.extend(statements)
        self.bytes += size
        self.writes += writes

    def flush(self) -> None:
        number = len(self.parts) + 1
        path = self.output / f"{number:03d}.sql"
        marker = f"INSERT INTO {IMPORT_MARKER} VALUES ({number});"
        body = "\n".join(["PRAGMA defer_foreign_keys = ON;", *self.statements, marker, ""]).encode("utf-8")
        with path.open("xb") as handle:
            handle.write(body)
        self.parts.append({
            "file": path.name, "bytes": len(body), "estimated_writes": self.writes + 1,
            "sha256": hashlib.sha256(body).hexdigest(),
        })
        self.statements.clear()
        self.bytes = 0
        self.writes = 0


def export_restore(db: sqlite3.Connection, output: Path, limit: int) -> list[dict]:
    objects = schema_objects(db)
    tables = {name for kind, name, _ in objects if kind == "table"}
    files = RestoreFiles(output, limit - 1)
    files.add([
        f"CREATE TABLE {IMPORT_MARKER} (part INTEGER PRIMARY KEY);",
        f"CREATE TABLE {LARGE_VALUE} (id INTEGER PRIMARY KEY, value BLOB NOT NULL);",
    ], 2)
    for kind in ("table", "index"):
        for (object_type, _, _), sql in objects.items():
            if object_type == kind:
                files.add([sql + ";"], 1)
    files.flush()
    for table in table_order(db, tables):
        cost = 1 + len(db.execute(f"PRAGMA index_list({identifier(table)})").fetchall())
        for row in import_rows(db, table):
            statements, scratch_writes = row_sql(table, row)
            files.add(statements, cost + scratch_writes)
    if files.statements:
        files.flush()
    if "sqlite_sequence" in table_names(db):
        sequences = db.execute("SELECT name, seq FROM sqlite_sequence ORDER BY name").fetchall()
        files.add(["DELETE FROM sqlite_sequence;"], len(sequences))
        for name, sequence in sequences:
            files.add([f"INSERT INTO sqlite_sequence VALUES ({literal(name)}, {literal(sequence)});"], 1)
    for (kind, _, _), sql in objects.items():
        if kind in {"view", "trigger"}:
            files.add([sql + ";"], 1)
    files.add([f"DROP TABLE {LARGE_VALUE};"], 1)
    files.flush()
    return files.parts


def verify_restore(output: Path, parts: list[dict], source: sqlite3.Connection, tables: set[str], target: Path) -> None:
    with closing(sqlite3.connect(target)) as db:
        db.execute("PRAGMA temp_store = MEMORY")
        db.execute("PRAGMA foreign_keys = ON")
        for part in parts:
            with (output / part["file"]).open(encoding="utf-8", newline="") as handle:
                db.executescript("BEGIN;\n" + handle.read() + "\nCOMMIT;")
        verify_integrity(db)
        if schema_objects(source).items() - schema_objects(db).items():
            raise RecoveryError("The local restore differs from the retained schema.")
        compare_rows(source, db, tables | {"sqlite_sequence"})



def compare_rows(source: sqlite3.Connection, restored: sqlite3.Connection, tables: set[str]) -> None:
    for table in tables:
        existing = ordered_rows(source, table)
        reloaded = ordered_rows(restored, table)
        if any(before != after for before, after in zip_longest(existing, reloaded)):
            raise RecoveryError(f"The local restore differs from retained data in {table}.")


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def app_tables(db: sqlite3.Connection) -> set[str]:
    return {name for kind, name, _ in schema_objects(db) if kind == "table"}


def copy_fund_letters(source: sqlite3.Connection, target: sqlite3.Connection, tables: set[str]) -> list[str]:
    migrations = sorted(MIGRATIONS.glob("*_fund_letter*.sql"))
    if not migrations or not tables:
        raise RecoveryError("The source or repository has no Fund Letters schema.")
    target.execute("PRAGMA foreign_keys = ON")
    target.execute(schema_objects(source)[("table", "d1_migrations", "d1_migrations")])
    for migration in migrations:
        target.executescript(migration.read_text(encoding="utf-8"))
    source_objects = {key for key in schema_objects(source) if key[2] in tables or key[1].startswith("fl_")}
    target_objects = set(schema_objects(target)) - {("table", "d1_migrations", "d1_migrations")}
    if source_objects != target_objects:
        raise RecoveryError("The dedicated Fund Letters migrations do not cover the captured schema.")

    names = [migration.name for migration in migrations]
    placeholders = ", ".join("?" for _ in names)
    with target:
        target.executemany(
            "INSERT INTO d1_migrations (id, name, applied_at) VALUES (?, ?, ?)",
            source.execute(f"SELECT id, name, applied_at FROM d1_migrations WHERE name IN ({placeholders}) ORDER BY id", names),
        )
        # Only the new, empty destination has the migration's bootstrap key.
        # Import the saved settings last so inserts cannot rotate its epoch.
        target.execute("DELETE FROM fl_settings WHERE key='reader_epoch'")
        ordered = table_order(source, tables)
        ordered.remove("fl_settings")
        for table in [*ordered, "fl_settings"]:
            columns = source.execute(f"PRAGMA table_info({identifier(table)})").fetchall()
            values = ", ".join("?" for _ in columns)
            target.executemany(f"INSERT INTO {identifier(table)} VALUES ({values})", import_rows(source, table))

    verify_integrity(target)
    compare_rows(source, target, tables)
    return names


def package_restore(db: sqlite3.Connection, output: Path, verify_target: Path, report: dict, limit: int) -> dict:
    tables = app_tables(db)
    verify_integrity(db)
    db.execute("VACUUM")
    page_count = db.execute("PRAGMA page_count").fetchone()[0]
    page_size = db.execute("PRAGMA page_size").fetchone()[0]
    report.update({"retained": table_inventory(db, tables), "compacted_bytes": page_count * page_size})
    if report["compacted_bytes"] >= TARGET_BYTES:
        write_json(output / "inventory.json", report)
        raise RecoveryError(f"The compacted copy is {report['compacted_bytes']:,} bytes. Review inventory.json before loading D1.")
    parts = export_restore(db, output, limit)
    verify_restore(output, parts, db, tables, verify_target)
    verified_bytes = verify_target.stat().st_size
    if verified_bytes >= TARGET_BYTES:
        write_json(output / "inventory.json", report)
        raise RecoveryError(f"The verified restore is {verified_bytes:,} bytes, over the recovery target.")
    report.update({"restored_bytes": verified_bytes, "parts": parts})
    write_json(output / "manifest.json", report)
    return report


def prepare(source: Path, output: Path, limit: int, *, split_fund_letters: bool = False) -> dict:
    if source.is_relative_to(ROOT) or output.is_relative_to(ROOT):
        raise RecoveryError("Use a private directory outside the repository for SQL exports and restore files.")
    if not source.is_file():
        raise RecoveryError("The SQL export does not exist.")
    output.mkdir(mode=0o700)
    with TemporaryDirectory(prefix=".work-", dir=output) as scratch_path:
        scratch = Path(scratch_path)
        with closing(sqlite3.connect(scratch / "source.sqlite")) as db:
            db.execute("PRAGMA temp_store = MEMORY")
            load_export(db, source)
            db.execute("PRAGMA foreign_keys = ON")
            migrations = migrate(db, sorted(MIGRATIONS.glob("*.sql")))
            verify_integrity(db)
            tables = app_tables(db)
            before = table_inventory(db, tables)
            book = latest_book(db)
            now = datetime.now(timezone.utc)
            with db:
                run_retention(LocalD1(db), today=now.date().isoformat(), now=now.strftime("%Y-%m-%dT%H:%M:%SZ"), force=True)
            if latest_book(db) != book:
                raise RecoveryError("Retention changed the latest complete IBKR book.")
            report = {
                "version": 1, "prepared_at_utc": now.isoformat(), "migrations": migrations,
                "book": book, "before": before,
            }
            if not split_fund_letters:
                return package_restore(db, output, scratch / "restored.sqlite", report, limit)

            if db.execute("SELECT 1 FROM fl_settings WHERE key='dedicated_database_required'").fetchone():
                raise RecoveryError("Use the combined source for the Fund Letters split.")
            letter_tables = {table for table in tables if table.startswith("fl_")}
            letters_dir = output / "fund-letters"
            dashboard_dir = output / "dashboard"
            letters_dir.mkdir(mode=0o700)
            dashboard_dir.mkdir(mode=0o700)
            with closing(sqlite3.connect(scratch / "letters.sqlite")) as letters:
                letters.execute("PRAGMA temp_store = MEMORY")
                letter_migrations = copy_fund_letters(db, letters, letter_tables)
                letter_report = {
                    "version": 1, "prepared_at_utc": now.isoformat(), "migrations": letter_migrations,
                    "before": {table: before[table] for table in sorted(letter_tables)},
                }
                letter_bundle = package_restore(letters, letters_dir, scratch / "letters-verified.sqlite", letter_report, limit)
            with db:
                for table in reversed(table_order(db, letter_tables)):
                    db.execute(f"DELETE FROM {identifier(table)}")
                db.execute("INSERT INTO fl_settings VALUES ('dedicated_database_required', '1')")
            dashboard_bundle = package_restore(db, dashboard_dir, scratch / "dashboard-verified.sqlite", report, limit)
            result = {
                "version": 1, "layout": "split-fund-letters", "book": book, "prepared_at_utc": now.isoformat(),
                "components": {
                    name: {"manifest": f"{name}/manifest.json", "restored_bytes": bundle["restored_bytes"],
                           "part_count": len(bundle["parts"])}
                    for name, bundle in (("dashboard", dashboard_bundle), ("fund-letters", letter_bundle))
                },
            }
            write_json(output / "manifest.json", result)
            return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Local SQL file from the trusted SSI D1 export")
    parser.add_argument("--output", type=Path, required=True, help="New directory within a private location")
    parser.add_argument("--max-writes-per-file", type=int, default=20_000)
    parser.add_argument("--split-fund-letters", action="store_true", help="Prepare independent dashboard and Fund Letters restores")
    args = parser.parse_args(argv)
    if not 100 <= args.max_writes_per_file < 70_000:
        parser.error("--max-writes-per-file must be at least 100 and below the 70,000-row account guard")
    try:
        report = prepare(
            args.source.resolve(), args.output.resolve(), args.max_writes_per_file,
            split_fund_letters=args.split_fund_letters,
        )
    except RecoveryError as error:
        print(f"D1 preparation stopped. {error}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError) as error:
        # SQLite errors from malformed exports can quote private row data.
        print(f"D1 preparation stopped ({type(error).__name__}). Check the private export and output path.", file=sys.stderr)
        return 1
    if args.split_fund_letters:
        for name, bundle in report["components"].items():
            print(f"{name}: validated {bundle['part_count']} files. Restored size {bundle['restored_bytes']:,} bytes.")
    else:
        print(f"Validated {len(report['parts'])} import files. Restored size {report['restored_bytes']:,} bytes.")
    print(f"Latest complete IBKR session {report['book']['session_date']}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
