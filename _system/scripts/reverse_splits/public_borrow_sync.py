"""Replay missing, checksum-verified public borrow files within the shared D1 reservation."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import profit_borrow as borrow

# Leave room under the workflow's 40,000-write reservation. Count the table
# plus every index for every insert, even if a prior partial import exists.
MAX_WRITES = 32_000
# The newest file alone costs about 12,600 (2,513 symbols, five writes each).
MIN_WRITES = 16_000
# The dashboard's daily import reserves three writes for each of its ~12,800
# statements, and retention reserves 5,000. On 2026-12-23 two archive replays
# spent 56,000 rows first, and the complete import had to be deferred.
SEED_CLAIM = 45_000
ARCHIVE = Path("_system/data/reverse_splits/borrow_monitor/daily")
HEX = re.compile(r"[0-9a-f]{64}")


def stamp(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate(source, rows, day, now):
    as_of = source["as_of"]
    identity = borrow.digest(("ibkr_public_ftp|" + as_of).encode())
    if (source["source"] != "ibkr_public_ftp" or source["source_url"] != borrow.URL
            or source["id"] != identity or source["checksum_verified"] != 1
            or as_of[:10] != day or not HEX.fullmatch(source["source_sha256"])
            or stamp(datetime.fromisoformat(as_of.replace("Z", "+00:00"))) != as_of
            or as_of > stamp(now + timedelta(minutes=5))
            or not 0 < len(rows) <= source["source_rows"]):
        raise ValueError(f"Invalid public borrow receipt {as_of}")
    symbols = set()
    for row in rows:
        if (row["source_id"] != identity or row["as_of"] != as_of
                or row["quality"] != "public_indication" or row.get("locate_approved")
                or not row["symbol"] or row["symbol"] in symbols):
            raise ValueError(f"Invalid public borrow observation {as_of}")
        symbols.add(row["symbol"])


def check_receipt(source, receipt):
    if not receipt or any(source[k] != receipt[k] for k in
                          ("id", "as_of", "checksum_verified", "source_sha256", "source_rows")):
        raise ValueError(f"Missing or conflicting public borrow receipt {source['as_of']}")


def allowance(query, now, room):
    """Writes this replay may use, holding back today's unfinished dashboard import."""
    row, = query("SELECT MAX(imported_at) AS at FROM pipeline_runs WHERE status='complete'")
    seeded = (row["at"] or "") >= now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    return min(MAX_WRITES, room - (0 if seeded else SEED_CLAIM))


def plan(directory, query, now, limit=MAX_WRITES):
    cutoff = stamp(now - timedelta(days=90))
    recent = stamp(now - timedelta(days=2))
    # A source marker is the final statement of each import. Also audit
    # recent counts to repair any incomplete write found by read-back.
    markers = query("SELECT id, as_of, checksum_verified, source_sha256, source_rows, "
                    f"CASE WHEN as_of >= '{recent}' THEN "
                    "(SELECT count(*) FROM short_borrow_observations WHERE source_id=s.id) END AS n "
                    "FROM short_borrow_sources s WHERE source='ibkr_public_ftp' "
                    f"AND as_of >= '{cutoff}' ORDER BY as_of DESC")
    known = {m["id"]: m for m in markers}
    latest = markers[0]["as_of"] if markers else ""
    missing = {}
    for path in sorted(directory.glob("????-??-??.json")):
        if path.stem < cutoff[:10]:
            continue
        for snap in json.loads(path.read_text(encoding="utf-8"))["snapshots"]:
            source = snap["source"]
            if source["as_of"] < cutoff or source["source"] != "ibkr_public_ftp":
                continue
            if source["checksum_verified"] != 1:
                print("::warning::Skipping unverified public file " + path.stem)
                continue
            validate(source, snap["rows"], path.stem, now)
            key = source["id"]
            if key in known:
                check_receipt(source, known[key])
                count = known[key]["n"]
                if count is None or count == len(snap["rows"]):
                    continue
                if count > len(snap["rows"]):
                    raise ValueError("Remote observations exceed the archived file")
            if key in missing:
                raise ValueError("Duplicate archived vintage")
            missing[key] = snap

    # Publish the newest first, then unfinished files near the UTC rollover,
    # then the oldest outstanding files before they age out of hot storage.
    dates = sorted(missing, key=lambda key: missing[key]["source"]["as_of"])
    order = dates[-1:] + sorted(dates[:-1], key=lambda k: missing[k]["source"]["as_of"] < recent)
    sources, rows = {}, {}
    writes = 0
    for key in order:
        source, observations = missing[key]["source"], missing[key]["rows"]
        current = key == order[0] and source["as_of"] > latest
        cost = 3 + len(observations) * (5 if current else 3)
        if writes + cost > limit:
            if current:
                raise ValueError("Newest public file exceeds the synchronization budget")
            continue
        writes += cost
        sources[key] = source
        rows.update({(key, r["symbol"]): r for r in observations})

    # Keep at most one indexed deletion per run. Never remove the only
    # available vintage. A subsequent run can prune when the batch is full.
    prune = None
    if known or sources:
        old = query("SELECT id, (SELECT COUNT(*) FROM short_borrow_observations "
                    "WHERE source_id=s.id) AS n FROM short_borrow_sources s "
                    f"WHERE source='ibkr_public_ftp' AND as_of < '{cutoff}' ORDER BY as_of LIMIT 1")
        if old and HEX.fullmatch(old[0]["id"]) and writes + 3 * (old[0]["n"] + 1) <= limit:
            prune = old[0]["id"]
            writes += 3 * (old[0]["n"] + 1)
    print(f"{len(sources)} public files selected, {len(missing)-len(sources)} deferred, "
          f"{writes} indexed writes reserved")
    return sources, rows, latest, prune


