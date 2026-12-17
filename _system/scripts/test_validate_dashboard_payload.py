#!/usr/bin/env python3
"""Regression tests for dashboard payload shape and GitHub size limits."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "_system" / "scripts"))

from validate_dashboard_data import (  # noqa: E402
    DATA_PATH,
    GITHUB_HARD_LIMIT_BYTES,
    insight_shard_size_errors,
    is_ignored_build_output,
    resolve_payload_path,
)


class DashboardPayloadTests(unittest.TestCase):
    def test_insight_size_limit_is_per_shard(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("validate_dashboard_data.GITHUB_HARD_LIMIT_BYTES", 10):
            paths = [Path(tmp) / name for name in ("letters.json", "events.json")]
            for path in paths:
                path.write_bytes(b"123456")
            self.assertEqual(insight_shard_size_errors(paths), [])
            paths[1].write_bytes(b"1234567890")
            errors = insight_shard_size_errors(paths)
            self.assertEqual(len(errors), 1)
            self.assertIn("events.json", errors[0])

    def test_published_payload_under_github_limit(self):
        # Local dashboard_data.json is an ignored build intermediate. Enforce
        # the Git limit on the shipped entry point and any tracked monolith.
        path = resolve_payload_path(deploy_only=True)
        self.assertTrue(path.exists(), "core.json missing")
        if DATA_PATH.exists() and not is_ignored_build_output(DATA_PATH):
            self.assertLess(DATA_PATH.stat().st_size, GITHUB_HARD_LIMIT_BYTES)
        size = path.stat().st_size
        self.assertLess(
            size,
            GITHUB_HARD_LIMIT_BYTES,
            f"{path.name} is {size / (1024 * 1024):.1f}MB",
        )

    def test_dashboard_data_does_not_embed_insights(self):
        payload = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        self.assertNotIn("insights", payload)
        self.assertEqual(
            (payload.get("insights_ref") or {}).get("path"),
            "dashboard/data/insights/manifest.json",
        )

    def test_deploy_only_prefers_the_payload_the_spa_boots_from(self):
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

    def test_full_build_validation_still_prefers_the_monolith(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            monolith = root / "dashboard_data.json"
            core = root / "core.json"
            monolith.write_text("{}", encoding="utf-8")
            core.write_text("{}", encoding="utf-8")
            self.assertEqual(
                resolve_payload_path(monolith=monolith, core=core, deploy_only=False),
                monolith,
            )


if __name__ == "__main__":
    raise SystemExit(unittest.main())
