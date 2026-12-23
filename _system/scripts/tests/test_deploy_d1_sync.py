"""The deploy's D1 stage: budget guard, deferral, per-stage metrics, alerting.

No network and no Cloudflare: wrangler and the exporter scripts are replaced
by a scripted runner, the GraphQL API by a scripted poster, Slack by an opener.
"""
from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
ACTION = ROOT / ".github" / "actions" / "deploy-cloudflare-dashboard"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


d1_budget = load_module("d1_budget", ACTION / "d1_budget.py")
d1_sync = load_module("d1_sync", ACTION / "d1_sync.py")
d1_alert = load_module("d1_alert", ACTION / "d1_alert.py")

TODAY = "2026-09-25"
SLEEVE_SQL = "DELETE FROM sleeve_positions WHERE owner='drew';\n"
SLEEVE_HASH = hashlib.sha256(SLEEVE_SQL.encode("utf-8")).hexdigest()


def done(code: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=code, stdout=stdout, stderr=stderr)


# Verbatim wrangler stderr from deploy run 36046368603 (2026-09-24), when the
# free-tier write quota was spent.
WRANGLER_QUOTA_ERROR = """{
  "error": {
    "text": "A request to the Cloudflare API (/accounts/***/d1/database/e8982743-9502-47f2-981b-9a4975c36a7e/query) failed.",
    "notes": [
      {
        "text": "Your account has exceeded D1's free tier daily row write limit. Upgrade to a paid plan or wait until tomorrow (midnight UTC) to continue. See https://developers.cloudflare.com/d1/platform/limits/ for more details. [code: 7500]"
      }
    ],
    "kind": "error",
    "name": "APIError",
    "code": 7500,
    "accountTag": "***"
  }
}"""
# The same envelope around an ordinary SQL error: D1 labels those 7500 too.
WRANGLER_SQL_ERROR = WRANGLER_QUOTA_ERROR.replace(
    "Your account has exceeded D1's free tier daily row write limit. Upgrade to a paid plan or "
    "wait until tomorrow (midnight UTC) to continue. See "
    "https://developers.cloudflare.com/d1/platform/limits/ for more details. [code: 7500]",
    "no such table: portfolio_strategy_snapshots: SQLITE_ERROR [code: 7500]",
)
assert "no such table" in WRANGLER_SQL_ERROR and "free tier" not in WRANGLER_SQL_ERROR

QUOTA_ERROR = done(1, stderr=WRANGLER_QUOTA_ERROR)
SQL_ERROR = done(1, stderr=WRANGLER_SQL_ERROR)
PENDING_SEED = {"skip": False, "mode": "incremental", "changed_ticker_count": 3,
                "removed_ticker_count": 0, "statement_count": 40}


class FakeCloud:
    """Scripted wrangler + exporter scripts, recording every command."""

    def __init__(
        self,
        *,
        ops_state: dict | None = None,
        ops_result: subprocess.CompletedProcess | None = None,
        migrations: subprocess.CompletedProcess | None = None,
        seed_report: dict | None = None,
        seed_readback: dict | None = None,
        executes: dict[str, subprocess.CompletedProcess] | None = None,
        prune: subprocess.CompletedProcess | None = None,
    ):
        self.ops_state = ops_state if ops_state is not None else {}
        self.ops_result = ops_result
        self.migrations = migrations or done(0, "No migrations to apply!")
        self.seed_report = seed_report or {"skip": True, "content_sha256": "c" * 64}
        self.seed_readback = seed_readback or {}
        self.executes = executes or {}
        self.prune = prune or done(0, 'D1_METRICS {"status": "ran", "deleted": 12, "statements": 4, '
                                      '"rows_read": 30, "rows_written": 24}\n')
        self.calls: list[list[str]] = []

    def kinds(self) -> list[str]:
        return [self.kind(call) for call in self.calls]

    @staticmethod
    def kind(command: list[str]) -> str:
        if command[1:3] == ["d1", "migrations"]:
            return "migrations"
        if command[1:3] == ["d1", "execute"]:
            if "--command" in command:
                return "query"
            return "file:" + Path(command[command.index("--file") + 1]).name
        return Path(command[1]).name

    def __call__(self, command: list[str]) -> subprocess.CompletedProcess:
        self.calls.append(command)
        kind = self.kind(command)
        if kind == "migrations":
            return self.migrations
        if kind == "query":
            if self.ops_result is not None:
                return self.ops_result
            sql = command[command.index("--command") + 1]
            state = self.seed_readback if "seed:state:" in sql else self.ops_state
            rows = [{"key": k, "value": v} for k, v in state.items()]
            return done(0, json.dumps([{"results": rows, "success": True,
                                        "meta": {"rows_read": len(rows), "rows_written": 0}}]))
        if kind.startswith("file:"):
            return self.executes.get(kind[5:], done(
                0, "Processed 3 queries.\nExecuted 3 queries in 2.10ms (6 rows read, 4 rows written)\n"))
        if kind == "export_sleeve_d1.py":
            # Bytes, not text: the hash must not depend on the platform newline.
            Path(command[command.index("--out") + 1]).write_bytes(SLEEVE_SQL.encode("utf-8"))
            return done(0)
        if kind == "export_dashboard_d1_seed.py":
            Path(command[command.index("--output") + 1]).write_text("-- seed\n", encoding="utf-8")
            Path(command[command.index("--report") + 1]).write_text(json.dumps(self.seed_report), encoding="utf-8")
            return done(0, json.dumps(self.seed_report))
        if kind == "prune_cloudflare_d1.py":
            return self.prune
        raise AssertionError(f"unexpected command {command}")


