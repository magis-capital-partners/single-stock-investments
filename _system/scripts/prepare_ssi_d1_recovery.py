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
    order_by = "rowid"
    if metadata[0]:
        pk = sorted(
            (row[5], row[1]) for row in db.execute(f"PRAGMA table_info({identifier(table)})") if row[5]
        )
        order_by = ", ".join(identifier(name) for _, name in pk)
    return db.execute(f"SELECT * FROM {identifier(table)} ORDER BY {order_by}")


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


def row_sql(table: str, row: tuple) -> tuple[list[str], int]:
    values = [literal(value) for value in row]
    prefix = f"INSERT INTO {identifier(table)} VALUES ("
    sql = prefix + ", ".join(values) + ");"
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
    sql = prefix + ", ".join(values) + ");"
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
        rows = ordered_rows(db, table)
        self_references = any(row[2] == table for row in db.execute(f"PRAGMA foreign_key_list({identifier(table)})"))
        dependent_rows: list[str] = []
        dependent_cost = 0
        for row in rows:
            statements, scratch_writes = row_sql(table, row)
            if self_references:
                dependent_rows.extend(statements)
                dependent_cost += cost + scratch_writes
            else:
                files.add(statements, cost + scratch_writes)
        if dependent_rows:
            # A revision chain can have deferred FK references. Keep the
            # table in one transaction and let the local restore verify it.
            files.add(dependent_rows, dependent_cost)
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
        db.execute("PRAGMA foreign_keys = ON")
        for part in parts:
            with (output / part["file"]).open(encoding="utf-8", newline="") as handle:
                db.executescript("BEGIN;\n" + handle.read() + "\nCOMMIT;")
        verify_integrity(db)
        if schema_objects(source).items() - schema_objects(db).items():
            raise RecoveryError("The local restore differs from the retained schema.")
        for table in tables | {"sqlite_sequence"}:
            if any(before != after for before, after in zip_longest(ordered_rows(source, table), ordered_rows(db, table))):
                raise RecoveryError(f"The local restore differs from retained data in {table}.")


def prepare(source: Path, output: Path, limit: int) -> dict:
    if source.is_relative_to(ROOT) or output.is_relative_to(ROOT):
        raise RecoveryError("Use a private directory outside the repository for SQL exports and restore files.")
    if not source.is_file():
        raise RecoveryError("The SQL export does not exist.")
    output.mkdir(mode=0o700)
    with TemporaryDirectory(prefix=".work-", dir=output) as scratch:
        with closing(sqlite3.connect(Path(scratch) / "source.sqlite")) as db:
            load_export(db, source)
            db.execute("PRAGMA foreign_keys = ON")
            migrations = migrate(db, sorted(MIGRATIONS.glob("*.sql")))
            verify_integrity(db)
            tables = {name for kind, name, _ in schema_objects(db) if kind == "table"}
            before = table_inventory(db, tables)
            book = latest_book(db)
            now = datetime.now(timezone.utc)
            with db:
                run_retention(LocalD1(db), today=now.date().isoformat(), now=now.strftime("%Y-%m-%dT%H:%M:%SZ"), force=True)
            if latest_book(db) != book:
                raise RecoveryError("Retention changed the latest complete IBKR book.")
            verify_integrity(db)
            after = table_inventory(db, tables)
            db.execute("VACUUM")
            source_bytes = db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
            report = {
                "version": 1, "prepared_at_utc": now.isoformat(), "migrations": migrations,
                "book": book, "before": before, "retained": after, "compacted_bytes": source_bytes,
            }
            if source_bytes >= TARGET_BYTES:
                (output / "inventory.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                raise RecoveryError(f"The compacted copy is {source_bytes:,} bytes. Review inventory.json before loading D1.")
            parts = export_restore(db, output, limit)
            restored = Path(scratch) / "restored.sqlite"
            verify_restore(output, parts, db, tables, restored)
        verified_bytes = restored.stat().st_size
        if verified_bytes >= TARGET_BYTES:
            raise RecoveryError(f"The verified restore is {verified_bytes:,} bytes, over the recovery target.")
    report.update({"restored_bytes": verified_bytes, "parts": parts})
    (output / "manifest.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Local SQL file from the trusted SSI D1 export")
    parser.add_argument("--output", type=Path, required=True, help="New directory within a private location")
    parser.add_argument("--max-writes-per-file", type=int, default=20_000)
    args = parser.parse_args(argv)
    if not 100 <= args.max_writes_per_file < 70_000:
        parser.error("--max-writes-per-file must be at least 100 and below the 70,000-row account guard")
    try:
        report = prepare(args.source.resolve(), args.output.resolve(), args.max_writes_per_file)
    except RecoveryError as error:
        print(f"D1 preparation stopped. {error}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError) as error:
        # SQLite errors from malformed exports can quote private row data.
        print(f"D1 preparation stopped ({type(error).__name__}). Check the private export and output path.", file=sys.stderr)
        return 1
    print(f"Validated {len(report['parts'])} import files. Restored size {report['restored_bytes']:,} bytes.")
    print(f"Latest complete IBKR session {report['book']['session_date']}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
