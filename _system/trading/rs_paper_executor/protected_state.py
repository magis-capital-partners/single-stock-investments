"""File-only mirror of NY4's protected executors and shared book margin."""

from __future__ import annotations

from datetime import date, datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from .gateway_listener import gateway_listener_proof, require_gateway_listener_proof
from .inbox import read_json
from .policy import Calendar
from .safety import SafetyError, fresh, number, timestamp

ET = ZoneInfo("America/New_York")
ACTIVE_PRODUCTS = ("spx", "spy", "qqq")
PRODUCTS = (*ACTIVE_PRODUCTS, "tsla")
LINK_FLAGS = ("upstream_down", "resubscribe_required", "farm_degraded")
MARGIN_PREFIX = "book_margin_"
MARGIN_SCHEMA = 1
SCHEMA = "rs_protected_account.v1"
FILENAME = "protected_account.json"
SOURCE_MAX_AGE = 120
MIRROR_MAX_AGE = 45
SOURCE = Path("/home/spx/spx-0dte")
MIRROR = Path("/var/lib/rs-live/protected")


def source_time(value):
    at = datetime.fromisoformat(value)
    return at.replace(tzinfo=ET) if at.tzinfo is None else at


def et_day(now):
    return timestamp(now).astimezone(ET).date().isoformat()


def parse_claim(data, product, today):
    """Read a dollar claim and optional NAV from the protected book format."""
    if not isinstance(data, dict) or data.get("schema") != MARGIN_SCHEMA:
        raise SafetyError("book margin schema mismatch")
    if data.get("today") != today or data.get("product") != product:
        raise SafetyError("book margin file is for another day or product")
    claim = number(data.get("claim"), "claim", minimum=0)
    nav = data.get("account_nav")
    return claim, (number(nav, "account_nav", minimum=1) if nav is not None else None)


def heartbeat_path(root, product, day):
    directory = root if product == "spx" else root / product
    return directory / day / "heartbeat.json"


def read_snapshot(root, day, now):
    try:
        data = read_json(root / FILENAME)
    except FileNotFoundError:
        return None
    if (
        not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("day") != day
        or not isinstance(data.get("heartbeats"), dict) or not isinstance(data.get("claims"), dict)
    ):
        raise SafetyError("protected-account snapshot has an invalid schema or session")
    fresh(data.get("captured_at"), now, MIRROR_MAX_AGE)
    return data


def active_products(snapshot, day):
    if "tsla" in snapshot["heartbeats"]:
        return PRODUCTS
    off = snapshot.get("tsla_off_session")
    if (
        isinstance(off, dict) and off.get("reason") == "no_expiry"
        and isinstance(off.get("previous_session"), str)
        and date.fromisoformat(off["previous_session"]).isoformat() == off["previous_session"] < day
        and "tsla" not in snapshot["claims"]
    ):
        return ACTIVE_PRODUCTS
    raise SafetyError("TSLA heartbeat or verified no-expiry close proof is missing")


def require_snapshot_claims(snapshot, day, now):
    for product in active_products(snapshot, day):
        try:
            claim = snapshot["claims"][product]
            _, nav = parse_claim(claim, product, day)
            fresh(source_time(claim["ts"]), now, SOURCE_MAX_AGE)
            if product == "spx" and nav is None:
                raise SafetyError("SPX NAV is missing")
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise SafetyError(f"{product.upper()} book margin blocks RS entry: {exc}") from exc


def require_protected_health(root, now):
    day = et_day(now)
    snapshot = read_snapshot(root, day, now)
    products = active_products(snapshot, day) if snapshot is not None else PRODUCTS
    for product in products:
        try:
            heartbeat = (read_json(heartbeat_path(root, product, day)) if snapshot is None
                         else snapshot["heartbeats"][product])
            fresh(source_time(heartbeat["ts"]), now, SOURCE_MAX_AGE)
            link = heartbeat["connection_health"]
            if (
                heartbeat["state"] != "trading"
                or heartbeat["fill_state"] != "verified"
                or heartbeat.get("entries_halted") is True
                or any(link.get(key) is not False for key in LINK_FLAGS)
            ):
                raise SafetyError("executor has not verified a healthy connection and fills")
        except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
            raise SafetyError(f"{product.upper()} heartbeat blocks RS entry: {exc}") from exc
    if snapshot is None:
        margin = read_json(root / day / (MARGIN_PREFIX + "spx.json"))
    else:
        require_snapshot_claims(snapshot, day, now)
        margin = snapshot["claims"]["spx"]
    if margin.get("entry_reservation"):
        raise SafetyError("SPX has an outstanding entry reservation")