def budget(written: int = 1_000, read: int = 10_000) -> "d1_budget.Budget":
    return d1_budget.Budget(True, rows_read=read, rows_written=written)


def sync_with(cloud: FakeCloud, tmp_path: Path, **kwargs) -> "d1_sync.D1Sync":
    options = {"budget": budget(), **kwargs}
    return d1_sync.D1Sync(
        wrangler="wrangler", config="cfg.jsonc", database="DB", workdir=tmp_path,
        today=TODAY, now=f"{TODAY}T01:00:00Z", runner=cloud, python="python", **options,
    )


def statuses(sync) -> dict[str, str]:
    return {stage.name: stage.status for stage in sync.stages}


# -- budget guard -------------------------------------------------------------

def graphql(groups: list[dict] | None = None, errors: list[dict] | None = None, accounts=True, status=200):
    captured: dict = {}

    def post(url, headers, body):
        captured.update(url=url, headers=headers, body=json.loads(body))
        payload: dict = {"data": {"viewer": {"accounts": (
            [{"d1AnalyticsAdaptiveGroups": groups or []}] if accounts else [])}}}
        if errors:
            payload = {"data": None, "errors": errors}
        return status, json.dumps(payload)

    return post, captured


def test_budget_sums_every_database_on_the_utc_day():
    post, captured = graphql([
        {"sum": {"rowsRead": 1_200_000, "rowsWritten": 40_000}},
        {"sum": {"rowsRead": 300_000, "rowsWritten": 25_000}},
    ])
    result = d1_budget.check("acct", "token", TODAY, post=post)
    assert (result.available, result.rows_read, result.rows_written, result.over) == (
        True, 1_500_000, 65_000, False,
    )
    assert captured["body"]["variables"] == {"accountTag": "acct", "date": TODAY}
    assert "d1AnalyticsAdaptiveGroups" in captured["body"]["query"]
    assert captured["headers"]["Authorization"] == "Bearer token"


@pytest.mark.parametrize("read,written,over", [
    (3_500_000, 70_000, False),
    (3_500_001, 0, True),
    (0, 70_001, True),
])
def test_budget_thresholds(read, written, over):
    assert d1_budget.Budget(True, rows_read=read, rows_written=written).over is over


def test_sync_deferral_warns_above_the_same_write_threshold():
    # Exactly 70,000 is still under the limit. The next row, or a 40,000-row
    # reserve that would cross it, waits. 219,299 is the 27 October reading.
    assert d1_budget.sync_blocked(d1_budget.Budget(True, rows_written=70_000)) is None
    assert d1_budget.sync_blocked(d1_budget.Budget(True, rows_written=30_000), reserve=40_000) is None
    for written, reserve in ((70_001, 0), (30_001, 40_000), (219_299, 40_000)):
        message = d1_budget.sync_blocked(
            d1_budget.Budget(True, rows_written=written, rows_read=908_659), reserve=reserve,
        )
        assert message is not None
        assert "deferred" in message
        assert "70,000" in message
        assert f"{written:,}" in message
    assert d1_budget.sync_blocked(d1_budget.Budget(True, rows_read=3_500_001)) is not None
    assert d1_budget.sync_blocked(d1_budget.Budget(False, reason="analytics down")) is None
    workflow = (ROOT / ".github/workflows/reverse-split-borrow-history.yml").read_text(encoding="utf-8")
    assert "sync_blocked(budget, reserve=40_000)" in workflow
    assert "::warning::" in workflow
    assert "SystemExit('Database sync deferred" not in workflow


