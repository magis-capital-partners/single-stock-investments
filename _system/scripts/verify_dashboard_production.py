"""Verify the canonical Pages deployment and its actual production D1 data."""
import argparse
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from market_sessions import completed_session, valuation_close_current


def binding(project, now, commit=None):
    release = project["canonical_deployment"]
    meta = release["deployment_trigger"]["metadata"]
    revision = meta.get("commit_hash", "")
    if (release["environment"] != "production" or release.get("is_skipped")
            or release["latest_stage"]["status"] != "success" or meta["branch"] != "main"
            or not re.fullmatch("[0-9a-f]{40}", revision) or (commit and revision != commit)):
        raise ValueError("Canonical Pages deployment does not match the expected main release")
    created = datetime.fromisoformat(release["created_on"].replace("Z", "+00:00"))
    if not timedelta(0) <= now - created <= timedelta(hours=54):
        raise ValueError(f"Pages production deployment is outside the 54 hour window: {created}")
    db = (release.get("d1_databases", {}).get("DB") or {}).get("id")
    if not db:
        raise ValueError("Missing production D1 binding")
    return db


def index(rows):
    values = {
        r["ticker"]: (r["price_as_of"], r["forecast_id"], r["value_base"], r.get("valid_until"),
                      r.get("price_per_share"), r.get("status"), r.get("reason"))
        for r in rows
    }
    if not values or len(values) != len(rows):
        raise ValueError("Missing or duplicate valuation rows")
    return values


def expected_snapshot(core):
    rows = []
    for row in core["tickers"]:
        decision = row.get("valuation_decision") or {}
        rows.append({"ticker": row["ticker"].upper(),
                     "price_as_of": (decision.get("dates") or {}).get("price_as_of"),
                     "forecast_id": decision.get("forecast_id"),
                     "price_per_share": decision.get("price_per_share"),
                     "status": decision.get("calculation_status"),
                     "reason": decision.get("calculation_reason"),
                     "valid_until": (decision.get("market_sync") or {}).get("valid_until"),
                     "value_base": (decision.get("value_per_share") or {}).get("base")})
    return index(rows)


def verify_rows(rows, expected, now):
    live = index(rows)
    if live != expected:
        mismatch = sum(live.get(k) != expected.get(k) for k in live.keys() | expected.keys())
        raise ValueError(f"Live valuations disagree with the export for {mismatch} tickers")
    return coverage(live, now)


def preflight(expected, now):
    report = coverage(expected, now)
    if not report["with_base"]:
        raise ValueError("Snapshot has no active base valuations, refusing to replace production")
    return report


def coverage(live, now):
    # Same coverage threshold as dashboard_close. Blocked models can have
    # a valid price and a deliberately null PV.
    session = completed_session(now, delay_minutes=20)
    count = sum(valuation_close_current(price, expiry, session, now)
                for price, _, _, expiry, *_ in live.values())
    if count < 0.95 * len(live):
        raise ValueError(f"Production prices at {session}: {count}/{len(live)} below 95%")
    return {"total": len(live), "current": count, "session": session,
            "with_base": sum(value is not None for _, _, value, *_ in live.values())}


def cloudflare(path, data=None):
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    req = urllib.request.Request(
        f"https://api.cloudflare.com/client/v4/accounts/{account}/{path}",
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"],
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=35) as response:
        result = json.load(response)
    if not result.get("success"):
        raise RuntimeError("Cloudflare production lookup failed")
    return result["result"]


def check(project_name, expected, commit=None):
    project = cloudflare("pages/projects/" + quote(project_name, safe=""))
    now = datetime.now(timezone.utc)
    db = binding(project, now, commit)
    sql = ("SELECT ticker, price_as_of, value_base, price_per_share, "
           "json_extract(payload_json, '$.calculation_status') AS status, "
           "json_extract(payload_json, '$.calculation_reason') AS reason, "
           "json_extract(payload_json, '$.forecast_id') AS forecast_id, "
           "json_extract(payload_json, '$.market_sync.valid_until') AS valid_until FROM valuation_current")
    result = cloudflare("d1/database/" + quote(db, safe="") + "/query", {"sql": sql})[0]
    if not result.get("success"):
        raise RuntimeError("Production D1 read failed")
    release = project["canonical_deployment"]
    report = {"commit": release["deployment_trigger"]["metadata"]["commit_hash"],
              "deployed": release["created_on"]}
    preflight(expected, now)
    report.update(verify_rows(result["results"], expected, now))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--commit")
    mode.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    expected = expected_snapshot(json.loads(Path("dashboard/data/core.json").read_bytes()))
    if args.preflight:
        print(json.dumps(preflight(expected, datetime.now(timezone.utc))))
        raise SystemExit(0)
    # The production alias may trail the upload for a few seconds.
    for attempt in range(4):
        try:
            print(json.dumps(check(os.environ["PROJECT_NAME"], expected, args.commit)))
            break
        except (ValueError, OSError, RuntimeError):
            if attempt == 3:
                raise
            time.sleep(5 * (2 ** attempt))
