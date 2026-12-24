#!/usr/bin/env python3
"""Build and publish the owner's private file behind the Compounders page.

The working folder holds the private pieces. Nothing in it is ever committed:

    policy.json                 return targets, size limits, when to review a sale
    models/TICKER.json          owner models (see compounder_desk.py)
    claims.json                 what outside investors assume, one line each, with its source
    reviews.json                companies whose thesis is under review, and why
    estimates/YYYY-MM-DD.json   weekly analyst estimates (compounder_market_inputs.py)
    rates/YYYY-MM-DD.json       daily rates and credit spreads
    published.json              what was published when this folder was last in step (written here)

``build`` joins them into the one file the page reads through its owner-only endpoint. ``publish``
stores every piece in the private catalog first, checks it reads back, and only then replaces the
page's copy. ``restore`` brings the pieces back, which is how the scheduled run finds the last
snapshots and the owner's current models.

Two writers share this: the owner, who changes models and settings, and the scheduled run
(``compounder-desk.yml``), which only adds snapshots. ``publish`` therefore refuses to replace a
piece that changed since this folder was last in step, and picks up any newer snapshot by itself.

    python _system/scripts/compounder_desk_channel.py build DIR [--out FILE]
    python _system/scripts/compounder_desk_channel.py restore DIR
    python _system/scripts/compounder_desk_channel.py publish DIR
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compounder_desk as engine  # noqa: E402
from compounder_market_inputs import backdrop, inside_git  # noqa: E402

SCHEMA = "compounder-desk/1"
DELIVERY = "dashboard/compounder-desk/v1/desk.json"
ARCHIVE = "dashboard-private/compounder-desk/v1/"
INDEX = ARCHIVE + "index.json"
BASE = "published.json"
SNAPSHOTS = ("estimates/", "rates/")
LIMIT = 5_000_000
PIECE = re.compile(r"(policy|claims|reviews)\.json|models/[A-Z0-9.\-]+\.json|(estimates|rates)/\d{4}-\d\d-\d\d\.json")
STANCES = {"owns", "bought", "added", "trimmed", "sold", "watches", "avoids", "mentions"}


def encode(value):
    return (json.dumps(value, indent=1, ensure_ascii=False, allow_nan=False, sort_keys=False) + "\n").encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def pieces(folder):
    """Every private piece in the folder, by the path it is stored under. Other files are left alone."""
    folder = Path(folder)
    found = {p.relative_to(folder).as_posix(): p for p in folder.rglob("*.json")}
    return {name: path for name, path in sorted(found.items()) if PIECE.fullmatch(name)}


def latest(folder, kind):
    files = sorted((Path(folder) / kind).glob("????-??-??.json"))
    return (read(files[-1]), len(files)) if files else (None, 0)


def policy_problems(policy):
    out = []
    hurdles, sizes, sell = policy.get("hurdles") or {}, policy.get("sizes") or [], policy.get("sell_review") or {}
    if not (engine.number(hurdles.get("start_pct")) and engine.number(hurdles.get("full_pct")) and hurdles["start_pct"] <= hurdles["full_pct"]):
        out.append("policy: the two return targets are missing or out of order")
    steps = [(s.get("return_pct"), s.get("size_pct")) for s in sizes]
    if not steps or any(not engine.number(v) or v <= 0 for step in steps for v in step) or steps != sorted(steps) or [s for _, s in steps] != sorted(s for _, s in steps):
        out.append("policy: size limits must rise with return")
    elif steps[0][0] != hurdles.get("start_pct"):
        out.append("policy: the first size limit must start at the first return target")
    if not all(engine.number(sell.get(k)) for k in ("price_to_value", "value_return_pct")):
        out.append("policy: the sell-review test is incomplete")
    if not all(engine.number((policy.get("models") or {}).get(k)) for k in ("max_age_days", "max_price_age_days")):
        out.append("policy: how old a model or price may be is missing")
    carry = (policy.get("models") or {}).get("carry")
    if carry is not None and not all(engine.number(carry.get(k)) and carry[k] > 0 for k in ("cash_pct", "sales_pct")):
        out.append("policy: how far results may land from a model that is brought forward is incomplete")
    if not out and policy.get("confidence") is not None:
        out += confidence_problems(policy)
    return out


def confidence_problems(policy):
    """The levels of confidence, and whether they say the same as the return targets the owner set."""
    c, hurdles = policy["confidence"], policy["hurdles"]
    if not all(engine.number(c.get(k)) for k in ("counted", "error_pts", "near_sure", "start_sure", "full_sure", "full_size_pct")):
        return ["policy: the confidence settings are incomplete"]
    if not (0 < c["counted"] <= 1 and c["error_pts"] > 0 and 50 <= c["near_sure"] < c["start_sure"] < c["full_sure"] < 100 and c["full_size_pct"] > 0):
        return ["policy: the levels of confidence must rise from 50 to under 100, and count part of the gap with some error left"]
    if 2 * c["full_size_pct"] * (c["start_sure"] - c["near_sure"]) / (c["full_sure"] - c["near_sure"]) < 1:     # the page rounds down to half a point
        return ["policy: a first purchase would have no size. Set near_sure further below start_sure"]
    apart = [(name, level, found, hurdles[key]) for name, level, found, key in
             zip(("first purchase", "full size"), (c["start_sure"], c["full_sure"]), engine.targets(policy), ("start_pct", "full_pct")) if abs(found - hurdles[key]) > .25]
    return [f"policy: {level:g}% sure for the {name} works out at a return of {found:.1f}%, but the target is {want:g}%" for name, level, found, want in apart]


def claim_problems(claims):
    out = []
    for i, c in enumerate(claims):
        name = f"claim {i + 1} ({c.get('ticker') or 'no ticker'})"
        if not all(str(c.get(k) or "").strip() for k in ("ticker", "who", "date", "doc", "what")):
            out.append(f"{name}: needs a company, an investor, a date, a document and what was said")
        elif not re.fullmatch(r"\d{4}-\d\d-\d\d", c["date"]):
            out.append(f"{name}: the date must be YYYY-MM-DD")
        if c.get("stance") not in STANCES:
            out.append(f"{name}: stance must be one of {', '.join(sorted(STANCES))}")
        if c.get("value") is not None and not (engine.number(c["value"]) and c.get("measure")):
            out.append(f"{name}: a number needs the measure it belongs to")
    return out


def estimate_rows(snapshot):
    """Next year's estimate for the page. The snapshot itself keeps everything that was read."""
    keep = ("ends", "change_90d_pct", "growth_pct", "revenue_growth_pct", "raised_30d", "cut_30d", "analysts")
    return {t: {"eps": row["next_year"]["eps"]["now"], "currency": row.get("currency"), **{k: row["next_year"].get(k) for k in keep}}
            for t, row in snapshot["rows"].items()}