def _raises(error: BaseException):
    def post(url, headers, body):
        raise error
    return post


@pytest.mark.parametrize("post", [
    lambda url, headers, body: (403, '{"success": false}'),
    lambda url, headers, body: (200, json.dumps({"data": None, "errors": [
        {"message": "not authorized for that account"}]})),
    lambda url, headers, body: (200, json.dumps({"data": {"viewer": {"accounts": []}}})),
    _raises(urllib.error.URLError("dns")),
    # Shapes nobody planned for: JSON that is not an object, a non-object
    # error item, a truncated body.
    lambda url, headers, body: (200, "[]"),
    lambda url, headers, body: (200, '"maintenance"'),
    lambda url, headers, body: (200, json.dumps({"errors": ["plain string"]})),
    _raises(http.client.IncompleteRead(b"{", 10)),
])
def test_guard_is_unavailable_not_fatal(post):
    result = d1_budget.check("acct", "token", TODAY, post=post)
    assert result.available is False
    assert result.over is False
    assert "unavailable" in result.describe()


def test_a_crashing_guard_preserves_deploy_but_defers_optional_writes(tmp_path, monkeypatch, capsys):
    def crash(*_args, **_kwargs):
        raise AttributeError("'list' object has no attribute 'get'")

    monkeypatch.setattr(d1_sync.d1_budget, "check", crash)
    cloud = FakeCloud()
    sync = d1_sync.D1Sync(
        wrangler="wrangler", config="cfg.jsonc", database="DB", workdir=tmp_path,
        today=TODAY, now=f"{TODAY}T01:00:00Z", runner=cloud, python="python",
    )
    sync.run()
    assert statuses(sync)["budget guard"] == "skipped"
    assert "guard crashed (AttributeError)" in sync.stages[0].detail
    assert "prune_cloudflare_d1.py" not in cloud.kinds()
    assert statuses(sync)["retention"] == "deferred"
    assert "migrations" in cloud.kinds()
    assert not sync.failed()
    assert capsys.readouterr().out.count("::warning::budget guard unavailable") == 1


def test_guard_without_credentials_is_unavailable():
    assert d1_budget.check("", "", TODAY).available is False


# -- orchestration --------------------------------------------------------------

def test_nothing_new_writes_nothing(tmp_path):
    cloud = FakeCloud(ops_state={"sleeve:sql_sha256": SLEEVE_HASH, "prune:last_date": TODAY})
    sync = sync_with(cloud, tmp_path)
    sync.run()
    assert statuses(sync) == {
        "budget guard": "ok", "migrations": "skipped", "ops state": "ok",
        "sleeve book": "skipped", "retention": "skipped", "dashboard seed": "skipped",
    }
    assert not [kind for kind in cloud.kinds() if kind.startswith("file:")]
    assert "prune_cloudflare_d1.py" not in cloud.kinds()
    outputs = sync.outputs()
    assert (outputs["d1_deferred"], outputs["d1_rows_written"], outputs["d1_pruned_today"]) == (
        "false", "0", "true",
    )


def seed_result():
    tickers = {"ABC": "a" * 56, "XYZ": "b" * 56}
    globals_hash = "c" * 16
    content = hashlib.sha256(f"format:3\nglobals:{globals_hash}\nABC:{tickers['ABC']}\nXYZ:{tickers['XYZ']}\n".encode()).hexdigest()
    state = {"format": 3, "run_id": "dashboard:test", "content_sha256": content,
             "globals": globals_hash, "tickers": tickers}
    report = {**PENDING_SEED, "run_id": state["run_id"], "content_sha256": content,
              "ticker_count": len(tickers), "changed_ticker_count": len(tickers)}
    return report, state


