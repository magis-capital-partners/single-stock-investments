"""Read the pinned announcement archive. Only decision inputs leave this adapter."""

import csv
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def pinned_csv(filename, keys, count):
    version = sys.argv[1]
    binary = subprocess.check_output(
        ["git", "cat-file", "blob", f"{version}:{filename}"],
        cwd=ROOT,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
    )
    records = csv.DictReader(io.StringIO(binary.decode("utf-8-sig"), newline=""))
    rows = [{key: row[key] for key in keys.split()} for row in records]
    if len(rows) != count:
        raise ValueError(f"Unexpected row count in {filename}")
    return rows


if __name__ == "__main__":
    schedules = pinned_csv(
        "dashboard/data/third_plus_announcement_events.csv",
        "event_id issuer ticker ordinal known_at sec_accepted_at "
        "feature_freeze_at announced_effective_date announced_first_trading_day "
        "source_url clock_basis",
        1651,
    )
    path = ROOT / "_system/data/reverse_splits/local/expansion/expansion_v2/runs/20261013T224003582762Z/input.sqlite"
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        for event in schedules:
            acc = event["source_url"].split("/")[-2]
            cik, stage, ratio, scheduled = db.execute(
                "SELECT cik, stage, ratio, scheduled FROM disclosures WHERE accession=?", (acc,)
            ).fetchone()
            if int(cik) != int(event["issuer"].split("/")[-1]):
                raise ValueError("Mismatched issuer and filing")
            event.update(accession=acc, stage=stage, ratio=ratio, scheduled=scheduled)
    finally:
        db.close()
    json.dump(schedules, sys.stdout)
