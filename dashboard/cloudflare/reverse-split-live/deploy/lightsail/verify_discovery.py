"""Report first-poll evidence for the collector version the updater started."""

import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path


def timestamp(value):
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return 0


def verify_discovery(db, commit, restarted_at, now):
    def state(key):
        row = db.execute("SELECT value FROM rs_state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    runtime = state("shadow_runtime") or {}
    start = timestamp(restarted_at)
    heartbeat = timestamp(runtime.get("heartbeat_at"))
    collector_verified = (
        runtime.get("pipeline_commit") == commit
        and runtime.get("status") == "running"
        and start > 0
        and start <= heartbeat <= timestamp(now)
        and timestamp(now) - heartbeat <= 180
    )
    sources = {}
    for key in (
        "split_discovery:nasdaq_eca", "split_discovery:nyse_corporate_actions",
        "split_newsroom:OPNW", "split_newsroom:YMAT",
        "split_newsroom:MDXH", "split_newsroom:CETX", "split_newsroom:CIGL",
    ):
        record = state(key) or {}
        if not start <= timestamp(record.get("checked_at")) <= timestamp(now):
            sources[key.split(":")[-1]] = "awaiting_post_restart_poll"
        else:
            sources[key.split(":")[-1]] = record.get("status", "unknown")
    return {
        "event": "rs_discovery_rollout",
        "expected_commit": commit,
        "observed_commit": runtime.get("pipeline_commit"),
        "collector_verified": collector_verified,
        "automatic_terms_policy": state("split_terms_approval_policy") if collector_verified else None,
        "sources": sources,
    }


if __name__ == "__main__":
    database, revision, started, at = sys.argv[1:]
    with sqlite3.connect(Path(database).as_uri() + "?mode=ro", uri=True, timeout=3) as connection:
        connection.execute("BEGIN")
        print(json.dumps(verify_discovery(connection, revision, started, at), separators=(",", ":")))