def test_changes_are_applied_and_measured(tmp_path):
    report, state = seed_result()
    cloud = FakeCloud(
        ops_state={"sleeve:sql_sha256": "stale"},
        seed_report={**report, "statement_count": 1270},
        seed_readback={"seed:state:000": json.dumps(state)},
        executes={"dashboard_seed.sql": done(
            0, "\U0001F6A3 Executed 1270 queries in 812.40ms (1269 rows read, 577 rows written)\n")},
    )
    sync = sync_with(cloud, tmp_path)
    sync.run()
    stages = {stage.name: stage for stage in sync.stages}
    assert stages["dashboard seed"].status == "ok"
    assert (stages["dashboard seed"].rows_read, stages["dashboard seed"].rows_written) == (1270, 577)
    assert (stages["retention"].rows_read, stages["retention"].rows_written) == (30, 24)
    assert stages["sleeve book"].status == "ok"
    sleeve_sql = (tmp_path / "sleeve_book.sql").read_text(encoding="utf-8")
    assert f"VALUES ('sleeve:sql_sha256', '{SLEEVE_HASH}'" in sleeve_sql  # recorded atomically
    assert sync.outputs()["d1_rows_written"] == str(577 + 24 + 4)
    summary = sync.summary_markdown()
    assert "| dashboard seed | ok | 1,270 | 577 |" in summary
    assert "2 tickers changed" in summary
    assert "Verified 2 ticker receipts" in summary


def test_a_successful_seed_import_requires_matching_ticker_receipts(tmp_path):
    report, state = seed_result()
    state["tickers"]["XYZ"] = "d" * 16
    cloud = FakeCloud(seed_report=report, seed_readback={"seed:state:000": json.dumps(state)})
    sync = sync_with(cloud, tmp_path)

    sync.run()

    assert statuses(sync)["dashboard seed"] == "failed"
    assert sync.outputs()["d1_failed"] == "true"


def test_over_budget_defers_pending_writes_but_still_migrates(tmp_path):
    cloud = FakeCloud(seed_report=PENDING_SEED)
    sync = sync_with(cloud, tmp_path, budget=budget(written=82_504))
    sync.run()
    # Pending work is worked out locally (exports) or from ops_state; nothing
    # is written, and retention does not start.
    assert cloud.kinds() == ["migrations", "query", "export_sleeve_d1.py", "export_dashboard_d1_seed.py"]
    assert [s.name for s in sync.deferred()] == ["sleeve book", "retention", "dashboard seed"]
    outputs = sync.outputs()
    assert outputs["d1_deferred"] == "true"
    assert outputs["d1_deferred_stages"] == "sleeve book,retention,dashboard seed"
    assert "82,504 rows written" in outputs["d1_deferred_reason"]
    assert not sync.failed()


def test_over_budget_with_nothing_pending_is_a_green_no_op(tmp_path):
    # The budget is spent, but this deploy has nothing to write: no red run,
    # no Slack alert, no deferral.
    cloud = FakeCloud(ops_state={"sleeve:sql_sha256": SLEEVE_HASH, "prune:last_date": TODAY})
    sync = sync_with(cloud, tmp_path, budget=budget(written=99_000))
    sync.run()
    assert statuses(sync) == {
        "budget guard": "deferred", "migrations": "skipped", "ops state": "ok",
        "sleeve book": "skipped", "retention": "skipped", "dashboard seed": "skipped",
    }
    assert sync.deferred() == []
    assert sync.outputs()["d1_deferred"] == "false"
    assert not [kind for kind in cloud.kinds() if kind.startswith("file:")]


def test_quota_error_defers_the_remaining_pending_stages(tmp_path):
    cloud = FakeCloud(seed_report=PENDING_SEED, executes={"sleeve_book.sql": QUOTA_ERROR})
    sync = sync_with(cloud, tmp_path)
    sync.run()
    assert statuses(sync)["sleeve book"] == "deferred"
    assert statuses(sync)["retention"] == "deferred"
    assert statuses(sync)["dashboard seed"] == "deferred"
    assert "prune_cloudflare_d1.py" not in cloud.kinds()
    assert "file:dashboard_seed.sql" not in cloud.kinds()
    assert "quota" in sync.outputs()["d1_deferred_reason"]
    assert not sync.failed()


def test_quota_json_on_stdout_defers_despite_a_stderr_notice(tmp_path):
    notice = "[WARNING] The version of Wrangler you are using is now out-of-date.\n"
    quota_on_stdout = done(1, stdout=WRANGLER_QUOTA_ERROR, stderr=notice)
    cloud = FakeCloud(seed_report=PENDING_SEED, executes={"sleeve_book.sql": quota_on_stdout})
    sync = sync_with(cloud, tmp_path)
    sync.run()
    assert statuses(sync)["sleeve book"] == "deferred"
    assert statuses(sync)["dashboard seed"] == "deferred"
    assert not sync.failed()


