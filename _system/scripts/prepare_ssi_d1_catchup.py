"""Prepare and locally verify indexed D1 catch-up SQL from two private split bundles."""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
from itertools import zip_longest
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from _system.scripts import prepare_ssi_d1_recovery as recovery

ROLES = ("dashboard", "fund-letters")
DEFAULT_WRITES_PER_PART = 4_999
ident = recovery.identifier


def read_manifest(folder: Path) -> dict:
    return json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))


def read_part(folder: Path, number: int, part: dict) -> str:
    filename = f"{number:03}.sql"
    if part["file"] != filename:
        raise recovery.RecoveryError("The private bundle has a gap in its part numbering.")
    data = (folder / filename).read_bytes()
    if len(data) != part["bytes"] or hashlib.sha256(data).hexdigest() != part["sha256"]:
        raise recovery.RecoveryError("A private restore part failed its checksum.")
    return data.decode("utf-8")


def apply_part(db: sqlite3.Connection, sql: str) -> None:
    try:
        db.executescript("BEGIN;\n" + sql + "\nCOMMIT;\n")
    except sqlite3.Error:
        db.rollback()
        raise


def load_role(folder: Path, manifest: dict, db: sqlite3.Connection) -> None:
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA temp_store = MEMORY")
    for number, part in enumerate(manifest["parts"], 1):
        apply_part(db, read_part(folder, number, part))


def wanted_tables(db: sqlite3.Connection) -> set[str]:
    return recovery.app_tables(db) - {recovery.IMPORT_MARKER}


def table_columns(db: sqlite3.Connection, table: str) -> tuple[list[str], list[str]]:
    columns = db.execute(f"PRAGMA table_xinfo({ident(table)})").fetchall()
    if any(row[6] for row in columns):
        raise recovery.RecoveryError(f"Catch-up requires writable columns in {table}.")
    keys = [ident(row[1]) for row in sorted(columns, key=lambda row: row[5]) if row[5]]
    return [ident(row[1]) for row in columns], keys


def null_keys(db: sqlite3.Connection, table: str, keys: list[str]) -> bool:
    predicate = " OR ".join(f"{key} IS NULL" for key in keys)
    return any(db.execute(f"SELECT 1 FROM {schema}.{table} WHERE {predicate} LIMIT 1").fetchone()
               for schema in ("main", "desired"))


def key_matches(keys: list[str]) -> str:
    return " AND ".join(f"a.{key} COLLATE BINARY IS b.{key}" for key in keys)


def upserts(db: sqlite3.Connection, table: str, columns: list[str], keys: list[str]) -> sqlite3.Cursor:
    differences = " OR ".join(
        f"typeof(a.{col}) != typeof(b.{col}) OR a.{col} COLLATE BINARY IS NOT b.{col}" for col in columns
    )
    order_by = ", ".join(f"b.{key}" for key in keys)
    return db.execute(f"""
        SELECT b.* FROM desired.{table} AS b
        LEFT JOIN main.{table} AS a ON {key_matches(keys)}
        WHERE a.{keys[0]} IS NULL OR {differences}
        ORDER BY {order_by}
    """)


def removals(db: sqlite3.Connection, table: str, keys: list[str]) -> sqlite3.Cursor:
    fields = ", ".join(f"a.{key}" for key in keys)
    return db.execute(f"""
        SELECT {fields} FROM main.{table} AS a
        WHERE NOT EXISTS (SELECT 1 FROM desired.{table} AS b WHERE {key_matches(keys)})
        ORDER BY {fields}
    """)


def assert_unchanged_without_key(db: sqlite3.Connection, table: str, columns: list[str]) -> None:
    # Compare values and multiplicities for any unchanged legacy tables that
    # lack a reliable row identity. Updating one requires a table-specific key.
    order_by = ", ".join(f"typeof({col}), {col} COLLATE BINARY" for col in columns)
    left, right = (db.execute(f"SELECT * FROM {schema}.{table} ORDER BY {order_by}") for schema in ("main", "desired"))
    for before, after in zip_longest(left, right):
        if before != after or (before and any(type(a) is not type(b) for a, b in zip(before, after))):
            raise recovery.RecoveryError(f"Changed rows in {table} have no stable primary key.")


