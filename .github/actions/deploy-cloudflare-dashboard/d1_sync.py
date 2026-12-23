#!/usr/bin/env python3
"""The D1 half of a dashboard deploy: measured, gated, and deferrable.

Stages, in order (every stage runs whatever the one before it did):

  budget guard   today's account-wide usage (d1_budget.py); above 70k rows
                 written or 3.5M rows read, write stages may not write
  migrations     always -- the code this deploy ships may need them
  ops state      one read of ops_state (a handful of rows)
  sleeve book    pending only when the committed book's SQL changed
  retention      pending once per UTC day (prune_cloudflare_d1.py)
  dashboard seed pending only when the export's content hash changed

A write stage with nothing pending is skipped -- green -- even on a day the
budget is spent. A stage WITH pending work is DEFERRED when the guard is over
budget or an earlier stage hit the free-tier quota (its own message, "exceeded
D1's free tier daily row ... limit"; D1 labels every SQL error code 7500, so
the code alone means nothing). Deferral is not a failure here: the static
Pages deploy still has to ship, so this step exits 0 and the workflow fails
the job afterwards, with a Slack alert. Anything else that goes wrong is a
real failure and exits 1. The retention stage can also defer on Cloudflare's
explicit database storage limit. Subsequent deploys can retry once storage is
available.

Every stage reports rows_read / rows_written (from D1's own counters) to the
job summary; the retention stage reports them per statement in its log.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "_system" / "scripts"))
import d1_budget  # noqa: E402
from export_dashboard_d1_seed import (  # noqa: E402
    STATE_PREFIX, STATE_RANGE_END, load_previous_state, seed_content_hash,
)

SEED_EXPORTER = ROOT / "_system" / "scripts" / "export_dashboard_d1_seed.py"
SLEEVE_EXPORTER = ROOT / "_system" / "scripts" / "export_sleeve_d1.py"
PRUNER = ROOT / "_system" / "scripts" / "prune_cloudflare_d1.py"

SLEEVE_KEY = "sleeve:sql_sha256"
PRUNE_KEY = "prune:last_date"
QUOTA_EXIT_CODE = 75
# The quota's own words only. D1 reports every query error as code 7500
# ("no such table: ...: SQLITE_ERROR [code: 7500]"); treating the code as the
# quota would defer a real SQL bug every day instead of failing it.
QUOTA_PATTERN = re.compile(r"exceeded D1's free tier daily row (read|write) limit", re.IGNORECASE)
DATABASE_SIZE_PATTERN = re.compile(r"\bexceeded maximum DB size\b", re.IGNORECASE)
DATABASE_SIZE_REASON = "Cloudflare reported that the D1 database reached its storage limit"
EXECUTED_PATTERN = re.compile(
    r"Executed\s+(\d+)\s+quer(?:y|ies)\s+in\s+[^(]*\((\d+)\s+rows?\s+read,\s*(\d+)\s+rows?\s+written\)",
    re.IGNORECASE,
)
MIGRATION_NAME = re.compile(r"\b\d{4}_[A-Za-z0-9_]+\.sql\b")

Runner = Callable[[list[str]], subprocess.CompletedProcess]


def _run(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)


def log(message: str) -> None:
    # The Windows console is cp1252 and wrangler prints emoji: stay ASCII.
    print(message.encode("ascii", "replace").decode("ascii"), flush=True)


def _decode_json(output: str) -> Any:
    decoder = json.JSONDecoder()
    for index, character in enumerate(output):
        if character not in "[{":
            continue
        try:
            value, _ = decoder.raw_decode(output[index:])
            return value
        except json.JSONDecodeError:
            continue
    raise ValueError("no JSON in output")


def _tail(proc: subprocess.CompletedProcess, limit: int = 600) -> str:
    return ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-limit:]


def _read_ops_state(stdout: str) -> tuple[dict[str, str], int]:
    statements = _decode_json(stdout)
    statements = statements if isinstance(statements, list) else [statements]
    rows = [row for statement in statements for row in (statement.get("results") or [])]
    reads = sum(int((statement.get("meta") or {}).get("rows_read") or 0) for statement in statements)
    return {str(row.get("key")): str(row.get("value")) for row in rows if row.get("key")}, reads


@dataclass
class Stage:
    name: str
    status: str  # ok | skipped | deferred | failed
    detail: str = ""
    rows_read: int | None = None
    rows_written: int | None = None
    seconds: float = 0.0


class D1Sync:
    def __init__(
        self,
        *,
        wrangler: str,
        config: str,
        database: str,
        workdir: Path,
        today: str,
        now: str,
        runner: Runner | None = None,
        python: str = sys.executable,
        budget: d1_budget.Budget | None = None,
        full_resync: bool = False,
        fund_letters: bool = False,
    ):
        self.wrangler = wrangler
        self.config = config
        self.database = database
        self.workdir = workdir
        self.today = today
        self.now = now
        self.runner = runner or _run
        self.python = python
        self.budget = budget
        self.full_resync = full_resync
        self.fund_letters = fund_letters
        self.stages: list[Stage] = []
        self.quota_hit = False
        self.retention_size_limit_hit = False
        self.pruned_today = False
        self.valuation_refresh = False
        self.ops_state: dict[str, str] | None = None

    # -- plumbing -----------------------------------------------------------
    def _wrangler(self, *args: str) -> subprocess.CompletedProcess:
        return self.runner([self.wrangler, "d1", *args])

    @staticmethod
    def _is_quota(proc: subprocess.CompletedProcess) -> bool:
        return bool(QUOTA_PATTERN.search((proc.stdout or "") + (proc.stderr or "")))

    def _record(self, stage: Stage, started: float) -> Stage:
        stage.seconds = round(time.monotonic() - started, 1)
        self.stages.append(stage)
        rows = ""
        if stage.rows_read is not None or stage.rows_written is not None:
            rows = f" rows_read={stage.rows_read} rows_written={stage.rows_written}"
        log(f"=== D1 stage '{stage.name}': {stage.status}{rows} {stage.detail}".rstrip())
        if stage.status == "deferred":
            log(f"::warning::D1 stage deferred: {stage.name}. {stage.detail}")
        elif stage.status == "failed":
            log(f"::error::D1 stage failed: {stage.name}. {stage.detail}")
        return stage

    def _write_blocked(self, *, reads: int, writes: int) -> str | None:
        if self.retention_size_limit_hit:
            return DATABASE_SIZE_REASON
        if self.quota_hit:
            return "the D1 daily free-tier quota was hit by an earlier stage (code 7500)"
        if self.budget is not None:
            # Do not spend the same headroom twice inside one deploy. The
            # budget stage itself reports account totals, not new activity.
            costs = [s for s in self.stages if s.name != "budget guard"]
            reads += sum(s.rows_read or 0 for s in costs)
            writes += sum(s.rows_written or 0 for s in costs)
            if not self.budget.permits(reads=reads, writes=writes):
                return f"daily budget guard: {self.budget.describe()} (including this run, reserve {reads:,} reads and {writes:,} writes)"
        return None

    def execute_file(self, path: Path) -> subprocess.CompletedProcess:
        return self._wrangler(
            "execute", self.database, "--remote", "--yes", "--file", str(path), "--config", self.config,
        )

    @staticmethod
    def executed_rows(proc: subprocess.CompletedProcess) -> tuple[int | None, int | None]:
        match = EXECUTED_PATTERN.search((proc.stdout or "") + "\n" + (proc.stderr or ""))
        if not match:
            return None, None
        return int(match.group(2)), int(match.group(3))

    # -- stages --------------------------------------------------------------
    def stage_budget(self) -> None:
        started = time.monotonic()
        budget = self.budget
        if budget is None:
            try:
                budget = d1_budget.check(
                    os.environ.get("CLOUDFLARE_ACCOUNT_ID", ""),
                    os.environ.get("CLOUDFLARE_API_TOKEN", ""),
                    self.today,
                )
            except Exception as error:  # noqa: BLE001 - a guard crash must never block Pages
                budget = d1_budget.Budget(False, reason=f"guard crashed ({type(error).__name__})")
            self.budget = budget
        if not budget.available:
            # Keep schema and static deployment independent of optional syncs.
            log(f"::warning::{budget.describe()}. Pending discretionary writes will wait.")
            self._record(Stage("budget guard", "skipped", budget.describe()), started)
            return
        status = "deferred" if budget.over else "ok"
        detail = budget.describe() + ("; pending write stages defer" if budget.over else "")
        stage = Stage("budget guard", status, detail, budget.rows_read, budget.rows_written)
        stage.seconds = round(time.monotonic() - started, 1)
        self.stages.append(stage)
        log(f"=== D1 budget guard: {detail}")

    def stage_migrations(self, database: str, label: str) -> None:
        started = time.monotonic()
        proc = self._wrangler("migrations", "apply", database, "--remote", "--config", self.config)
        output = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode == 0:
            applied = sorted(set(MIGRATION_NAME.findall(output)))
            if "No migrations to apply" in output or not applied:
                self._record(Stage(label, "skipped", "no pending migrations"), started)
            else:
                self._record(Stage(label, "ok", "applied " + ", ".join(applied)), started)
            return
        if self._is_quota(proc):
            self.quota_hit = True
            self._record(Stage(label, "deferred", "daily quota (7500)"), started)
            return
        self._record(Stage(label, "failed", _tail(proc)), started)

    def stage_ops_state(self) -> None:
        started = time.monotonic()
        proc = self._wrangler(
            "execute", self.database, "--remote", "--yes",
            "--command", "SELECT key, value FROM ops_state",
            "--config", self.config, "--json",
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0:
            if "no such table" in output.lower():
                self.ops_state = {}
                self._record(Stage("ops state", "ok", "no ops_state table yet (first deploy)"), started)
            elif self._is_quota(proc):
                self.quota_hit = True
                self._record(Stage("ops state", "deferred", "daily quota (7500)"), started)
            else:
                # Not fatal: every stage below still has a safe path without it.
                self._record(Stage("ops state", "skipped", "unreadable: " + _tail(proc, 200)), started)
            return
        try:
            self.ops_state, rows_read = _read_ops_state(proc.stdout)
        except (ValueError, AttributeError, TypeError):
            self._record(Stage("ops state", "skipped", "unparseable wrangler output"), started)
            return
        self._record(Stage("ops state", "ok", f"{len(self.ops_state)} keys", rows_read, 0), started)

    # Every write stage first works out whether it has anything to write --
    # locally, or from the ops_state rows already read -- and only then asks
    # whether it may write. On a day the budget is spent, a deploy with
    # nothing pending is a green no-op; only real pending work is deferred
    # (and alerted on).
    def stage_sleeve(self) -> None:
        started = time.monotonic()
        sql_path = self.workdir / "sleeve_book.sql"
        proc = self.runner([self.python, str(SLEEVE_EXPORTER), "--out", str(sql_path)])
        if proc.returncode != 0:
            self._record(Stage("sleeve book", "failed", "export failed: " + _tail(proc)), started)
            return
        digest = hashlib.sha256(sql_path.read_bytes()).hexdigest()
        if self.ops_state is not None and self.ops_state.get(SLEEVE_KEY) == digest:
            self._record(Stage("sleeve book", "skipped", "committed book unchanged", 0, 0), started)
            return
        statements = max(1, sql_path.read_bytes().count(b";"))
        blocked = self._write_blocked(reads=10*statements, writes=3*statements+1)
        if blocked:
            self._record(Stage("sleeve book", "deferred", "book changed; " + blocked), started)
            return
        with sql_path.open("a", encoding="utf-8") as handle:
            handle.write(
                "INSERT INTO ops_state (key, value, updated_at) "
                f"VALUES ('{SLEEVE_KEY}', '{digest}', '{self.now}') "
                "ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at;\n"
            )
        proc = self.execute_file(sql_path)
        rows_read, rows_written = self.executed_rows(proc)
        if proc.returncode == 0:
            self._record(Stage("sleeve book", "ok", "published", rows_read, rows_written), started)
        elif self._is_quota(proc):
            self.quota_hit = True
            self._record(Stage("sleeve book", "deferred", "daily quota (7500)", rows_read, rows_written), started)
        else:
            self._record(Stage("sleeve book", "failed", _tail(proc), rows_read, rows_written), started)

    def stage_retention(self) -> None:
        started = time.monotonic()
        if self.ops_state is not None and self.ops_state.get(PRUNE_KEY) == self.today:
            self.pruned_today = True
            self._record(Stage("retention", "skipped", f"already ran today ({self.today} UTC)", 0, 0), started)
            return
        blocked = self._write_blocked(reads=50000, writes=5000)
        if blocked:
            self._record(Stage("retention", "deferred", "today's pass is due; " + blocked), started)
            return
        proc = self.runner([
            self.python, str(PRUNER),
            "--wrangler", self.wrangler, "--database", self.database, "--config", self.config,
        ])
        metrics: dict[str, Any] = {}
        for line in (proc.stdout or "").splitlines():
            if line.startswith("D1_METRICS "):
                try:
                    metrics = json.loads(line.split(" ", 1)[1])
                except json.JSONDecodeError:
                    metrics = {}
        rows_read = metrics.get("rows_read")
        rows_written = metrics.get("rows_written")
        if proc.returncode == 0:
            self.pruned_today = True
            status = "skipped" if metrics.get("status") == "skipped" else "ok"
            detail = (
                f"{metrics.get('deleted', 0)} rows deleted in {metrics.get('statements', 0)} statements"
                if status == "ok" else str(metrics.get("reason") or "already ran today")
            )
            self._record(Stage("retention", status, detail, rows_read, rows_written), started)
        elif proc.returncode == QUOTA_EXIT_CODE:
            # prune_cloudflare_d1.py exits 75 only on the quota's own message.
            self.quota_hit = True
            self._record(Stage("retention", "deferred", "daily quota (7500); retried after 00:00 UTC",
                               rows_read, rows_written), started)
        elif DATABASE_SIZE_PATTERN.search((proc.stdout or "") + "\n" + (proc.stderr or "")):
            self.retention_size_limit_hit = True
            self._record(Stage("retention", "deferred", DATABASE_SIZE_REASON, rows_read, rows_written), started)
        else:
            self._record(Stage("retention", "failed", _tail(proc), rows_read, rows_written), started)

    def verify_seed(self, report: dict) -> tuple[bool, int]:
        proc = self._wrangler(
            "execute", self.database, "--remote", "--yes", "--command",
            f"SELECT key, value FROM ops_state WHERE key >= '{STATE_PREFIX}' AND key < '{STATE_RANGE_END}'",
            "--config", self.config, "--json",
        )
        if proc.returncode:
            return False, 0
        try:
            ops_state, reads = _read_ops_state(proc.stdout)
        except (ValueError, AttributeError, TypeError):
            return False, 0
        state = load_previous_state(ops_state)
        if state is None or not isinstance(state.get("globals"), str):
            return False, reads
        tickers = state["tickers"]
        return (
            state.get("run_id") == report["run_id"]
            and len(tickers) == report["ticker_count"]
            and seed_content_hash(tickers, state["globals"]) == state["content_sha256"] == report["content_sha256"],
            reads,
        )

    def stage_seed(self) -> None:
        started = time.monotonic()
        seed_path = self.workdir / "dashboard_seed.sql"
        report_path = self.workdir / "dashboard_seed_report.json"
        command = [self.python, str(SEED_EXPORTER), "--output", str(seed_path), "--report", str(report_path)]
        if self.ops_state is not None:
            state_path = self.workdir / "ops_state.json"
            state_path.write_text(json.dumps(self.ops_state), encoding="utf-8")
            command += ["--ops-state", str(state_path)]
        if self.full_resync:
            command.append("--full")
        proc = self.runner(command)
        if proc.returncode != 0 or not report_path.is_file():
            # A failed export must never re-apply an older seed file.
            self._record(Stage("dashboard seed", "failed", "export failed: " + _tail(proc)), started)
            return
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if report.get("skip"):
            self._record(Stage(
                "dashboard seed", "skipped",
                f"content unchanged ({str(report.get('content_sha256'))[:12]})", 0, 0,
            ), started)
            return
        detail = (
            f"{report.get('mode')}: {report.get('changed_ticker_count')} tickers changed, "
            f"{report.get('removed_ticker_count')} removed, {report.get('statement_count')} statements"
        )
        statements = max(1, int(report.get("statement_count") or 0))
        # A price-only import is mostly valuation rows, which carry more
        # indexes than three writes per statement allows for.
        writes = max(3*statements, int(report.get("upsert_writes") or 0))
        blocked = self._write_blocked(reads=10*statements+100, writes=writes)
        if blocked:
            # Recheck usage and the canonical binding after Pages ships.
            # A quota rejection or a storage incident is never retried here.
            self.valuation_refresh = bool(
                self.budget and self.budget.available and not self.budget.over
                and not self.quota_hit and not self.retention_size_limit_hit
                and not self.full_resync and not report.get("removed_ticker_count")
            )
            self._record(Stage("dashboard seed", "deferred", f"{detail} pending; {blocked}"), started)
            return
        proc = self.execute_file(seed_path)
        rows_read, rows_written = self.executed_rows(proc)
        if proc.returncode == 0:
            verified, verify_reads = self.verify_seed(report)
            reads = rows_read + verify_reads if rows_read is not None else None
            if verified:
                detail += f". Verified {report['ticker_count']} ticker receipts ({report['content_sha256']})"
                self._record(Stage("dashboard seed", "ok", detail, reads, rows_written), started)
            else:
                self._record(Stage("dashboard seed", "failed", "D1 ticker receipts differ from the generated seed",
                                   reads, rows_written), started)
        elif self._is_quota(proc):
            self.quota_hit = True
            self._record(Stage("dashboard seed", "deferred", "daily quota (7500); " + detail,
                               rows_read, rows_written), started)
        else:
            self._record(Stage("dashboard seed", "failed", _tail(proc), rows_read, rows_written), started)

    def run(self) -> list[Stage]:
        self.stage_budget()
        self.stage_migrations(self.database, "migrations")
        if self.fund_letters and not self.quota_hit:
            self.stage_migrations("FUND_LETTERS_DB", "Fund Letters migrations")
        # Read even over budget: it is one small query, and it is what tells
        # the write stages whether they have anything to defer at all.
        if not self.quota_hit:
            self.stage_ops_state()
        self.stage_sleeve()
        self.stage_retention()
        self.stage_seed()
        return self.stages

    # -- results -------------------------------------------------------------
    def deferred(self) -> list[Stage]:
        return [s for s in self.stages if s.status == "deferred" and s.name != "budget guard"]

    def failed(self) -> list[Stage]:
        return [s for s in self.stages if s.status == "failed"]

    def deferred_reason(self) -> str:
        if self.retention_size_limit_hit:
            return DATABASE_SIZE_REASON
        if self.budget is not None and self.budget.over:
            return self.budget.describe()
        if self.quota_hit:
            return "Cloudflare refused a write: the D1 free-tier daily row quota is exhausted (code 7500)"
        return next((stage.detail for stage in self.deferred() if stage.detail), "")

    def outputs(self) -> dict[str, str]:
        deploy_stages = [s for s in self.stages if s.name != "budget guard"]
        return {
            "d1_deferred": "true" if self.deferred() else "false",
            "d1_deferred_stages": ",".join(s.name for s in self.deferred()),
            "d1_deferred_reason": self.deferred_reason(),
            "d1_failed": "true" if self.failed() else "false",
            "valuation_refresh": "true" if self.valuation_refresh else "false",
            "d1_utc_date": self.today,
            "d1_pruned_today": "true" if self.pruned_today else "false",
            "d1_rows_read": str(sum(s.rows_read or 0 for s in deploy_stages)),
            "d1_rows_written": str(sum(s.rows_written or 0 for s in deploy_stages)),
        }

    def summary_markdown(self) -> str:
        def cell(value: int | None) -> str:
            return "n/a" if value is None else f"{value:,}"

        lines = [
            "### D1 synchronization",
            "",
            "| Stage | Status | Rows read | Rows written | Seconds | Detail |",
            "|---|---|---:|---:|---:|---|",
        ]
        for stage in self.stages:
            detail = stage.detail.replace("|", "/").replace("\n", " ")[:220]
            label = stage.name + (" (account, today)" if stage.name == "budget guard" else "")
            lines.append(
                f"| {label} | {stage.status} | {cell(stage.rows_read)} | "
                f"{cell(stage.rows_written)} | {stage.seconds} | {detail} |"
            )
        out = self.outputs()
        lines += [
            "",
            f"This deploy: **{int(out['d1_rows_read']):,} rows read, "
            f"{int(out['d1_rows_written']):,} rows written** (D1 free tier: 5,000,000 read / "
            f"100,000 written per UTC day).",
        ]
        if self.deferred():
            lines.append(
                f"\n**Deferred:** {out['d1_deferred_stages']} -- {out['d1_deferred_reason']}. "
                "The Pages publish can proceed with the last synchronized data."
            )
        return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--wrangler", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--database", default="DB")
    parser.add_argument("--workdir", type=Path, default=Path(os.environ.get("RUNNER_TEMP", ".")))
    parser.add_argument("--summary", default=os.environ.get("GITHUB_STEP_SUMMARY"))
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"))
    parser.add_argument("--full-resync", default="false")
    parser.add_argument("--fund-letters", action="store_true")
    args = parser.parse_args(argv)

    moment = datetime.now(timezone.utc)
    args.workdir.mkdir(parents=True, exist_ok=True)
    sync = D1Sync(
        wrangler=args.wrangler,
        config=args.config,
        database=args.database,
        workdir=args.workdir,
        today=moment.strftime("%Y-%m-%d"),
        now=moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        full_resync=str(args.full_resync).lower() == "true",
        fund_letters=args.fund_letters,
    )
    sync.run()
    summary = sync.summary_markdown()
    log(summary)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write(summary)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as handle:
            for key, value in sync.outputs().items():
                handle.write(f"{key}={value}\n")
    if sync.failed():
        log("::error::A D1 stage failed outside the supported deferral conditions.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