def test_after_the_quota_a_stage_with_nothing_pending_stays_green(tmp_path):
    cloud = FakeCloud(executes={"sleeve_book.sql": QUOTA_ERROR})  # seed export: unchanged
    sync = sync_with(cloud, tmp_path)
    sync.run()
    assert statuses(sync)["dashboard seed"] == "skipped"
    assert [s.name for s in sync.deferred()] == ["sleeve book", "retention"]


def test_retention_quota_exit_code_defers_the_pending_seed(tmp_path):
    cloud = FakeCloud(
        seed_report=PENDING_SEED,
        prune=done(75, 'D1_METRICS {"status": "quota", "rows_read": 5, "rows_written": 0}\n'),
    )
    sync = sync_with(cloud, tmp_path)
    sync.run()
    assert statuses(sync)["retention"] == "deferred"
    assert statuses(sync)["dashboard seed"] == "deferred"
    assert sync.outputs()["d1_pruned_today"] == "false"


def test_retention_database_size_limit_defers_pending_data_and_allows_pages(tmp_path):
    capacity_error = WRANGLER_SQL_ERROR.replace(
        "no such table: portfolio_strategy_snapshots: SQLITE_ERROR",
        "Exceeded maximum DB size",
    )
    cloud = FakeCloud(
        ops_state={d1_sync.SLEEVE_KEY: SLEEVE_HASH}, seed_report=PENDING_SEED,
        prune=done(1, 'D1_METRICS {"status": "failed", "rows_read": 1096, "rows_written": 0}\n', capacity_error),
    )
    sync = sync_with(cloud, tmp_path)
    sync.run()
    outputs = sync.outputs()
    assert outputs["d1_failed"] == "false"
    assert outputs["d1_deferred_stages"] == "retention,dashboard seed"
    assert "storage limit" in outputs["d1_deferred_reason"]
    assert outputs["d1_pruned_today"] == "false"
    assert "file:dashboard_seed.sql" not in cloud.kinds()


def test_a_sql_error_labelled_7500_fails_instead_of_deferring(tmp_path):
    # D1 labels every SQL error code 7500; only the quota's own words defer.
    report, state = seed_result()
    cloud = FakeCloud(seed_report=report, seed_readback={"seed:state:000": json.dumps(state)},
                      executes={"sleeve_book.sql": SQL_ERROR})
    sync = sync_with(cloud, tmp_path)
    sync.run()
    assert statuses(sync)["sleeve book"] == "failed"
    assert statuses(sync)["retention"] == "ok"          # later stages still run
    assert statuses(sync)["dashboard seed"] == "ok"
    outputs = sync.outputs()
    assert (outputs["d1_failed"], outputs["d1_deferred"]) == ("true", "false")


def test_a_retention_sql_error_fails_instead_of_deferring(tmp_path):
    # prune_cloudflare_d1.py exits 1 for it (see test_prune_cloudflare_d1.py).
    report, state = seed_result()
    cloud = FakeCloud(seed_report=report, seed_readback={"seed:state:000": json.dumps(state)},
                      prune=done(1, 'D1_METRICS {"status": "failed"}\n', WRANGLER_SQL_ERROR))
    sync = sync_with(cloud, tmp_path)
    sync.run()
    assert statuses(sync)["retention"] == "failed"
    assert statuses(sync)["dashboard seed"] == "ok"
    assert sync.outputs()["d1_deferred"] == "false"


def test_a_real_failure_is_not_a_deferral(tmp_path):
    cloud = FakeCloud(
        seed_report={"skip": False, "mode": "incremental"},
        executes={"dashboard_seed.sql": done(1, stderr="SQLITE_CONSTRAINT: FOREIGN KEY constraint failed")},
    )
    sync = sync_with(cloud, tmp_path)
    sync.run()
    assert [s.name for s in sync.failed()] == ["dashboard seed"]
    assert sync.outputs()["d1_deferred"] == "false"
    assert sync.outputs()["d1_failed"] == "true"


def test_unavailable_guard_warns_once_and_defers_pending_writes(tmp_path, capsys):
    cloud = FakeCloud()
    sync = sync_with(cloud, tmp_path, budget=d1_budget.Budget(False, reason="HTTP 403"))
    sync.run()
    assert statuses(sync)["dashboard seed"] == "skipped"
    assert "prune_cloudflare_d1.py" not in cloud.kinds()
    assert statuses(sync)["retention"] == "deferred"
    out = capsys.readouterr().out
    assert out.count("::warning::budget guard unavailable") == 1