def require_protected_gateway_listener(root, port, now):
    snapshot = read_snapshot(root, et_day(now), now)
    require_gateway_listener_proof(port, (snapshot or {}).get("gateway_listener"))


def tsla_off_session(source, day, calendar, verdict):
    opens, reason = verdict(day)
    if opens or reason != "no_expiry":
        return None
    prior_sessions = sorted((row["day"] for row in calendar.rows if row["day"] < day), reverse=True)
    for prior_day in prior_sessions:
        traded, prior_reason = verdict(prior_day)
        if traded:
            break
        if prior_reason != "no_expiry":
            return None
    else:
        return None
    path = heartbeat_path(source, "tsla", prior_day)
    try:
        close = read_json(path)
        closed_at = source_time(close["ts"])
        if (
            close["state"] != "session_end" or close["fill_state"] != "verified"
            or type(close["open_count"]) is not int or close["open_count"] != 0
            or et_day(closed_at) != prior_day
            or closed_at < timestamp(calendar.for_day(prior_day)["close"])
        ):
            return None
        receipts = list(path.parent.glob("expected_delivery_*.json"))
        if len(receipts) != 1:
            return None
        delivery = read_json(receipts[0])
        fresh(source_time(delivery["written_at"]), closed_at, SOURCE_MAX_AGE)
        if delivery["shares"] == {"TSLA": 0} and delivery["possible"] == {"TSLA": [0, 0]}:
            return {"reason": reason, "previous_session": prior_day}
    except (OSError, KeyError, TypeError, ValueError):
        return None
    return None


def capture(source, now, calendar, tsla_verdict):
    day = et_day(now)
    heartbeats = {}
    for product in PRODUCTS:
        try:
            row = read_json(heartbeat_path(source, product, day))
        except FileNotFoundError:
            continue
        heartbeats[product] = {key: row.get(key) for key in ("ts", "state", "fill_state", "entries_halted")}
        link = row.get("connection_health") or {}
        heartbeats[product]["connection_health"] = {key: link.get(key) for key in LINK_FLAGS}
    claims = {}
    for path in sorted((source / day).glob(MARGIN_PREFIX + "*.json")):
        product = path.stem[len(MARGIN_PREFIX):]
        row = read_json(path)
        claims[product] = {key: row.get(key) for key in ("schema", "today", "product", "ts", "claim", "account_nav")}
        claims[product]["entry_reservation"] = bool(row.get("entry_reservation"))
    off = tsla_off_session(source, day, calendar, tsla_verdict) if "tsla" not in heartbeats and "tsla" not in claims else None
    return {"schema": SCHEMA, "day": day, "captured_at": timestamp(now).isoformat(),
            "heartbeats": heartbeats, "claims": claims, "tsla_off_session": off}


def publish(path, snapshot):
    target = NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False)
    staging = Path(target.name)
    try:
        with target:
            os.chmod(staging, 0o640)
            json.dump(snapshot, target, separators=(",", ":"), allow_nan=False)
            target.flush()
            os.fsync(target.fileno())
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


def main():
    now = datetime.now(timezone.utc)
    calendar = Calendar()
    if calendar.session(now) is None:
        return
    # Use the same reviewed stock expiry reader as NY4's TSLA supervisor.
    spec = importlib.util.spec_from_file_location("stock_expiry_calendar", SOURCE / "simulator/stock_expiry_calendar.py")
    stock = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stock)

    def verdict(day):
        return stock.session_verdict("TSLA", day, is_market_day=lambda d: calendar.for_day(d.isoformat()) is not None)

    snapshot = capture(SOURCE / "data/live", now, calendar, verdict)
    snapshot["gateway_listener"] = gateway_listener_proof()
    publish(MIRROR / FILENAME, snapshot)


if __name__ == "__main__":
    main()