def revision_order(db: sqlite3.Connection, rows, *, reverse: bool = False):
    known = {row[0]: row for row in rows}
    if not known:
        return []
    result = [known[row[0]] for row in recovery.import_rows(db, "fl_revisions") if row[0] in known]
    if len(result) != len(known):
        raise recovery.RecoveryError("A changed Fund Letters revision has no valid parent chain.")
    return reversed(result) if reverse else result


def sqlite_sequences(db: sqlite3.Connection, schema: str) -> dict[str, int]:
    exists = db.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE name='sqlite_sequence'").fetchone()
    return dict(db.execute(f"SELECT name, seq FROM {schema}.sqlite_sequence")) if exists else {}


def reconcile_role(baseline: Path, refreshed: Path, output: Path, scratch: Path, limit: int) -> dict:
    previous = read_manifest(baseline)
    next_manifest = read_manifest(refreshed)
    output.mkdir()
    with closing(sqlite3.connect(scratch / "baseline.sqlite")) as original, \
            closing(sqlite3.connect(scratch / "refreshed.sqlite")) as desired:
        load_role(baseline, previous, original)
        load_role(refreshed, next_manifest, desired)
        if recovery.schema_objects(original) != recovery.schema_objects(desired):
            raise recovery.RecoveryError("Apply any new schema migrations before generating a catch-up.")
        original.execute("ATTACH DATABASE ? AS desired", (str(scratch / "refreshed.sqlite"),))
        tables = recovery.table_order(original, wanted_tables(original))
        metadata = {table: table_columns(original, table) for table in tables}
        patched = recovery.RestoreFiles(output, limit - 1)
        patched.parts.extend(previous["parts"])
        changes = 0
        uses_scratch_values = False
        costs = {table: 1 + 2 * len(original.execute(f"PRAGMA index_list({ident(table)})").fetchall())
                 for table in tables}
        # Publishing, retracting or editing a fund can also rotate the reader
        # version. Budget this write and restore the captured version last.
        reader_tables = {"fl_letters", "fl_funds"} & set(tables)
        for table in reader_tables:
            costs[table] += 1
        reader_changed = False

        for table in tables:
            name = ident(table)
            columns, keys = metadata[table]
            if not keys or null_keys(original, name, keys):
                assert_unchanged_without_key(original, name, columns)
                continue
            replaced = [column for column in columns if column not in keys]
            assignment = ", ".join(f"{column}=excluded.{column}" for column in replaced)
            action = "DO UPDATE SET " + assignment if replaced else "DO NOTHING"
            conflict = f" ON CONFLICT ({', '.join(keys)}) {action}"
            updated = upserts(original, name, columns, keys)
            if table == "fl_revisions":
                updated = revision_order(desired, updated)
            for row in updated:
                sql, extra = recovery.row_sql(table, row, on_conflict=conflict)
                if extra and not uses_scratch_values:
                    patched.add([f"CREATE TABLE {recovery.LARGE_VALUE} (id INTEGER PRIMARY KEY, value BLOB NOT NULL);"], 1)
                    uses_scratch_values = True
                patched.add(sql, costs[table] + extra)
                reader_changed |= table in reader_tables
                changes += 1

        for table in reversed(tables):
            name = ident(table)
            _, keys = metadata[table]
            if not keys or null_keys(original, name, keys):
                continue
            removed = removals(original, name, keys)
            if table == "fl_revisions":
                removed = revision_order(original, removed, reverse=True)
            for key in removed:
                where = " AND ".join(f"{col} COLLATE BINARY IS {recovery.literal(value)}"
                                     for col, value in zip(keys, key))
                patched.add([f"DELETE FROM {name} WHERE {where};"], costs[table])
                reader_changed |= table in reader_tables
                changes += 1

        if reader_changed and "fl_settings" in tables:
            epoch = desired.execute("SELECT value FROM fl_settings WHERE key='reader_epoch'").fetchone()
            if epoch:
                patched.add([f"UPDATE fl_settings SET value={recovery.literal(epoch[0])} WHERE key='reader_epoch';"], 1)

        before_sequences = sqlite_sequences(original, "main")
        after_sequences = sqlite_sequences(original, "desired")
        for name in sorted(before_sequences.keys() | after_sequences.keys()):
            if before_sequences.get(name) != after_sequences.get(name):
                key = recovery.literal(name)
                sql = [f"DELETE FROM sqlite_sequence WHERE name={key};"]
                if name in after_sequences:
                    sql.append(f"INSERT INTO sqlite_sequence VALUES ({key}, {after_sequences[name]});")
                patched.add(sql, len(sql))

        if uses_scratch_values:
            patched.add([f"DROP TABLE {recovery.LARGE_VALUE};"], 1)
        if patched.statements:
            patched.flush()
        prior_count = len(previous["parts"])
        new_parts = patched.parts[prior_count:]
        for number, part in enumerate(new_parts, prior_count + 1):
            apply_part(original, read_part(output, number, part))
        recovery.verify_integrity(original)
        for table in tables:
            name = ident(table)
            columns, keys = metadata[table]
            if not keys or null_keys(original, name, keys):
                assert_unchanged_without_key(original, name, columns)
            elif upserts(original, name, columns, keys).fetchone() or removals(original, name, keys).fetchone():
                raise recovery.RecoveryError(f"The verified catch-up differs from refreshed data in {table}.")
        if sqlite_sequences(original, "main") != after_sequences:
            raise recovery.RecoveryError("The verified catch-up differs in its generated ID sequences.")

        for part in previous["parts"]:
            filename = part["file"]
            (output / filename).hardlink_to(baseline / filename)
        manifest = {
            **next_manifest,
            "parts": patched.parts,
            "retained": recovery.table_inventory(original, tables),
            "restored_bytes": (scratch / "baseline.sqlite").stat().st_size,
        }
        if manifest["restored_bytes"] >= recovery.TARGET_BYTES:
            raise recovery.RecoveryError("The reconciled database exceeds its staging size target.")
        recovery.write_json(output / "manifest.json", manifest)
        return {
            "manifest": f"{output.name}/manifest.json",
            "restored_bytes": manifest["restored_bytes"],
            "part_count": len(patched.parts),
            "new_parts": len(new_parts),
            "changed_rows": changes,
            "estimated_writes": sum(part["estimated_writes"] for part in new_parts),
        }