def test_estimated_work_and_previous_costs_consume_headroom(tmp_path):
    cloud = FakeCloud(seed_report=PENDING_SEED)
    sync = sync_with(cloud, tmp_path, budget=d1_budget.Budget(True, rows_read=3_499_999))
    sync.run()
    assert "file:dashboard_seed.sql" not in cloud.kinds()
    assert statuses(sync)["dashboard seed"] == "deferred"
    assert not d1_budget.Budget(True, rows_written=69900).permits(reads=0, writes=100)
    assert not d1_budget.Budget(False).permits(reads=1, writes=1)


def test_first_deploy_without_ops_state_runs_everything(tmp_path):
    cloud = FakeCloud(ops_result=done(1, stderr="no such table: ops_state: SQLITE_ERROR"))
    sync = sync_with(cloud, tmp_path)
    sync.run()
    assert statuses(sync)["ops state"] == "ok"
    assert "file:sleeve_book.sql" in cloud.kinds()
    assert "prune_cloudflare_d1.py" in cloud.kinds()
    seed_call = next(c for c in cloud.calls if cloud.kind(c) == "export_dashboard_d1_seed.py")
    state = json.loads(Path(seed_call[seed_call.index("--ops-state") + 1]).read_text(encoding="utf-8"))
    assert state == {}


def test_full_resync_is_passed_to_the_exporter(tmp_path):
    cloud = FakeCloud()
    sync_with(cloud, tmp_path, full_resync=True).run()
    seed_call = next(c for c in cloud.calls if cloud.kind(c) == "export_dashboard_d1_seed.py")
    assert "--full" in seed_call


def test_main_writes_outputs_and_summary_and_exits_0_on_deferral(tmp_path, monkeypatch):
    cloud = FakeCloud()
    monkeypatch.setattr(d1_sync, "_run", cloud)
    monkeypatch.setattr(d1_sync.d1_budget, "check", lambda *a, **k: budget(written=90_000))
    output, summary = tmp_path / "out.txt", tmp_path / "summary.md"
    code = d1_sync.main([
        "--wrangler", "wrangler", "--config", "cfg", "--workdir", str(tmp_path / "w"),
        "--summary", str(summary), "--github-output", str(output),
    ])
    assert code == 0
    written = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
    assert written["d1_deferred"] == "true"
    assert "Deferred:" in summary.read_text(encoding="utf-8")


def test_main_exits_1_on_a_real_failure(tmp_path, monkeypatch):
    cloud = FakeCloud(migrations=done(1, stderr="Authentication error [code: 10000]"))
    monkeypatch.setattr(d1_sync, "_run", cloud)
    monkeypatch.setattr(d1_sync.d1_budget, "check", lambda *a, **k: budget())
    code = d1_sync.main([
        "--wrangler", "wrangler", "--config", "cfg", "--workdir", str(tmp_path),
        "--summary", str(tmp_path / "s.md"), "--github-output", str(tmp_path / "o.txt"),
    ])
    assert code == 1


# -- Slack --------------------------------------------------------------------

def test_alert_names_the_stages_the_reason_and_the_run():
    payload = d1_alert.build_message(
        repository="org/repo", run_url="https://github.com/org/repo/actions/runs/1",
        stages="retention,dashboard seed", reason="today 82,504 rows written", utc_date=TODAY,
    )
    text = payload["text"]
    assert "retention, dashboard seed" in text
    assert "82,504 rows written" in text
    assert "actions/runs/1" in text
    text.encode("ascii")


def test_alert_posts_to_the_webhook(monkeypatch, capsys):
    seen = {}

    class Response:
        status = 200

    def opener(request):
        seen["url"] = request.full_url
        seen["body"] = json.loads(request.data)
        return Response()

    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.test/T/B/X")
    assert d1_alert.main(["--stages", "dashboard seed", "--reason", "quota"], opener=opener) == 0
    assert seen["url"] == "https://hooks.slack.test/T/B/X"
    assert "dashboard seed" in seen["body"]["text"]
    assert "Slack alert posted." in capsys.readouterr().out


def test_alert_failures_are_warnings_never_errors(monkeypatch, capsys):
    def opener(request):
        raise urllib.error.URLError("unreachable")

    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.test/T/B/X")
    assert d1_alert.main(["--stages", "retention"], opener=opener) == 0
    assert "::warning::Slack alert was not delivered" in capsys.readouterr().out
    monkeypatch.delenv("SLACK_WEBHOOK_URL")
    assert d1_alert.main(["--stages", "retention"]) == 0
    assert "SLACK_WEBHOOK_URL is not set" in capsys.readouterr().out

