import json
import sqlite3
import unittest

from deploy.lightsail.release_check import release_status
from deploy.lightsail.verify_discovery import verify_discovery


COMMIT = "a" * 40
RUNS_URL = (
    "/actions/workflows/reverse-split-live.yml/runs"
    f"?branch=main&head_sha={COMMIT}&per_page=30"
)


def run(run_id, **changes):
    return dict(
        id=run_id,
        run_attempt=2,
        head_sha=COMMIT,
        head_branch="main",
        event="repository_dispatch",
        status="completed",
        conclusion="success",
    ) | changes


def job(**changes):
    return dict(name="deploy", head_sha=COMMIT, status="completed", conclusion="success") | changes


class ReleaseCheckTest(unittest.TestCase):
    def test_rollout_evidence_requires_the_exact_post_restart_heartbeat(self):
        start, observed, now = ("2026-12-04T01:30:00Z", "2026-12-04T01:31:00Z", "2026-12-04T01:33:00Z")
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE rs_state(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
            states = {
                "shadow_runtime": {"pipeline_commit": COMMIT, "status": "running", "heartbeat_at": observed},
                "split_terms_approval_policy": "rs_exact_issuer_exchange_terms.v1",
                "split_newsroom:OPNW": {"status": "ok", "checked_at": observed},
                "split_newsroom:YMAT": {"status": "ok", "checked_at": "2026-12-04T01:29:00Z"},
            }
            db.executemany("INSERT INTO rs_state VALUES(?,?)", ((key, json.dumps(value)) for key, value in states.items()))
            result = verify_discovery(db, COMMIT, start, now)
            self.assertTrue(result["collector_verified"])
            self.assertEqual(result["automatic_terms_policy"], states["split_terms_approval_policy"])
            self.assertEqual(result["sources"]["OPNW"], "ok")
            self.assertEqual(result["sources"]["YMAT"], "awaiting_post_restart_poll")
            mismatch = verify_discovery(db, "b" * 40, start, now)
            self.assertFalse(mismatch["collector_verified"])
            self.assertIsNone(mismatch["automatic_terms_policy"])

    def test_successful_dispatch_checks_the_exact_deploy_job(self):
        responses = {
            RUNS_URL: {"workflow_runs": [run(99), run(98)]},
            "/actions/runs/99/attempts/2/jobs?per_page=30": {"jobs": [job(conclusion="skipped")]},
            "/actions/runs/98/attempts/2/jobs?per_page=30": {"jobs": [job()]},
        }
        self.assertEqual(release_status(COMMIT, responses.pop), "success")
        self.assertFalse(responses)

    def test_ignores_non_release_runs_and_requires_deploy_success(self):
        responses = {
            RUNS_URL: {"workflow_runs": [
                run(99, head_sha="b" * 40), run(98, head_branch="other"),
                run(97, event="schedule"), run(96, conclusion="failure"),
                run(95, event="push"),
            ]},
            "/actions/runs/95/attempts/2/jobs?per_page=30": {
                "jobs": [job(head_sha="b" * 40), job(conclusion="failure"), job(name="collect")]
            },
        }
        self.assertNotEqual(release_status(COMMIT, responses.pop), "success")
        self.assertFalse(responses)