def build(folder, now=None):
    folder = Path(folder)
    now = now or datetime.now(timezone.utc)
    estimates, weeks = latest(folder, "estimates")
    rates, days = latest(folder, "rates")
    claims = read(folder / "claims.json")["claims"] if (folder / "claims.json").exists() else []
    by_company = {}
    for claim in sorted(claims, key=lambda c: c["date"], reverse=True):
        by_company.setdefault(claim["ticker"], []).append({k: v for k, v in claim.items() if k != "ticker"})
    return {
        "schema": SCHEMA, "built_at": now.isoformat(timespec="seconds"),
        "policy": read(folder / "policy.json"),
        "models": {p.stem: read(p) for p in sorted((folder / "models").glob("*.json"))},
        "reviews": read(folder / "reviews.json") if (folder / "reviews.json").exists() else {},
        "claims": by_company,
        "estimates": estimates and {"as_of": estimates["as_of"], "source": estimates["source"], "snapshots": weeks,
                                    "rows": estimate_rows(estimates), "missing": sorted(estimates["missing"])},
        "rates": rates and {"as_of": rates["as_of"], "source": rates["source"], "snapshots": days, "rows": backdrop(rates)},
    }


def problems(folder, desk):
    out = policy_problems(desk["policy"])
    for ticker, model in desk["models"].items():
        out += [f"{ticker}: {text}" for text in engine.problems(model)]
        if model.get("ticker") != ticker:
            out.append(f"{ticker}: the file holds a model of {model.get('ticker')}")
        if str(model.get("made_on")) > desk["built_at"][:10]:
            out.append(f"{ticker}: the model is dated in the future")
    for ticker, review in desk["reviews"].items():
        if not (re.fullmatch(r"\d{4}-\d\d-\d\d", str(review.get("since"))) and str(review.get("reason") or "").strip()):
            out.append(f"{ticker}: a review needs a date and a reason")
    claims = Path(folder) / "claims.json"
    if claims.exists():
        out += claim_problems(read(claims)["claims"])
    if len(encode(desk)) > LIMIT:
        out.append("the file is too large for the page")
    return out


def deliver(storage):
    """Give the page the catalog's current file, and read it back. Always the last step.

    The page's copy is one object that anyone may overwrite, so of two runs that finish together the
    slower would leave its older file there. Each run therefore looks at the catalog again after
    writing, and writes once more if a newer file has arrived.
    """
    http, url, head = storage.objects.http, storage.objects.base + DELIVERY, ARCHIVE + "desk.json"
    _, records = storage.snapshot()
    for _ in range(5):
        raw = storage.restore(head, records=records)
        http.request("PUT", url, raw, limit=1024 * 1024)
        found = http.request("GET", url, limit=LIMIT)
        _, after = storage.snapshot()
        if after.get(head) == records.get(head):
            if found != raw:
                raise RuntimeError("The page's copy does not match what was sent")
            return
        records = after
    raise RuntimeError("The private file kept changing while the page's copy was written")


