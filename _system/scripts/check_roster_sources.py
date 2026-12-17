"""Compare the published listings with their maintained sources without changing membership."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
TRACKER = "https://mcricenti.github.io/ma-compounders-tracker/data/companies.json"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def json_digest(doc):
    return digest(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode())


def listing_check(local, remote):
    rows = remote["companies"]
    expected = {r["source_id"]: r["source_ticker"] for r in local["companies"]}
    actual = {r["id"]: r["ticker"] for r in rows}
    if not actual or len(actual) != len(rows) or len(expected) != len(local["companies"]):
        raise ValueError("Invalid listing identity set")
    added = actual.keys() - expected.keys()
    removed = expected.keys() - actual.keys()
    changed = [k for k in actual.keys() & expected.keys() if actual[k] != expected[k]]
    return {"added": sorted(added), "removed": sorted(removed), "changed": sorted(changed),
            "count": len(rows), "upstream_version": remote["updated"],
            "matches": not (added or removed or changed) and remote["updated"] == local["source_updated"]}


def fetch_tracker():
    req = urllib.request.Request(TRACKER, headers={"Accept": "application/json", "User-Agent": "MagisResearch/1.0"})
    with urllib.request.urlopen(req, timeout=12) as response:
        raw = response.read(2000001)
    if len(raw) > 2000000:
        raise ValueError("Unexpected public listing size")
    return raw


def check(root=ROOT, fetch=fetch_tracker):
    ref = root / "_system/reference"
    out = root / "dashboard/data"
    config = (ref / "core_compounders.json").read_bytes()
    owner = json.loads(config)
    published = (out / "compounders.json").read_bytes()
    current = json.loads(published)
    tickers = [r["ticker"] for r in current["companies"]]
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    report = {"compounders": {
        "checked_at": at, "version": current["as_of"], "count": len(tickers),
        "config_sha256": json_digest(owner), "published_sha256": json_digest(current),
        "matches": bool(tickers) and len(tickers) == len(set(tickers)) and tickers == owner["tickers"]
                   and current["as_of"] == owner["version"].rsplit(".", 1)[0]}}
    serial = (out / "serial_acquirers.json").read_bytes()
    local = json.loads(serial)
    result = {"checked_at": at, "version": local["source_updated"], "published_sha256": json_digest(local)}
    try:
        raw = fetch()
        result.update(listing_check(local, json.loads(raw)), source_sha256=digest(raw))
    except (KeyError, TypeError, ValueError, OSError) as exc:
        result.update(matches=False, error=type(exc).__name__)
    report["serial-acquirers"] = result
    for key, item in report.items():
        if not item["matches"]:
            print(f"::warning::{key} needs source or listing review")
    target = out / "roster_review.json"
    target.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    check()
