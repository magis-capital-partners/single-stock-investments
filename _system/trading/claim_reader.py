"""Read-only validation of shared account symbol claims."""

from datetime import datetime, timezone
import re


class SafetyError(ValueError):
    pass


def timestamp(value):
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError("timezone missing")
        return result.astimezone(timezone.utc)
    except (TypeError, ValueError) as exc:
        raise SafetyError("timezone-aware clock required") from exc


SCHEMA = "ib_account_symbol_claims.v1"
SYMBOL = re.compile(r"[A-Z][A-Z0-9.]{0,11}")


def _validate(data, system=None):
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise SafetyError("symbol claims schema mismatch")
    if system is not None and data.get("system") != system:
        raise SafetyError("symbol claims belong to another system")
    timestamp(data.get("generated_at"))
    claims = data.get("claims")
    if not isinstance(claims, dict):
        raise SafetyError("symbol claims must be an object")
    for symbol, row in claims.items():
        if not SYMBOL.fullmatch(symbol) or not isinstance(row, dict):
            raise SafetyError("invalid claimed symbol")
        timestamp(row.get("claimed_at"))
        if row.get("release_after") is not None:
            timestamp(row["release_after"])
    return data


def active(row, now):
    release = row.get("release_after")
    return release is None or timestamp(now) < timestamp(release)