def stored(storage, records):
    """The pieces published now, by name, with the fingerprint each must have."""
    listed = json.loads(storage.restore(INDEX, records=records))["files"] if INDEX in records else {}
    for name in listed:
        if not PIECE.fullmatch(name):
            raise ValueError("Unexpected private piece: " + name)
    return listed


def bring(storage, folder, name, listed, records):
    raw = storage.restore(ARCHIVE + name, records=records)
    if raw is None or sha(raw) != listed[name]:
        raise RuntimeError("A private piece changed: " + name)
    target = Path(folder) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)


def newest(names, kind):
    return max((n for n in names if n.startswith(kind)), default="")


def in_step(folder, listed):
    (Path(folder) / BASE).write_bytes(encode({"files": dict(sorted(listed.items()))}))


def undone(folder, listed):
    """Models and settings that changed, or were removed, since this folder was last in step. Publishing would undo that."""
    base = read(Path(folder) / BASE)["files"] if (Path(folder) / BASE).exists() else {}
    mine = {name: sha(path.read_bytes()) for name, path in pieces(folder).items()}
    changed = [name for name, digest in listed.items() if not name.startswith(SNAPSHOTS) and digest not in (base.get(name), mine.get(name))]
    # An empty catalog has lost everything rather than had it removed: publishing is then how to fill it again.
    return changed + [name + " (removed)" for name in mine if listed and name in base and name not in listed and not name.startswith(SNAPSHOTS)]


def publish(storage, folder, now=None):
    now = now or datetime.now(timezone.utc)
    _, records = storage.snapshot()
    earlier = stored(storage, records)
    changed = undone(folder, earlier)
    if changed:
        raise ValueError("Not published. Changed elsewhere since this folder was last in step: " + ", ".join(changed)
                         + ". Restore into a new folder and make your change there.")
    for kind in SNAPSHOTS:
        if newest(earlier, kind) > newest(pieces(folder), kind):
            bring(storage, folder, newest(earlier, kind), earlier, records)
    desk = build(folder, now)
    found = problems(folder, desk)
    if found:
        raise ValueError("Not published. " + "; ".join(found))
    files = {ARCHIVE + name: path.read_bytes() for name, path in pieces(folder).items()}
    # Snapshots already stored stay listed, even when this folder holds only the newest.
    listed = {name: digest for name, digest in earlier.items() if name.startswith(SNAPSHOTS)}
    listed.update({name.removeprefix(ARCHIVE): sha(raw) for name, raw in files.items()})
    for kind in SNAPSHOTS:
        if desk[kind[:-1]]:
            desk[kind[:-1]]["snapshots"] = sum(name.startswith(kind) for name in listed)
    head = encode(desk)
    files[INDEX] = encode({"schema": SCHEMA, "built_at": desk["built_at"], "files": dict(sorted(listed.items())), "desk": sha(head)})
    files[ARCHIVE + "desk.json"] = head
    storage.publish(files, expected=records)
    _, after = storage.snapshot()
    for path, raw in files.items():
        if storage.restore(path, records=after) != raw:
            raise RuntimeError("A private piece did not read back: " + path)
    deliver(storage)
    in_step(folder, listed)
    return desk


def restore(storage, folder):
    """Bring back the current pieces: every model and setting, and the newest snapshot of each kind."""
    folder = Path(folder)
    if pieces(folder):
        raise ValueError("Restore into an empty folder. This one already holds private pieces.")
    _, records = storage.snapshot()
    listed = stored(storage, records)
    latest_ones = {newest(listed, kind) for kind in SNAPSHOTS}
    wanted = [n for n in listed if not n.startswith(SNAPSHOTS) or n in latest_ones]
    for name in wanted:
        bring(storage, folder, name, listed, records)
    if wanted:
        in_step(folder, listed)
    return wanted


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=("build", "restore", "publish"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--out", type=Path, help="With build: write the joined file here, to preview the page")
    args = parser.parse_args(argv)
    if inside_git(args.folder):
        parser.error("That folder is tracked by git. Use a folder outside the repository, or one git ignores.")
    if args.what == "build":
        desk = build(args.folder)
        found = problems(args.folder, desk)
        if args.out:
            args.out.write_bytes(encode(desk))
        print(f"{len(desk['models'])} models, {sum(map(len, desk['claims'].values()))} claims, "
              f"estimates {desk['estimates'] and desk['estimates']['as_of']}, rates {desk['rates'] and desk['rates']['as_of']}")
        for text in found:
            print("PROBLEM", text)
        return 1 if found else 0
    from private_storage import PrivateStorage
    if args.what == "restore":
        args.folder.mkdir(parents=True, exist_ok=True)
        print(len(restore(PrivateStorage(), args.folder)), "private pieces restored")
        return 0
    desk = publish(PrivateStorage(), args.folder)
    print(f"published {len(desk['models'])} models on {date.today().isoformat()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