def test_maintenance_at_storage_cap_never_starts_retention(monkeypatch, tmp_path, capsys):
    maintenance = load_module("d1_maintenance", ACTION / "d1_maintenance.py")
    monkeypatch.setattr(maintenance, "database_size", lambda *_: maintenance.FREE_LIMIT_BYTES)
    monkeypatch.setattr(maintenance, "WranglerD1", lambda *_a, **_kw: pytest.fail("retention must not start"))
    output = tmp_path / "output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert maintenance.main(["--wrangler", "wrangler.js", "--database", "ssi"]) == 1
    assert "Retention blocked at the Free database cap" in capsys.readouterr().out
    assert "pruned=false" in output.read_text()


def test_maintenance_alerts_at_threshold_and_records_completed_retention(monkeypatch, tmp_path, capsys):
    maintenance = load_module("d1_maintenance", ACTION / "d1_maintenance.py")
    monkeypatch.setattr(maintenance, "database_size", lambda *_: maintenance.ALERT_BYTES)
    monkeypatch.setattr(maintenance.d1_budget, "check", lambda *_: budget())
    monkeypatch.setattr(maintenance, "WranglerD1", lambda *_a, **_kw: object())
    monkeypatch.setattr(maintenance, "maintain", lambda *_: ("Retention completed.", True))
    output = tmp_path / "output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert maintenance.main(["--wrangler", "wrangler.js", "--database", "ssi"]) == 1
    assert "400,000,000-byte alert" in capsys.readouterr().out
    assert "pruned=true" in output.read_text()


def test_maintenance_checks_the_schema_and_budget_before_writing(monkeypatch):
    maintenance = load_module("d1_maintenance", ACTION / "d1_maintenance.py")

    class Database:
        def tables(self):
            return tables

    monkeypatch.setattr(maintenance, "run_retention", lambda *_a, **_kw: pytest.fail("unexpected prune"))
    tables = {"portfolio_ingest_nonces"}
    moment = maintenance.datetime.now(maintenance.timezone.utc)
    note, completed = maintenance.maintain(Database(), budget(), moment)
    assert "missing SSI" in note and not completed

    tables = maintenance.SSI_TABLES
    note, completed = maintenance.maintain(Database(), budget(written=75_000), moment)
    assert "daily account budget" in note and not completed


def test_contract_migrations_and_seed_target_distinct_bindings(tmp_path):
    cloud = FakeCloud(ops_state={"sleeve:sql_sha256": SLEEVE_HASH, "prune:last_date": TODAY})
    sync = sync_with(cloud, tmp_path, fund_letters=True)

    sync.run()

    migration_targets = [call[4] for call in cloud.calls if cloud.kind(call) == "migrations"]
    assert migration_targets == ["DB", "FUND_LETTERS_DB"]
    sync_reads = [call for call in cloud.calls if cloud.kind(call) == "query"]
    assert sync_reads and all(call[3] == "DB" for call in sync_reads)


def test_partial_valuation_refresh_only_after_projected_budget_deferral(tmp_path):
    cloud = FakeCloud(seed_report={**PENDING_SEED, "statement_count": 12_750})
    sync = sync_with(cloud, tmp_path, budget=budget(written=63_000))
    sync.run()
    assert sync.outputs()["valuation_refresh"] == "true"
    assert "dashboard seed" in sync.outputs()["d1_deferred_stages"]
    assert "reserve" in sync.outputs()["d1_deferred_reason"]
    assert "file:dashboard_seed.sql" not in cloud.kinds()
    for usage in [budget(71_000), d1_budget.Budget(False)]:
        sync = sync_with(cloud, tmp_path, budget=usage)
        sync.run()
        assert sync.outputs()["valuation_refresh"] == "false"
    sync = sync_with(cloud, tmp_path, budget=budget(63_000), full_resync=True)
    sync.run()
    assert sync.outputs()["valuation_refresh"] == "false"


def test_seed_reservation_counts_index_writes(tmp_path):
    report = {**PENDING_SEED, "statement_count": 1_000, "upsert_writes": 6_000}
    for written, blocked in ((64_500, True), (63_500, False)):
        cloud = FakeCloud(seed_report=report)
        sync = sync_with(cloud, tmp_path, budget=budget(written=written))
        sync.stage_seed()
        assert (sync.stages[-1].status == "deferred") is blocked