def sync(directory, path, query, execute, now, limit=MAX_WRITES):
    if limit < MIN_WRITES:
        print("::warning::Public borrow replay waits for the dashboard import or the next UTC budget. "
              "The dated archive is preserved.")
        return
    sources, rows, latest, prune = plan(directory, query, now, limit)
    if not sources and not prune:
        return
    borrow.write_sql(sources, rows, path, current_after=latest)
    if prune:
        with path.open("a", encoding="utf-8") as out:
            out.write(f"\nDELETE FROM short_borrow_observations WHERE source_id='{prune}';\n")
            out.write(f"DELETE FROM short_borrow_sources WHERE id='{prune}' "
                      f"AND NOT EXISTS (SELECT 1 FROM short_borrow_observations WHERE source_id='{prune}');\n")
    execute(path)
    for key, source in sources.items():
        stored = query("SELECT id, as_of, checksum_verified, source_sha256, source_rows, "
                       "(SELECT COUNT(*) FROM short_borrow_observations WHERE source_id=s.id) AS n "
                       f"FROM short_borrow_sources s WHERE id='{key}'")
        check_receipt(source, stored[0] if stored else None)
        if stored[0]["n"] != sum(1 for k, _ in rows if k == key):
            raise ValueError(f"Incomplete public borrow observations {source['as_of']}")
        print(f"Verified public borrow {source['as_of']} with {stored[0]['n']} observations")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wrangler")
    parser.add_argument("database")
    parser.add_argument("--room", type=int, required=True,
                        help="rows left today under the shared write threshold")
    args = parser.parse_args()
    base = Path("_system/data/reverse_splits/local/borrow_monitor")
    command = [args.wrangler, "d1", "execute", args.database, "--remote", "--yes",
               "--config", str(base / "wrangler.json")]

    def query(sql):
        result = subprocess.run(command + ["--json", "--command", sql],
                                check=True, stdout=subprocess.PIPE, text=True)
        response, = json.loads(result.stdout)
        if response.get("success") is not True:
            raise RuntimeError("D1 public receipt query failed")
        return response["results"]

    def execute(path):
        subprocess.run(command + ["--file", str(path)], check=True)

    if not query("SELECT name FROM sqlite_master WHERE name='short_borrow_sources'"):
        schema = base / "schema.sql"
        schema.write_text(borrow.SCHEMA, encoding="utf-8")
        execute(schema)
    now = datetime.now(timezone.utc)
    sync(ARCHIVE, base / "d1.sql", query, execute, now, allowance(query, now, args.room))


if __name__ == "__main__":
    main()
