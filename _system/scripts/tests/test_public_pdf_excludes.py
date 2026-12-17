"""The public catalogs must not republish one excluded research-note filename."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from build_drive_filename_index import merge_rows  # noqa: E402
from public_pdf_excludes import is_excluded_public_pdf  # noqa: E402


class PublicPdfExcludeTests(unittest.TestCase):
    def test_exact_filename_is_excluded(self) -> None:
        self.assertTrue(is_excluded_public_pdf("2026-04-17_Accelsius.pdf"))
        self.assertTrue(is_excluded_public_pdf("notes/2026-04-17_Accelsius.pdf"))
        self.assertFalse(is_excluded_public_pdf("2026-04-17_Other.pdf"))

    def test_filename_index_merge_drops_the_excluded_name(self) -> None:
        merged = merge_rows(
            [
                {
                    "name": "2026-04-17_Accelsius.pdf",
                    "webViewLink": "https://example.invalid/excluded",
                    "id": "excluded",
                    "source": "drive_api",
                },
                {
                    "name": "kept.pdf",
                    "webViewLink": "https://example.invalid/kept",
                    "id": "kept",
                    "source": "drive_api",
                },
            ]
        )
        self.assertNotIn("2026-04-17_accelsius.pdf", merged)
        self.assertEqual(list(merged), ["kept.pdf"])

    def test_manager_meeting_scan_uses_the_same_exclude(self) -> None:
        text = (SCRIPTS / "sync_manager_meetings_drive.py").read_text(encoding="utf-8")
        self.assertIn("if is_excluded_public_pdf(pdf.name):", text)


if __name__ == "__main__":
    unittest.main()
