#!/usr/bin/env python3
"""Canonical fund resolution for superinvestor letters.

Replaces filename-derived fund identity with a stable ``fund_id`` so the same
fund reconciles across quarters, and parses the real letter date instead of
relying on file mtime.

Resolution order for each letter file:
  1. Curated override in ``funds.json`` whose ``filename_patterns`` match.
  2. Deterministic normalization of the filename (strip date/quarter/boilerplate
     tokens, slugify) -> stable ``fund_id`` + cleaned display name.

Unresolved-to-curation files are still grouped deterministically by the
normalized slug and recorded in ``funds_unresolved.json`` for one-time review.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "_system" / "scripts"))
from fund_identity import FIRM_WORDS  # noqa: E402
from vault_paths import letters_root  # noqa: E402

LETTERS_ROOT = letters_root()
FUNDS_PATH = LETTERS_ROOT / "funds.json"
UNRESOLVED_PATH = LETTERS_ROOT / "funds_unresolved.json"
OVERRIDES_PATH = LETTERS_ROOT / "letters_date_overrides.json"
FALLBACK_OVERRIDES_PATH = ROOT / "_system" / "reference" / "letter_date_overrides.json"

MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
QUARTER_END = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
MIN_SANE_YEAR = 1990
OCR_YEAR_RE = re.compile(r"\b20\s+1\s+1\b")
OCR_YEAR_RE2 = re.compile(r"\bfourth quarter of 201\s+1\b", re.I)

# tokens stripped from filenames to derive a stable fund slug
_BOILERPLATE = re.compile(
    r"\b(letter|letters|investor|investors|quarterly|quarter|update|updates|commentary|"
    r"comment|factsheet|fact|sheet|tear|newsletter|news|memo|review|report|final|draft|"
    r"vol|volume|compact|presentation|deck|fund|capital|partners|management|mgmt|lp|llc|"
    r"ltd|inc|the|and|copy|pdf|q[1-4]|[1-4]q|fy|h[12]|annual|mid|year)\b",
    re.I,
)
_DATE_TOKENS = re.compile(
    r"(?:19|20)\d{2}\s*q[1-4]|[1-4]q\s*(?:19|20)\d{2}|"
    r"\b(?:19|20)\d{2}\b|\b\d{1,2}[._/\-]\d{1,2}[._/\-]\d{2,4}\b|\b\d{1,2}[._/\-]\d{2,4}\b|"
    r"\b(?:" + "|".join(MONTHS) + r")\b|\b\d{2}\b",
    re.I,
)


def load_json(path: Path):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return s or "unknown-fund"


def _drop_own_initials(name: str) -> str:
    """Drop a firm's initials when its name follows them.

    "ABC Alder Birch Capital" and "ACM Alder Capital" are the firms the words
    name. The last letter may stand for a word the file name leaves out, such
    as Management. One of the words must be a firm's, so that a fund known by
    its letters keeps them in front of an ordinary title.
    """
    first, *rest = name.split() or [""]
    if not re.fullmatch(r"[A-Z]{3,5}", first):
        return name
    for count in (len(first), len(first) - 1):
        spelled = rest[:count]
        initials = "".join(word[0] for word in spelled).upper()
        if initials == first[:count] and FIRM_WORDS & {word.lower() for word in spelled}:
            return " ".join(rest)
    return name


def normalize_fund_key(stem: str) -> tuple[str, str]:
    """Return (fund_id, display_name) from a raw filename stem."""
    s = _drop_own_initials(stem.replace("_", " ").replace("-", " "))
    s = re.sub(r"\(.*?\)", " ", s)  # drop parentheticals like (1), (Prospect)
    s = _DATE_TOKENS.sub(" ", s)  # drop dates / years / quarters
    s = _BOILERPLATE.sub(" ", s)  # drop boilerplate words
    s = re.sub(r"\b\d+\b", " ", s)  # drop stray numbers
    s = re.sub(r"\s+", " ", s).strip()
    tokens = [t for t in s.split() if len(t) > 1]
    if not tokens:
        # fall back to first alpha chunk of original stem
        alpha = re.sub(r"[^a-zA-Z ]+", " ", stem).split()
        tokens = alpha[:2] or ["unknown"]
    display = " ".join(w.capitalize() for w in tokens[:4])
    fund_id = slugify(" ".join(tokens[:4]))
    return fund_id, display


_COMPACT_QUARTER_TOKEN = re.compile(
    r"(?i)(?:(?:19|20)\d{2}\s*q[1-4]|[1-4]q\s*(?:19|20)\d{2})"
)


def canonicalize_fund_identity(
    fund_id: str | None, fund: str | None
) -> tuple[str, str]:
    """Collapse legacy quarter-stamped identities into one stable fund.

    Older letter imports allowed compact tokens such as ``2016q2`` and
    ``3q2024`` to leak into both the id and display label.  Those records are
    otherwise valid, so normalize them at read time as well as during future
    imports.  Non-quarter fund identities pass through unchanged.
    """
    raw_id = str(fund_id or "").strip()
    raw_name = str(fund or "").strip()
    if not (
        _COMPACT_QUARTER_TOKEN.search(raw_id) or _COMPACT_QUARTER_TOKEN.search(raw_name)
    ):
        stable_id = raw_id or slugify(raw_name)
        return stable_id, raw_name or stable_id

    clean_id = _COMPACT_QUARTER_TOKEN.sub("-", raw_id)
    clean_id = re.sub(r"[-_. ]+", "-", clean_id).strip("-")
    clean_name = _COMPACT_QUARTER_TOKEN.sub(" ", raw_name)
    clean_name = re.sub(r"[-_. ]+", " ", clean_name).strip()
    stable_id = slugify(clean_id or clean_name)
    display = clean_name or re.sub(r"[-_]+", " ", stable_id).strip().title()
    return stable_id, display


from letter_date_parser import (  # noqa: E402
    load_date_overrides,
    parse_letter_date_with_confidence,
    sanity_year,
)


def date_overrides_path() -> Path:
    if OVERRIDES_PATH.exists():
        return OVERRIDES_PATH
    return FALLBACK_OVERRIDES_PATH


def letter_date_overrides() -> list[dict]:
    return load_date_overrides(date_overrides_path())


def parse_letter_date(
    stem: str, text: str | None, quarter: str | None
) -> tuple[str | None, str]:
    """Return (iso_date, source)."""
    iso, source, _conf = parse_letter_date_with_confidence(
        stem, text, quarter, overrides=letter_date_overrides()
    )
    return iso, source


def quarter_from_path(path: Path) -> str | None:
    for part in path.parts:
        if re.match(r"20\d{2}Q[1-4]", part, re.I):
            return part.upper()
    return None


STEM_QUARTER_RE = re.compile(
    r"\b(20\d{2})\s*Q([1-4])\b|\bQ([1-4])\s*['']?(20\d{2})\b|\b([1-4])Q\s*(20\d{2})\b",
    re.I,
)


def parse_quarter_from_stem(stem: str) -> str | None:
    text = stem.replace("_", " ").replace("-", " ")
    m = STEM_QUARTER_RE.search(text)
    if not m:
        return None
    if m.group(1) and m.group(2):
        q = f"{m.group(1)}Q{m.group(2)}"
    elif m.group(3) and m.group(4):
        q = f"{m.group(4)}Q{m.group(3)}"
    elif m.group(5) and m.group(6):
        q = f"{m.group(6)}Q{m.group(5)}"
    else:
        return None
    if re.match(r"20\d{2}Q[1-4]", q, re.I) and sanity_year(int(q[:4])) is None:
        return None
    return q.upper()


def _quarter_from_date(iso: str | None) -> str | None:
    if not iso:
        return None
    try:
        d = datetime.strptime(iso, "%Y-%m-%d").date()
    except ValueError:
        return None
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def _date_source_is_specific(date_source: str) -> bool:
    return date_source in ("filename", "content", "override") or date_source.startswith(
        ("filename_", "content_")
    )


def resolve_quarter(
    path: Path,
    stem: str,
    iso_date: str | None,
    date_source: str,
) -> str | None:
    folder_q = quarter_from_path(path)
    stem_q = parse_quarter_from_stem(stem)
    date_q = _quarter_from_date(iso_date)
    if iso_date:
        try:
            year = int(iso_date[:4])
        except ValueError:
            year = None
        if sanity_year(year) is None and folder_q:
            return folder_q
    if date_q and (date_source == "override" or date_source.startswith("filename")):
        return date_q
    if stem_q:
        return stem_q
    if folder_q:
        return folder_q
    if _date_source_is_specific(date_source) and date_q:
        if sanity_year(int(date_q[:4])) is not None:
            return date_q
    if date_q and sanity_year(int(date_q[:4])) is not None:
        return date_q
    return folder_q


class FundResolver:
    def __init__(
        self, *, funds_path: Path | None = None, overrides_path: Path | None = None
    ) -> None:
        cfg = load_json(funds_path or FUNDS_PATH) or {}
        self._date_overrides = (
            load_date_overrides(overrides_path) if overrides_path is not None else None
        )
        raw = cfg.get("funds") if isinstance(cfg, dict) else None
        self.funds: list[dict] = raw if isinstance(raw, list) else []
        self._compiled = [
            (f, [re.compile(p, re.I) for p in (f.get("filename_patterns") or [])])
            for f in self.funds
        ]
        self.unresolved: dict[str, dict] = {}

    def resolve(self, path: Path, text: str | None = None) -> dict:
        stem = path.stem
        quarter = quarter_from_path(path)
        iso_date, date_source, date_confidence = parse_letter_date_with_confidence(
            stem,
            text,
            quarter,
            overrides=self._date_overrides
            if self._date_overrides is not None
            else letter_date_overrides(),
        )

        # 1. curated override
        for fund, patterns in self._compiled:
            if any(p.search(stem) for p in patterns):
                return {
                    "fund_id": fund["fund_id"],
                    "fund": fund.get("fund") or fund["fund_id"],
                    "manager": fund.get("manager", ""),
                    "strategy": fund.get("strategy", ""),
                    "maps_to_persona": fund.get("persona_map")
                    or fund.get("maps_to_persona")
                    or [],
                    "letter_date": iso_date,
                    "date_source": date_source,
                    "date_confidence": date_confidence,
                    "quarter": resolve_quarter(path, stem, iso_date, date_source),
                    "resolution": "curated",
                }

        # 2. deterministic normalization
        fund_id, display = normalize_fund_key(stem)
        self.unresolved.setdefault(
            fund_id,
            {"fund_id": fund_id, "fund": display, "examples": []},
        )
        ex = self.unresolved[fund_id]["examples"]
        if len(ex) < 5 and stem not in ex:
            ex.append(stem)
        return {
            "fund_id": fund_id,
            "fund": display,
            "manager": "",
            "strategy": "",
            "maps_to_persona": [],
            "letter_date": iso_date,
            "date_source": date_source,
            "date_confidence": date_confidence,
            "quarter": resolve_quarter(path, stem, iso_date, date_source),
            "resolution": "normalized",
        }

    def write_unresolved(self) -> None:
        payload = {
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "note": "Funds grouped by normalized filename slug. Promote real funds into funds.json with filename_patterns + manager + persona_map.",
            "count": len(self.unresolved),
            "funds": sorted(self.unresolved.values(), key=lambda x: x["fund_id"]),
        }
        UNRESOLVED_PATH.write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8"
        )