def prepare(baseline: Path, refreshed: Path, output: Path, limit: int = DEFAULT_WRITES_PER_PART) -> dict:
    if any(path.is_relative_to(recovery.ROOT) for path in (baseline, refreshed, output)):
        raise recovery.RecoveryError("Keep the private catch-up bundles outside the repository.")
    inputs = [read_manifest(path) for path in (baseline, refreshed)]
    if any(item.get("layout") != "split-fund-letters" for item in inputs):
        raise recovery.RecoveryError("Catch-up requires two prepared split bundles.")
    output.mkdir(mode=0o700)
    roles = {}
    for role in ROLES:
        with TemporaryDirectory(prefix=".catchup-", dir=output) as folder:
            scratch = Path(folder).resolve()
            if scratch.parent != output.resolve():
                raise recovery.RecoveryError("The catch-up scratch path escaped its protected folder.")
            roles[role] = reconcile_role(baseline / role, refreshed / role, output / role, scratch, limit)
    report = {"version": 1, "layout": "split-fund-letters", "book": inputs[1]["book"], "components": roles}
    recovery.write_json(output / "manifest.json", report)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--refreshed", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        report = prepare(args.baseline.resolve(), args.refreshed.resolve(), args.output.resolve())
    except recovery.RecoveryError as error:
        parser.exit(1, f"{error}\n")
    except (OSError, sqlite3.Error, ValueError, KeyError) as error:
        parser.exit(1, f"Catch-up preparation failed ({type(error).__name__}); keep the previous bundle.\n")
    print(json.dumps(report["components"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
