from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from _system.scripts.validate_dashboard_data import (
    is_ignored_build_output,
    repository_file_exists,
    resolve_payload_path,
    retained_event_count_issue,
)


class RepositoryFileExistsTests(unittest.TestCase):
    def run_git(self, root: Path, *args: str) -> None:
        subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def test_git_size_scope_includes_unignored_and_force_staged_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.run_git(root, "init")
            (root / ".gitignore").write_text("/dashboard_data.json\n/insights.json\n", encoding="utf-8")
            for name in ("dashboard_data.json", "insights.json"):
                path = root / name
                path.write_text("{}", encoding="utf-8")
                self.assertTrue(is_ignored_build_output(path, root))
                self.run_git(root, "add", "-f", name)
                self.assertFalse(is_ignored_build_output(path, root))
            eligible = root / "ticker-shard.json"
            eligible.write_text("{}", encoding="utf-8")
            self.assertFalse(is_ignored_build_output(eligible, root))

    def test_tracked_sparse_file_counts_as_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.run_git(root, "init")
            self.run_git(root, "config", "user.name", "CI Test")
            self.run_git(root, "config", "user.email", "ci@example.test")
            report = root / "ABC" / "third-party-analyses" / "activist_reports" / "report.htm"
            report.parent.mkdir(parents=True)
            report.write_text("report", encoding="utf-8")
            self.run_git(root, "add", ".")
            self.run_git(root, "commit", "-m", "fixture")
            report.unlink()

            self.assertFalse(repository_file_exists(root, report.relative_to(root).as_posix()))

            self.run_git(root, "config", "core.sparseCheckout", "true")
            self.assertTrue(repository_file_exists(root, report.relative_to(root).as_posix()))

    def test_untracked_sparse_file_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.run_git(root, "init")
            self.run_git(root, "config", "core.sparseCheckout", "true")
            self.assertFalse(repository_file_exists(root, "ABC/missing-report.htm"))


class ResolvePayloadPathTests(unittest.TestCase):
    def test_deploy_only_falls_back_to_core_when_monolith_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            monolith = root / "dashboard_data.json"
            core = root / "core.json"
            core.write_text("{}", encoding="utf-8")
            self.assertEqual(
                resolve_payload_path(monolith=monolith, core=core, deploy_only=True),
                core,
            )

    def test_full_checkout_still_requires_monolith(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            monolith = root / "dashboard_data.json"
            core = root / "core.json"
            core.write_text("{}", encoding="utf-8")
            self.assertIsNone(
                resolve_payload_path(monolith=monolith, core=core, deploy_only=False)
            )

    def test_deploy_only_prefers_core_even_when_monolith_is_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            monolith = root / "dashboard_data.json"
            core = root / "core.json"
            monolith.write_text("{}", encoding="utf-8")
            core.write_text("{}", encoding="utf-8")
            self.assertEqual(
                resolve_payload_path(monolith=monolith, core=core, deploy_only=True),
                core,
            )


class RetainedEventCountTests(unittest.TestCase):
    def test_matching_count_is_not_a_problem(self) -> None:
        self.assertIsNone(
            retained_event_count_issue({"retained_event_count": 1549}, 1549, deploy_only=True)
        )

    def test_stale_count_stays_an_error_in_a_full_validation(self) -> None:
        self.assertEqual(
            retained_event_count_issue({"retained_event_count": 1539}, 1549, deploy_only=False),
            (
                "error",
                "event triage retained_event_count does not match events list (1539 vs 1549)",
            ),
        )

    def test_deploy_only_validation_warns_instead_of_failing_the_run(self) -> None:
        self.assertEqual(
            retained_event_count_issue({"retained_event_count": 1539}, 1549, deploy_only=True),
            (
                "warning",
                "event triage retained_event_count does not match events list (1539 vs 1549)",
            ),
        )


if __name__ == "__main__":
    unittest.main()
