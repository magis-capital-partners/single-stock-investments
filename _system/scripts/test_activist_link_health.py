"""Offline checks for rotating publisher probes on the activist feed."""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import activist_link_health as links  # noqa: E402


class LinkBudgetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(mock.patch.object(links, "CACHE_PATH", Path(directory.name) / "health.json"))
        self.enterContext(mock.patch.object(links, "_now", return_value=datetime(2026, 12, 15, tzinfo=timezone.utc)))
        self.enterContext(mock.patch.dict(os.environ, {"ACTIVIST_LINK_BUDGET_SECONDS": "20"}))

    def test_rotation_reuses_cache_without_renewing_deferred_checks(self):
        oldest = {"ok": False, "status": 404, "checked_at": "2026-11-01T00:00:00Z"}
        fresh = {"ok": True, "status": 200, "checked_at": "2026-12-14T00:00:00Z"}
        links._save_cache({"a": {**oldest, "checked_at": "2026-11-02T00:00:00Z"}, "b": oldest, "c": fresh})
        urls = ["a", "b", "c", "d", "d"]
        with mock.patch.object(links, "check_url", return_value={"ok": True, "status": 200}) as probe:
            with mock.patch.object(links.time, "monotonic", side_effect=[0, 0, 5, 5]):
                results = links.check_links(urls, enabled=True)
            probe.assert_called_once_with("d")
            self.assertEqual(results["c"], fresh)
            self.assertIsNone(results["b"]["checked_at"])
            self.assertIsNone(results["b"]["ok"])
            self.assertEqual(links._load_cache()["b"], oldest)
            probe.reset_mock()
            with mock.patch.object(links.time, "monotonic", side_effect=[0, 0, 6]):
                links.check_links(urls, enabled=True)
            probe.assert_called_once_with("b")

    def test_only_confirmed_missing_links_are_dead(self):
        for status in [401, 403, 429, 502, None, 404, 410, 200]:
            with self.subTest(status=status), mock.patch.object(links, "_request_status", return_value=status):
                expected = False if status in (404, 410) else True if status == 200 else None
                self.assertIs(links.check_url("url")["ok"], expected)

    def test_cached_denial_and_disabled_checks_remain_unknown(self):
        links._save_cache({"a": {"ok": False, "status": 403, "checked_at": "2026-12-14T00:00:00Z"}})
        with mock.patch.object(links, "check_url") as probe:
            self.assertIsNone(links.check_links(["a"], enabled=False)["a"]["ok"])
            probe.assert_not_called()

    def test_transient_failure_retried_after_one_day(self):
        links._save_cache({"a": {"ok": None, "status": 429, "checked_at": "2026-12-14T00:00:00Z"}})
        with mock.patch.object(links, "check_url", return_value={"ok": True, "status": 200}) as probe:
            self.assertTrue(links.check_links(["a"], enabled=True)["a"]["ok"])
            probe.assert_called_once_with("a")
