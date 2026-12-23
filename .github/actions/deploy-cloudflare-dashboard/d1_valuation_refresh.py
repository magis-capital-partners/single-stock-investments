"""Refresh just the published valuation rows if the full seed cannot fit today.

Run only after Pages is canonical. Keep the full seed deferred and invalidate
its skip receipt so a later full import (including a revert) reconciles all
tables. Never create securities or change evidence, models or owner books.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote as escape

import d1_budget

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "_system" / "scripts"))
import export_dashboard_d1_seed as seed  # noqa: E402
import verify_dashboard_production as production  # noqa: E402

# One deletion and insertion per index affected by an UPDATE, in addition
# to the deploy's usual three writes per statement.
INDEXES = (
    {"method_profile", "decision_status"},
    {"model_level", "decision_status"},
    {"decision_status", "critical_gap_count"},
    {"valuation_tier", "model_level"},
)


def read_rows(db):
    rows = {}
    while True:
        sql = ("SELECT * FROM valuation_current WHERE ticker > "
               + seed.quote(max(rows, default="")) + " ORDER BY ticker LIMIT 125")
        result = production.cloudflare("d1/database/" + escape(db, safe="") + "/query", {"sql": sql})[0]
        if not result.get("success"):
            raise RuntimeError("Cannot read production valuations")
        batch = result["results"]
        rows.update((r["ticker"], r) for r in batch)
        if len(batch) < 125:
            return rows


def plan(model, live, digest, commit, now):
    if not live or live.keys() != model["tickers"].keys():
        raise ValueError("Ticker roster changed, full import required")
    generated = model["generated_at"]
    run = f"valuation-only:{digest[:16]}:{now}"
    updates = []
    index_writes = 0
    for ticker, sections in model["tickers"].items():
        target, = sections["valuation"]
        old = live[ticker]
        if old["updated_at"] > generated:
            raise ValueError("Refusing to replace newer production valuations")
        delta = {k: v for k, v in target.items() if k not in seed.BOOKKEEPING_COLUMNS and old[k] != v}
        if not delta:
            continue
        index_writes += 2 * sum(bool(cols.intersection(delta)) for cols in INDEXES)
        delta.update(latest_run_id=run, updated_at=generated)
        assignments = ", ".join(f"{k}={seed.quote(v)}" for k, v in delta.items())
        updates.append(
            f"UPDATE valuation_current SET {assignments} WHERE ticker={seed.quote(ticker)} "
            f"AND latest_run_id={seed.quote(old['latest_run_id'])} AND updated_at={seed.quote(old['updated_at'])};"
        )
    if not updates:
        return [], 0
    summary = {"scope": "valuation_current", "commit": commit, "updated": len(updates)}
    values = [run, generated, digest, "partial", len(updates), seed.compact_json(summary), now]
    statements = [
        "INSERT INTO pipeline_runs (run_id, generated_at, source_sha256, status, ticker_count, "
        "summary_json, imported_at) VALUES (" + ", ".join(map(seed.quote, values)) + ");",
        *updates,
        # A concurrent edit must roll back the whole file. The status CHECK
        # constraint rejects this update if any guarded UPDATE missed.
        f"UPDATE pipeline_runs SET status='conflict' WHERE run_id={seed.quote(run)} AND "
        f"(SELECT COUNT(*) FROM valuation_current WHERE latest_run_id={seed.quote(run)}) != {len(updates)};",
        f"DELETE FROM ops_state WHERE key >= {seed.quote(seed.STATE_PREFIX)} "
        f"AND key < {seed.quote(seed.STATE_RANGE_END)};",
    ]
    if any(len(sql.encode()) > seed.MAX_STATEMENT_BYTES for sql in statements):
        raise ValueError("Valuation statement exceeds the D1 limit")
    return statements, 3 * len(statements) + index_writes


def confirm_binding(project, commit, config):
    release = production.cloudflare("pages/projects/" + escape(project, safe=""))
    db = production.binding(release, datetime.now(timezone.utc), commit)
    bindings = json.loads(config.read_bytes())["d1_databases"]
    if [b["database_id"] for b in bindings if b["binding"] == "DB"] != [db]:
        raise ValueError("Configured DB differs from the published binding")
    return db


def refresh(project, commit, config, raw, wrangler, prior_reads=0, prior_writes=0):
    core = json.loads(raw)
    expected = production.expected_snapshot(core)
    now = datetime.now(timezone.utc)
    production.preflight(expected, now)
    budget = d1_budget.check(os.environ["CLOUDFLARE_ACCOUNT_ID"], os.environ["CLOUDFLARE_API_TOKEN"],
                             now.date().isoformat())
    reads = prior_reads + 20 * len(expected) + 100
    if not budget.permits(reads=reads, writes=prior_writes):
        print("::warning::Valuations still pending. " + budget.describe())
        return
    db = confirm_binding(project, commit, config)
    model = seed.build_model(core, technical_summary={}, criticality_summary={})
    sql, writes = plan(model, read_rows(db), hashlib.sha256(raw).hexdigest(), commit, now.isoformat())
    if sql:
        if not budget.permits(reads=reads, writes=prior_writes + writes):
            print(f"::warning::Valuations still pending. Need {writes} writes. " + budget.describe())
            return
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "valuations.sql"
            source.write_text("\n".join(sql) + "\n", encoding="utf-8")
            if confirm_binding(project, commit, config) != db:
                raise ValueError("Production database changed")
            production.preflight(expected, datetime.now(timezone.utc))
            subprocess.run([*wrangler, "d1", "execute", "DB", "--remote", "--yes",
                            "--file", str(source), "--config", str(config)], check=True)
    result = production.check(project, expected, commit)
    print("Production valuations verified. Full dashboard seed remains pending.", json.dumps(result))


if __name__ == "__main__":
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    project_name = os.environ["PROJECT_NAME"]
    config_path = Path("_cf_project/wrangler.jsonc")
    # The production alias may trail a successful Pages upload.
    for attempt in range(4):
        try:
            confirm_binding(project_name, sha, config_path)
            break
        except (ValueError, OSError, RuntimeError):
            if attempt == 3:
                raise
            time.sleep(5 * (2 ** attempt))
    refresh(project_name, sha, config_path, seed.DEFAULT_CORE.read_bytes(),
            ["dashboard/cloudflare/node_modules/.bin/wrangler"],
            int(os.environ["PRIOR_READS"]), int(os.environ["PRIOR_WRITES"]))
