"""Concurrency groups in .github/workflows must not use `github.job`.

`github.job` is empty when a job-level `concurrency.group` is evaluated, so
`data-commit-main-${{ github.job }}` collapsed every Data Pipeline job into one
queue and newer jobs cancelled pending ones (run 40395625868, 2026-10-26).
"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github" / "workflows"


def concurrency_groups() -> list[tuple[str, str, str]]:
    found = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        scopes = [("<workflow>", data.get("concurrency"))]
        scopes += [(name, job.get("concurrency")) for name, job in (data.get("jobs") or {}).items()]
        for scope, conc in scopes:
            group = conc.get("group") if isinstance(conc, dict) else conc
            if group is not None:
                found.append((path.name, scope, str(group)))
    return found


def test_no_concurrency_group_uses_github_job():
    offenders = [f"{wf}:{scope}: {group}" for wf, scope, group in concurrency_groups() if "github.job" in group]
    assert not offenders, "concurrency.group cannot use github.job:\n" + "\n".join(offenders)


def test_only_shared_snapshot_writers_serialize_without_evicting_waiters():
    pipeline = yaml.safe_load((WORKFLOWS / "data-pipeline.yml").read_text(encoding="utf-8"))
    # The download and CVR jobs publish the same registry and review queue.
    # 13F and intake both publish the dated ownership signals.
    writers = {"intake-full", "world-model", "drive", "activist", "buyback-radar",
               "downloads", "cvr-discover", "thirteen-f"}
    queue = {"group": "data-commit-main-dashboard-snapshots", "cancel-in-progress": False, "queue": "max"}
    groups = []
    for name in writers:
        assert pipeline["jobs"][name]["concurrency"] == queue
    for name, job in pipeline["jobs"].items():
        if name not in writers and "concurrency" in job:
            groups.append(job["concurrency"]["group"])
    assert queue["group"] not in groups
    assert groups and len(groups) == len(set(groups))
    for workflow, name in [("letter-backfill", "publish-dashboard"), ("autonomous-compounders", "refresh")]:
        jobs = yaml.safe_load((WORKFLOWS / (workflow+".yml")).read_text(encoding="utf-8"))["jobs"]
        assert jobs[name]["concurrency"] == queue


def test_valuation_and_universe_writers_cannot_displace_each_other():
    queue = {"group": "data-commit-main", "cancel-in-progress": False, "queue": "max"}
    for workflow, writer in (("power-zone-universe", "route-value-gate"),
                             ("ls-algo-universe", "intake")):
        doc = yaml.safe_load((WORKFLOWS / (workflow + ".yml")).read_text(encoding="utf-8"))
        # A skipped downstream run must never reserve a writer slot.
        assert "concurrency" not in doc
        assert "concurrency" not in doc["jobs"]["gate"]
        assert doc["jobs"][writer]["needs"] == "gate"
        # Both jobs update valuation inputs and LS also replaces the same
        # immutable core and per-ticker receipts as the forecast job.
        forecast = yaml.safe_load((WORKFLOWS / "autonomous-compounders.yml").read_text(encoding="utf-8"))
        assert doc["jobs"][writer]["concurrency"] == forecast["jobs"]["refresh"]["concurrency"]
        checkout = next(s for s in doc["jobs"][writer]["steps"] if "actions/checkout@" in s.get("uses", ""))
        assert checkout["with"]["ref"] == "main"
    for workflow in ("committee-outcomes", "falsifier-resolution", "memory-digest"):
        doc = yaml.safe_load((WORKFLOWS / (workflow + ".yml")).read_text(encoding="utf-8"))
        assert doc["concurrency"] == queue
