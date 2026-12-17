#!/usr/bin/env python3
"""Tests for the content-addressed dashboard deploy gate.

Runs in ci-bootstrap-smoke (drive-intake job) from a sparse checkout that has
this file, the gate script and three workflow files -- so no PyYAML and no
other repo files here. Git is used only in throwaway repositories.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
import workflow_run_deploy_gate as gate  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.name=gate-test",
            "-c",
            "user.email=gate@test.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


class DecideTests(unittest.TestCase):
    def test_dispatch_always_deploys_and_push_is_fingerprinted(self) -> None:
        deploy, _ = gate.decide(
            "workflow_dispatch",
            shipped=True,
            synced=True,
            deferred_today=True,
            pruned_today=True,
        )
        self.assertTrue(deploy)
        # An automerge squash is a push; one that changed no deploy input
        # must not redeploy what the last deploy shipped and synced.
        deploy, reason = gate.decide(
            "push", shipped=True, synced=True, deferred_today=False, pruned_today=False
        )
        self.assertFalse(deploy)
        self.assertIn("unchanged", reason)
        deploy, _ = gate.decide(
            "push",
            shipped=False,
            synced=False,
            deferred_today=False,
            pruned_today=False,
        )
        self.assertTrue(deploy)

    def test_upstream_run_with_unchanged_inputs_does_not_deploy(self) -> None:
        # A Power Zone / LS-algo run whose main job was skipped commits nothing,
        # so the fingerprint is one a previous deploy already synced.
        deploy, reason = gate.decide(
            "workflow_run",
            shipped=True,
            synced=True,
            deferred_today=False,
            pruned_today=False,
        )
        self.assertFalse(deploy)
        self.assertIn("unchanged", reason)

    def test_upstream_run_with_changed_inputs_deploys(self) -> None:
        deploy, _ = gate.decide(
            "workflow_run",
            shipped=True,
            synced=False,
            deferred_today=False,
            pruned_today=False,
        )
        self.assertTrue(deploy)

    def test_no_same_day_retry_after_a_d1_deferral(self) -> None:
        for event in ("workflow_run", "schedule"):
            deploy, reason = gate.decide(
                event,
                shipped=True,
                synced=False,
                deferred_today=True,
                pruned_today=False,
            )
            self.assertFalse(deploy, event)
            self.assertIn("00:00 UTC", reason)

    def test_schedule_is_the_post_reset_recovery_path(self) -> None:
        # Yesterday's deferral left the inputs unsynced; today has no deferral yet.
        self.assertTrue(
            gate.decide(
                "schedule",
                shipped=True,
                synced=False,
                deferred_today=False,
                pruned_today=True,
            )[0]
        )
        # Nothing changed, but today's retention has not run.
        self.assertTrue(
            gate.decide(
                "schedule",
                shipped=True,
                synced=True,
                deferred_today=False,
                pruned_today=False,
            )[0]
        )
        # Nothing changed, nothing owed: cheap no-op.
        self.assertFalse(
            gate.decide(
                "schedule",
                shipped=True,
                synced=True,
                deferred_today=False,
                pruned_today=True,
            )[0]
        )

    def test_unknown_events_fail_open(self) -> None:
        self.assertTrue(
            gate.decide(
                "repository_dispatch",
                shipped=True,
                synced=True,
                deferred_today=False,
                pruned_today=True,
            )[0]
        )

    _SAME = object()

    def cli(
        self,
        event: str,
        fingerprint: str,
        last: str | None,
        shipped=_SAME,
        deferred: str = "",
    ) -> dict[str, str]:
        """Run ``decide`` as the workflow does. ``last`` / ``shipped`` are what
        the newest dashboard-deploy-last-v1- / -shipped-v1- entries restored
        (None: nothing); ``shipped`` defaults to ``last`` (D1 kept up)."""
        shipped = last if shipped is self._SAME else shipped
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.txt"
            files = {}
            for name, value in (("last", last), ("shipped", shipped)):
                files[name] = Path(tmp) / f".deploy-gate-{name}" / "fingerprint"
                if value is not None:
                    files[name].parent.mkdir()
                    files[name].write_text(value, encoding="utf-8")
            self.assertEqual(
                gate.main(
                    [
                        "decide",
                        "--event",
                        event,
                        "--fingerprint",
                        fingerprint,
                        "--last-file",
                        str(files["last"]),
                        "--shipped-file",
                        str(files["shipped"]),
                        "--deferred-hit",
                        deferred,
                        "--pruned-hit",
                        "",
                        "--github-output",
                        str(out),
                    ]
                ),
                0,
            )
            return dict(
                line.split("=", 1)
                for line in out.read_text(encoding="utf-8").splitlines()
            )

    def test_a_same_day_revert_after_a_deferred_deploy_redeploys(self) -> None:
        # A shipped and synced. B shipped Pages but its D1 work was deferred
        # (last synced still A; a deferral marker exists for B, not A). main
        # reverts to A the same day: D1 already holds A, but the site shows B.
        for event in ("workflow_run", "schedule"):
            verdict = self.cli(
                event, "fingerprint-A", last="fingerprint-A", shipped="fingerprint-B"
            )
            self.assertEqual(verdict["should_deploy"], "true", event)
            self.assertEqual(verdict["last_shipped"], "fingerprint-B")

    def test_deferred_inputs_wait_for_the_reset_then_retry(self) -> None:
        # B shipped with D1 deferred today: no same-day retry for B...
        self.assertEqual(
            self.cli(
                "workflow_run", "fp-B", last="fp-A", shipped="fp-B", deferred="true"
            )["should_deploy"],
            "false",
        )
        # ...but after 00:00 UTC (no deferral marker for the new date) it retries.
        self.assertEqual(
            self.cli("schedule", "fp-B", last="fp-A", shipped="fp-B", deferred="false")[
                "should_deploy"
            ],
            "true",
        )

    def test_cli_compares_against_the_last_deployed_fingerprint(self) -> None:
        self.assertEqual(
            self.cli("workflow_run", "aaa", "aaa")["should_deploy"], "false"
        )
        self.assertEqual(
            self.cli("workflow_run", "aaa", "bbb")["should_deploy"], "true"
        )
        self.assertEqual(self.cli("workflow_run", "aaa", None)["should_deploy"], "true")
        self.assertEqual(
            self.cli("workflow_run", "aaa", "aaa\n")["last_deployed"], "aaa"
        )

    def test_a_revert_to_earlier_content_redeploys(self) -> None:
        # Deploys shipped A, then B. main reverts to A. "A was synced once"
        # said skip, leaving the site and D1 on B; the last deploy was B.
        for event in ("workflow_run", "schedule"):
            self.assertEqual(
                self.cli(event, "fingerprint-A", "fingerprint-B")["should_deploy"],
                "true",
                event,
            )

    def test_is_synced_needs_a_fingerprint(self) -> None:
        self.assertFalse(gate.is_synced("", ""))
        self.assertFalse(gate.is_synced("", None))
        self.assertTrue(gate.is_synced("abc", "abc"))


MAIN = "refs/heads/main"


def _run(run_id: int, number: int, event: str = "workflow_run", branch: str = "main") -> dict:
    return {"id": run_id, "run_number": number, "event": event, "head_branch": branch}


def _jobs(build: str | None = "pending", **others: str) -> list[dict]:
    jobs = [
        {"name": name.replace("_", "-"), "status": status}
        for name, status in {
            "oauth_secrets": "completed",
            "deploy_gate": "completed",
            **others,
        }.items()
    ]
    if build is not None:
        jobs.append({"name": "build", "status": build})
    return jobs


class SupersededTests(unittest.TestCase):
    """2026-12-10..11: 48 builds queued behind one another under `queue: max`,
    oldest first, each spending ~3 hours on a tip of main that the newest
    queued run would deploy anyway."""

    def find(self, event: str, runs: list[dict], jobs: dict[int, list[dict]], *, ref: str = MAIN,
             run_id: int = 100, run_number: int = 10):
        fetched: list[int] = []

        def jobs_of(run: int) -> list[dict]:
            fetched.append(run)
            return jobs.get(run, [])

        newer, reason = gate.find_superseding_run(
            event=event, ref=ref, run_id=run_id, run_number=run_number,
            runs=lambda: runs, jobs_of=jobs_of,
        )
        return newer, reason, fetched

    def test_a_newer_queued_build_supersedes_an_older_one(self) -> None:
        for event in ("workflow_run", "push"):
            for newer_event in ("workflow_run", "push", "schedule", "workflow_dispatch"):
                newer, reason, _ = self.find(
                    event, [_run(101, 11, newer_event)], {101: _jobs("pending")}
                )
                self.assertIsNotNone(newer, (event, newer_event))
                self.assertEqual(newer["id"], 101)
                self.assertIn("#11", reason)

    def test_the_newest_queued_build_deploys(self) -> None:
        # The run at the back of the queue has nothing newer and must deploy.
        newer, reason, fetched = self.find(
            "workflow_run", [_run(99, 9), _run(98, 8)], {99: _jobs(), 98: _jobs()}
        )
        self.assertIsNone(newer)
        self.assertIn("no newer run", reason)
        self.assertEqual(fetched, [])

    def test_only_waiting_build_jobs_count(self) -> None:
        for status in ("pending", "queued", "waiting"):
            self.assertIsNotNone(self.find("push", [_run(101, 11)], {101: _jobs(status)})[0], status)
        # Gated off, already done, or (impossibly, while this run holds the
        # slot) running: none of these will ship the tip later.
        for build in ("completed", "in_progress", None):
            self.assertIsNone(self.find("push", [_run(101, 11)], {101: _jobs(build)})[0], build)

    def test_a_build_whose_gate_has_not_decided_does_not_count(self) -> None:
        # Until deploy-gate finishes, the newer build may still be skipped by
        # its `if`; standing down for it could leave nothing to deploy.
        newer, _, _ = self.find(
            "workflow_run", [_run(101, 11)], {101: _jobs("queued", deploy_gate="in_progress")}
        )
        self.assertIsNone(newer)

    def test_the_newest_candidate_is_checked_first_and_older_ones_never(self) -> None:
        runs = [_run(101, 11), _run(103, 13), _run(102, 12), _run(90, 5), _run(100, 10)]
        newer, _, fetched = self.find(
            "workflow_run", runs, {103: _jobs("completed"), 102: _jobs("pending"), 101: _jobs()}
        )
        self.assertEqual(newer["id"], 102)
        self.assertEqual(fetched, [103, 102])

    def test_runs_on_other_branches_never_supersede(self) -> None:
        newer, _, _ = self.find(
            "push", [_run(101, 11, "workflow_dispatch", branch="feature")], {101: _jobs()}
        )
        self.assertIsNone(newer)

    def test_manual_dispatch_never_stands_down(self) -> None:
        listed = []
        newer, reason = gate.find_superseding_run(
            event="workflow_dispatch", ref=MAIN, run_id=100, run_number=10,
            runs=lambda: listed.append(1) or [_run(101, 11)], jobs_of=lambda _r: _jobs(),
        )
        self.assertIsNone(newer)
        self.assertIn("never stand down", reason)
        self.assertEqual(listed, [], "an exempt run must not call the API")

    def test_schedule_stands_down_only_for_runs_that_cover_retention(self) -> None:
        for newer_event in ("push", "workflow_run"):
            self.assertIsNone(
                self.find("schedule", [_run(101, 11, newer_event)], {101: _jobs()})[0], newer_event
            )
        for newer_event in ("schedule", "workflow_dispatch"):
            self.assertIsNotNone(
                self.find("schedule", [_run(101, 11, newer_event)], {101: _jobs()})[0], newer_event
            )

    def test_unknown_events_and_other_refs_never_stand_down(self) -> None:
        self.assertIsNone(self.find("repository_dispatch", [_run(101, 11)], {101: _jobs()})[0])
        self.assertIsNone(
            self.find("push", [_run(101, 11)], {101: _jobs()}, ref="refs/heads/feature")[0]
        )

    def test_api_failure_deploys(self) -> None:
        class Broken:
            def active_runs(self, workflow: str) -> list[dict]:
                raise OSError("HTTP 502")

        out = gate.check_superseded(
            event="workflow_run", ref=MAIN, run_id=100, run_number=10,
            workflow="dashboard-pages.yml", api=Broken(),  # type: ignore[arg-type]
        )
        self.assertEqual(out["superseded"], "false")
        self.assertIn("HTTP 502", out["reason"])
        out = gate.check_superseded(
            event="workflow_run", ref=MAIN, run_id=100, run_number=10,
            workflow="dashboard-pages.yml", api=None,
        )
        self.assertEqual(out["superseded"], "false")
        self.assertIn("deploying to be safe", out["reason"])

    def test_cli_writes_the_outputs_the_workflow_reads(self) -> None:
        class Api:
            def active_runs(self, workflow: str) -> list[dict]:
                assert workflow == "dashboard-pages.yml"
                return [_run(101, 11, "push")]

            def jobs_of(self, run: int) -> list[dict]:
                return _jobs("pending")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            gate.os.environ, {"GH_TOKEN": "t"}
        ), mock.patch.object(gate, "GitHubApi", lambda *a, **k: Api()):
            out = Path(tmp) / "out.txt"
            gate.main([
                "superseded", "--event", "workflow_run", "--ref", MAIN,
                "--run-id", "100", "--run-number", "10", "--repo", "o/r",
                "--github-output", str(out),
            ])
            outputs = dict(
                line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines()
            )
        self.assertEqual(outputs["superseded"], "true")
        self.assertEqual(outputs["superseded_by"], "101")

    def test_active_runs_pages_and_dedupes(self) -> None:
        api = gate.GitHubApi("o/r", "t")
        calls: list[dict] = []

        def get(path: str, **params):
            calls.append({"path": path, **params})
            if params["status"] == "pending" and params["page"] == 1:
                return {"workflow_runs": [_run(i, i) for i in range(100)]}
            if params["status"] == "pending":
                return {"workflow_runs": [_run(500, 500)]}
            if params["status"] == "in_progress":
                return {"workflow_runs": [_run(1, 1)]}
            return {"workflow_runs": []}

        api.get = get  # type: ignore[method-assign]
        runs = api.active_runs("dashboard-pages.yml")
        self.assertEqual(len(runs), 101)
        self.assertTrue(all(c["branch"] == "main" for c in calls))
        self.assertEqual(
            [c["page"] for c in calls if c["status"] == "pending"], [1, 2]
        )
        self.assertEqual({c["status"] for c in calls}, set(gate.ACTIVE_RUN_STATUSES))


class FingerprintTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        _git(self.repo, "init", "-q")
        for path in (
            "dashboard/index.html",
            "_system/scripts/export_dashboard_d1_seed.py",
            "notes/research.md",
        ):
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"v1 {path}\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "one")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def commit(self, path: str, text: str) -> None:
        (self.repo / path).write_text(text, encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", f"touch {path}")

    def test_unrelated_commit_keeps_the_fingerprint(self) -> None:
        before = gate.fingerprint(cwd=self.repo)
        self.commit("notes/research.md", "v2\n")
        self.assertEqual(gate.fingerprint(cwd=self.repo), before)

    def test_deploy_input_change_moves_the_fingerprint(self) -> None:
        before = gate.fingerprint(cwd=self.repo)
        self.commit("dashboard/index.html", "v2\n")
        after = gate.fingerprint(cwd=self.repo)
        self.assertNotEqual(after, before)
        self.commit("_system/scripts/export_dashboard_d1_seed.py", "v2\n")
        self.assertNotEqual(gate.fingerprint(cwd=self.repo), after)

    def test_fingerprint_is_the_content_not_the_commit(self) -> None:
        before = gate.fingerprint(cwd=self.repo)
        self.commit("dashboard/index.html", "v2\n")
        self.commit("dashboard/index.html", "v1 dashboard/index.html\n")
        self.assertEqual(gate.fingerprint(cwd=self.repo), before)

    def test_absent_inputs_are_stable(self) -> None:
        ids = gate.object_ids(cwd=self.repo)
        self.assertEqual(ids[".github/workflows/dashboard-pages.yml"], "absent")
        self.assertRegex(ids["dashboard"], r"^[0-9a-f]{40}$")

    def test_pinned_history_identity_inputs_move_the_fingerprint(self) -> None:
        for path in (
            "_system/scripts/investor_universe.py",
            "_system/scripts/investor_corpus.py",
            "_system/reference/investors/public_roster.json",
            "_system/reference/investors/manager_aliases.json",
            "_system/reference/investors/historical_filers.json",
        ):
            before = gate.fingerprint(cwd=self.repo)
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            self.commit(path, "verified identity change\n")
            self.assertNotEqual(gate.fingerprint(cwd=self.repo), before, path)


class WorkflowWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = (
            ROOT / ".github" / "workflows" / "dashboard-pages.yml"
        ).read_text(encoding="utf-8")

    def test_pinned_history_identity_changes_trigger_a_release(self) -> None:
        push = self.workflow.split("  push:\n", 1)[1].split(
            "  workflow_dispatch:\n", 1
        )[0]
        for path in (
            "_system/scripts/investor_universe.py",
            "_system/scripts/investor_corpus.py",
            "_system/scripts/build_superinvestor_insights.py",
            "_system/scripts/fund_registry.py",
            "_system/scripts/fund_identity.py",
            "_system/scripts/letter_dedup.py",
            "_system/scripts/letter_date_parser.py",
            "_system/reference/investors/public_roster.json",
            "_system/reference/investors/manager_aliases.json",
            "_system/reference/investors/historical_filers.json",
        ):
            self.assertIn(f'- "{path}"', push)

    def job(self, name: str) -> str:
        match = re.search(
            rf"\n  {re.escape(name)}:\n(.*?)(?=\n  [a-z][a-z0-9-]*:\n|\Z)",
            self.workflow,
            re.S,
        )
        self.assertIsNotNone(match, name)
        return match.group(1)

    @staticmethod
    def code(text: str) -> str:
        return "\n".join(
            line for line in text.splitlines() if not line.strip().startswith("#")
        )

    def test_data_pipeline_persists_changed_warning_state(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "data-pipeline.yml").read_text(
            encoding="utf-8"
        )
        drive_block = workflow.split("\n  drive:\n", 1)[1].split("\n  news:\n", 1)[0]
        intake_full_block = workflow.split("\n  intake-full:\n", 1)[1].split(
            "\n  technicals:\n", 1
        )[0]
        self.assertIn("id: google_creds", drive_block)
        self.assertNotIn("id: google_creds", intake_full_block)
        self.assertIn("Commit updated intake report", workflow)
        self.assertIn("steps.import.outputs.report_changed == 'true'", workflow)
        self.assertIn("GITHUB_STEP_SUMMARY", workflow)
        self.assertIn("::error::Drive Intake cannot run", workflow)
        self.assertIn("steps.rebuild.conclusion == 'success'", workflow)
        self.assertGreaterEqual(workflow.count("always() &&"), 3)

    def test_gate_covers_workflow_run_and_schedule(self) -> None:
        gate_job = self.job("deploy-gate")
        self.assertIn(
            "github.event_name == 'workflow_run' || github.event_name == 'schedule'",
            gate_job,
        )
        self.assertIn("workflow_run_deploy_gate.py fingerprint", gate_job)
        self.assertIn("workflow_run_deploy_gate.py decide", gate_job)
        self.assertIn("lookup-only: true", gate_job)
        self.assertIn(
            "needs.deploy-gate.outputs.should_deploy == 'true'", self.job("build")
        )

    def test_gate_and_recheck_compare_against_the_last_deploy(self) -> None:
        # Restore the NEWEST last-deployed entry (prefix match), then compare.
        for name in ("deploy-gate", "build"):
            body = self.job(name)
            self.assertRegex(
                body,
                r"path: \.deploy-gate-last\n\s+key: dashboard-deploy-last-v1-\$\{\{ github\.run_id \}\}"
                r"-\$\{\{ github\.run_attempt \}\}\n\s+restore-keys: dashboard-deploy-last-v1-\n",
                name,
            )
            self.assertIn("--last-file .deploy-gate-last/fingerprint", body, name)
            self.assertNotIn("--synced-hit", body, name)
            self.assertNotIn("dashboard-deploy-synced-v1-", body, name)
            # And, separately, what the site last SHIPPED.
            self.assertRegex(
                body,
                r"path: \.deploy-gate-shipped\n\s+key: dashboard-deploy-shipped-v1-\$\{\{ github\.run_id \}\}"
                r"-\$\{\{ github\.run_attempt \}\}\n\s+restore-keys: dashboard-deploy-shipped-v1-\n",
                name,
            )
            self.assertIn("--shipped-file .deploy-gate-shipped/fingerprint", body, name)

    def test_shipped_is_recorded_even_when_d1_was_deferred(self) -> None:
        build = self.job("build")
        saved = re.search(
            r"if: (.*)\n\s+uses: actions/cache/save@v4\n\s+with:\n\s+path: \.deploy-gate-shipped\n"
            r"\s+key: dashboard-deploy-shipped-v1-",
            build,
        )
        self.assertIsNotNone(saved)
        self.assertIn("steps.proceed.outputs.should_deploy == 'true'", saved.group(1))
        self.assertNotIn("d1_deferred", saved.group(1))
        self.assertIn(
            "printf '%s' \"$FINGERPRINT\" > .deploy-gate-shipped/fingerprint", build
        )

    def test_darwin_is_not_a_trigger(self) -> None:
        # WS7 deleted the Darwin Portfolio Refresh workflow.
        self.assertNotIn("Darwin Portfolio Refresh", self.workflow)

    def test_cancelled_runs_do_not_deploy(self) -> None:
        for name in ("build", "oauth-proxy"):
            body = self.code(self.job(name))
            self.assertIn("!cancelled() &&", body, name)
            self.assertNotIn("always()", body, name)

    def test_deploys_serialize_without_killing_one_mid_flight(self) -> None:
        header = self.code(self.workflow.split("\njobs:\n", 1)[0])
        self.assertNotRegex(header, r"(?m)^concurrency:")
        build = self.job("build")
        # queue: max stays: D1 maintenance shares this group and must not be
        # displaced; stale builds stand down instead of being cancelled.
        self.assertRegex(
            build,
            r"concurrency:\n\s+group: dashboard-deploy\n\s+cancel-in-progress: false\n\s+queue: max\n",
        )

    def test_a_queued_build_stands_down_first_for_a_newer_queued_one(self) -> None:
        build = self.job("build")
        steps = build.split("    steps:\n", 1)[1]
        stand_down = steps.index("workflow_run_deploy_gate.py superseded")
        self.assertLess(stand_down, steps.index("free-disk-space"))
        self.assertLess(stand_down, steps.index("ci_checkout_workspace.sh \""))
        self.assertIn("GH_TOKEN: ${{ github.token }}", steps[:stand_down])
        bootstrap = steps.split("- name:", 1)[0]
        self.assertIn("_system/scripts/workflow_run_deploy_gate.py", bootstrap)
        self.assertRegex(self.workflow, r"(?m)^permissions:\n(?:  .*\n)*  actions: read\n")

    def test_the_build_recheck_covers_pushes_like_the_gate(self) -> None:
        build = self.job("build")
        for step_id in ("last", "shipped", "deferred"):
            condition = re.search(rf"id: {step_id}\n\s+if: (.*)\n", build).group(1)
            self.assertIn("github.event_name == 'push'", condition, step_id)
            self.assertIn("steps.supersede.outputs.superseded != 'true'", condition, step_id)

    def test_last_deploy_is_recorded_only_when_d1_was_not_deferred(self) -> None:
        build = self.job("build")
        saved = re.search(
            r"if: (.*)\n\s+uses: actions/cache/save@v4\n\s+with:\n\s+path: \.deploy-gate-last\n"
            r"\s+key: dashboard-deploy-last-v1-\$\{\{ github\.run_id \}\}-\$\{\{ github\.run_attempt \}\}\n",
            build,
        )
        self.assertIsNotNone(saved)
        self.assertIn("steps.cloudflare.outputs.d1_deferred != 'true'", saved.group(1))
        # Every deploy that ships records it, dispatches included (the re-check
        # restore is skipped for them, so the directory must be created).
        self.assertIn(
            "mkdir -p .deploy-gate-marker .deploy-gate-last .deploy-gate-shipped", build
        )
        self.assertIn(
            "printf '%s' \"$FINGERPRINT\" > .deploy-gate-last/fingerprint", build
        )

    def test_deferral_fails_the_job_after_pages_and_alerts_slack(self) -> None:
        build = self.job("build")
        deploy_at = build.index("uses: ./.github/actions/deploy-cloudflare-dashboard")
        alert_at = build.index("d1_alert.py")
        self.assertLess(deploy_at, alert_at)
        tail = build[alert_at:]
        self.assertIn(
            "SLACK_WEBHOOK_URL: ${{ secrets.SLACK_WEBHOOK_URL }}", build[deploy_at:]
        )
        self.assertIn("exit 1", tail)

    def test_schedule_moved_off_the_quarter_hour(self) -> None:
        cron = re.search(r'cron: "([^"]+)"', self.workflow).group(1)
        minute, hour = cron.split()[:2]
        self.assertNotIn(int(minute), (0, 15, 30, 45))
        self.assertLessEqual(int(hour), 3)  # still soon after the 00:00 UTC reset

    def test_drive_intake_tests_are_wired_into_ci(self) -> None:
        workflow = (
            ROOT / ".github" / "workflows" / "ci-bootstrap-smoke.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("drive-intake:", workflow)
        self.assertIn("_system.scripts.test_import_drive_intake", workflow)
        self.assertIn("_system.scripts.test_materialize_drive_credentials", workflow)
        self.assertIn("_system.scripts.test_workflow_run_deploy_gate", workflow)


if __name__ == "__main__":
    unittest.main()
