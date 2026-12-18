"""Shared date, cache-independent storage and numeric helpers."""

from __future__ import annotations

import json
import math
import os
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import exchange_calendars
import yaml

ROOT = Path(__file__).resolve().parent
DASHBOARD_FEED = ROOT.parent / "dashboard/data/spac_tracker.json"
ET = ZoneInfo("America/New_York")
UTC = timezone.utc
SEC_AGENT = "Magis research drewgoldman01@gmail.com"


def iso_time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_timestamp(value: str) -> datetime:
    value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("A timestamp must include its UTC offset")
    return value


def number(value):
    """Parse numeric source data without turning missing, Boolean or nonfinite values into numbers."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(str(value).replace(",", "").strip())
    except (ValueError, TypeError):
        return None
    return parsed if math.isfinite(parsed) else None


@lru_cache(maxsize=1)
def calendar():
    return exchange_calendars.get_calendar("XNYS", start="2009-01-01", end="2040-12-31")


def is_session(day: str) -> bool:
    return calendar().is_session(day)


def session_close(day: str) -> datetime:
    return calendar().session_close(day).to_pydatetime()


def session_offset(day: str, count: int) -> str:
    session = calendar().date_to_session(day, direction="previous")
    return calendar().session_offset(session, count).date().isoformat()


def sessions_elapsed(first: str, last: str) -> int:
    if date.fromisoformat(first) > date.fromisoformat(last):
        return -1
    return len(calendar().sessions_in_range(first, last)) - int(is_session(first))


def latest_session(now: datetime) -> str:
    today = now.astimezone(ET).date().isoformat()
    if is_session(today) and now < session_close(today):
        return session_offset(today, -1)
    return session_offset(today, 0)


def load_config(path: Path) -> dict:
    defaults = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError(f"Expected configuration mapping in {path}")  # noqa: TRY004
    for key, value in config.items():
        if key not in defaults:
            raise ValueError(f"Unknown SPAC config key: {key}")
        if key in {"borrow", "costs", "paid_feed", "sponsor", "s1_close_adjustments"}:
            if not isinstance(value, dict):
                raise ValueError(f"{key} must contain a mapping")
            defaults[key].update(value)
        else:
            defaults[key] = value
    if defaults["paid_feed"]["enabled"] or defaults["deferred_strategies_enabled"]:
        raise ValueError("This build supports public feeds and S1, S2, S5 only")
    if defaults["s1_entry_variant"] not in {
        "bca",
        "s4_effective",
        "post_redemption_deadline",
    }:
        raise ValueError("Invalid s1_entry_variant")
    if defaults["sponsor"]["grouping_method"] not in {
        "name-series",
        "prospectus-sponsor",
    }:
        raise ValueError("Invalid sponsor.grouping_method")
    if not isinstance(defaults["sponsor"]["groups"], dict):
        raise ValueError("sponsor.groups must map CIKs to group names")  # noqa: TRY004
    defaults["sponsor"]["groups"] = {
        str(cik).zfill(10): str(group)
        for cik, group in defaults["sponsor"]["groups"].items()
        if group
    }
    days = defaults["s5_entry_days"]
    if len(days) != 2 or not 1 <= days[0] <= days[1]:
        raise ValueError(
            "s5_entry_days must be an increasing pair of positive session counts"
        )
    return defaults


def json_text(value) -> str:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        + "\n"
    )


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def atomic_bytes(path: Path, value: bytes, *, once: bool = False) -> bool:
    """Publish only a complete file. A concurrent writer cannot replace a vintage."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(value)
        if once:
            try:
                os.link(temp, path)
            except FileExistsError:
                return False
        else:
            temp.replace(path)
        return True
    finally:
        temp.unlink(missing_ok=True)


def write_json(path: Path, value, *, once=False) -> bool:
    return atomic_bytes(path, json_text(value).encode("utf-8"), once=once)


@contextmanager
def lock_file(path: Path):
    """Exclusive process lock released by the OS even after a failed run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError(f"Another SPAC run is using {path.parent}") from exc
        yield