def test_refresh_only_changes_deltas_and_invalidates_full_receipt():
    import sqlite3

    refresh = load_module("d1_valuation_refresh", ACTION / "d1_valuation_refresh.py")
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE valuation_current(ticker TEXT PRIMARY KEY, model_level TEXT, price_per_share REAL,
                                       latest_run_id TEXT, updated_at TEXT);
        CREATE TABLE pipeline_runs(run_id TEXT PRIMARY KEY, generated_at TEXT, source_sha256 TEXT,
                                   status TEXT CHECK(status IN ('partial','complete','failed')),
                                   ticker_count INTEGER, summary_json TEXT, imported_at TEXT);
        CREATE TABLE ops_state(key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO ops_state VALUES ('seed:state:000','old'), ('sleeve:sql_sha256','keep');
        INSERT INTO valuation_current VALUES ('A', 'L1', 1, 'old', '2026-12-17'),
                                             ('B', 'L1', 1, 'old', '2026-12-17');
    """)

    def read():
        return {r["ticker"]: dict(r) for r in db.execute("SELECT * FROM valuation_current")}

    def plan():
        return refresh.plan(model, read(), "digest", "commit", "now")

    model = {"generated_at": "2026-12-23", "tickers": {
        t: {"valuation": [{"ticker": t, "model_level": "L1", "price_per_share": price}]}
        for t, price in (("A", 2), ("B", 1))
    }}
    sql, writes = plan()
    assert writes == 3 * len(sql) == 12
    assert "model_level=" not in "".join(sql)
    model["tickers"]["A"]["valuation"][0]["model_level"] = "L2"
    assert plan()[1] == writes + 4
    model["tickers"]["A"]["valuation"][0]["model_level"] = "L1"

    db.execute("UPDATE valuation_current SET latest_run_id='other' WHERE ticker='A'")
    db.commit()
    with pytest.raises(sqlite3.IntegrityError), db:
        for statement in sql:
            db.execute(statement)
    assert not db.execute("SELECT * FROM pipeline_runs").fetchall()
    assert read()["A"]["price_per_share"] == 1
    with db:
        for statement in plan()[0]:
            db.execute(statement)
    assert read()["A"]["price_per_share"] == 2
    assert read()["B"]["latest_run_id"] == "old"
    assert db.execute("SELECT status FROM pipeline_runs").fetchone()[0] == "partial"
    assert dict(db.execute("SELECT * FROM ops_state")) == {"sleeve:sql_sha256": "keep"}
    assert plan() == ([], 0)
    model["generated_at"] = "2026-12-20"
    with pytest.raises(ValueError, match="newer"):
        plan()
    del model["tickers"]["A"]
    with pytest.raises(ValueError, match="roster"):
        plan()


def test_refresh_rejects_mismatched_production_database(tmp_path, monkeypatch):
    refresh = load_module("d1_valuation_refresh", ACTION / "d1_valuation_refresh.py")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"d1_databases": [{"binding": "DB", "database_id": "other"}]}))
    monkeypatch.setattr(refresh.production, "cloudflare", lambda path: {})
    monkeypatch.setattr(refresh.production, "binding", lambda *args: "live")
    with pytest.raises(ValueError, match="published binding"):
        refresh.confirm_binding("site", "sha", config)


@pytest.mark.parametrize("usage,prior,expected_calls", [
    (d1_budget.Budget(False), 0, []),
    (budget(69_990), 6, ["read"]),
    (budget(65_000), 0, ["read", "write", "verified"]),
])
def test_valuation_patch_rechecks_budget_and_verifies_release(monkeypatch, usage, prior, expected_calls):
    refresh = load_module("d1_valuation_refresh", ACTION / "d1_valuation_refresh.py")
    calls = []
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.setattr(refresh.d1_budget, "check", lambda *args: usage)
    monkeypatch.setattr(refresh.production, "preflight", lambda *args: None)
    monkeypatch.setattr(refresh.production, "check", lambda *args: calls.append("verified"))
    monkeypatch.setattr(refresh, "confirm_binding", lambda *args: "db")
    monkeypatch.setattr(refresh, "read_rows", lambda db: calls.append("read"))
    monkeypatch.setattr(refresh, "plan", lambda *args: (["UPDATE test;"], 5))
    monkeypatch.setattr(refresh.subprocess, "run", lambda *args, **kwargs: calls.append("write"))
    refresh.refresh("site", "commit", "cfg", b'{"tickers":[{"ticker":"A"}]}', ["wrangler"], 0, prior)
    assert calls == expected_calls
