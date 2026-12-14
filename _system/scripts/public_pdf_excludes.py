"""Filenames that must stay out of public repo catalogs.

Drive filename index rebuilds and the Manager Meetings sync rewrite their
reports from Drive or the research vault. These names are skipped so a
later run does not publish them again.
"""
from __future__ import annotations

from pathlib import Path

EXCLUDED_PUBLIC_PDF_NAMES = frozenset({"2026-04-17_accelsius.pdf"})


def is_excluded_public_pdf(name: str) -> bool:
    return Path(str(name or "")).name.lower() in EXCLUDED_PUBLIC_PDF_NAMES
