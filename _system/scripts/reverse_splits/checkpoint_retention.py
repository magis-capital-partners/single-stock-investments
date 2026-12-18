"""Archive and expire superseded RS checkpoint generations in bounded batches."""

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections import defaultdict
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ACCOUNT = "e1cac493b315c8fd7398500dd1bfd687"
BUCKET = "single-stock-reverse-splits-evidence"
DATABASE = "de0ec6d5-9619-48be-b02e-d007456517ee"
PREFIX = "collector-state/checkpoints/"
PROOF_PREFIX = "collector-state/verified-backups/"
MAX_PROOF_BYTES = 2 * 1024 * 1024
SCHEMA = "reverse_split_checkpoint_expiry.v1"
MIN_AGE = timedelta(hours=48)
KEY = re.compile(
    PREFIX
    + r"([a-f0-9]{64})-[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}\.sqlite(?:\.gz)?"
)
MEMBER = re.compile(rf"({KEY.pattern}\b)(?:\.part-(\d{{4}})|\.blocks)?")
SLOT = re.compile(r"collector-state/slot[01]\.sqlite(?:\.gz)?")
PART_BYTES = 96 * 1024 * 1024
BLOCK_BYTES = 64 * 1024
MAX_STORED_BYTES = 2 * 1024 * 1024 * 1024 + 16 * 1024 * 1024
MAX_PARTS = 64


def generation_key(key):
    match = MEMBER.fullmatch(key)
    return match[1] if match else None


def group_objects(rows):
    groups = defaultdict(list)
    for row in rows:
        key = generation_key(row["key"])
        if key:
            groups[key].append(row)
    return groups


def generation_members(key, rows):
    """Return stored bytes in order, plus the optional full-image digest index."""
    names = sorted(row["key"] for row in rows)
    blocks_key = key + ".blocks"
    blocks = blocks_key if blocks_key in names else None
    payload = [name for name in names if name != blocks]
    if payload == [key] and (blocks is None or key.endswith(".gz")):
        return payload, blocks
    if (
        not key.endswith(".gz") or not 2 <= len(payload) <= MAX_PARTS
        or payload != [f"{key}.part-{index:04d}" for index in range(len(payload))]
    ):
        raise ValueError(f"Incomplete or ambiguous checkpoint generation: {key}")
    return payload, blocks


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Unexpected redirect from the Cloudflare API")


class Storage:
    def __init__(self, token):
        self.root = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}"
        self.objects = f"/r2/buckets/{BUCKET}/objects"
        self.headers = {"Authorization": f"Bearer {token}"}
        self.opener = build_opener(NoRedirect)

    def request(self, path, *, body=None, method=None):
        headers = (
            {**self.headers, "Content-Type": "application/json"}
            if body is not None
            else self.headers
        )
        return self.opener.open(
            Request(self.root + path, data=body, headers=headers, method=method),
            timeout=35,
        )

    def query(self, path, *, body=None):
        with self.request(path, body=body) as response:
            reply = json.load(response)
        if reply.get("success") is not True:
            raise ValueError("Cloudflare did not accept the inventory request")
        return reply

    def checkpoint(self):
        body = json.dumps(
            {"sql": "SELECT value FROM rs_state WHERE key='collector_checkpoint'"}
        ).encode()
        result = self.query(f"/d1/database/{DATABASE}/query", body=body)["result"]
        return json.loads(result[0]["results"][0]["value"])

    def inventory(self, prefix=PREFIX):
        params = {"prefix": prefix, "per_page": 1000}
        seen = set()
        found = False
        while True:
            page = self.query(self.objects + "?" + urlencode(params))
            if not isinstance(page.get("result"), list):
                raise ValueError("Missing R2 inventory")
            for row in page["result"]:
                found = True
                if not row["key"].startswith(prefix):
                    raise ValueError(
                        "R2 inventory returned an object outside its prefix"
                    )
                yield row
            info = page.get("result_info", {})
            if not isinstance(info, dict) or not isinstance(info.get("is_truncated", False), bool):
                raise ValueError("Invalid R2 inventory pagination")
            cursor = info.get("cursor")
            if cursor is not None and not isinstance(cursor, str):
                raise ValueError("Invalid R2 inventory cursor")
            if not cursor:
                if prefix == PROOF_PREFIX and not found:
                    raise ValueError("Missing R2 backup inventory")
                if info.get("is_truncated") or (len(page["result"]) >= 1000 and "is_truncated" not in info):
                    raise ValueError("R2 inventory is incomplete")
                return
            if cursor in seen:
                raise ValueError("R2 inventory repeated a page")
            seen.add(cursor)
            params["cursor"] = cursor

    def get(self, key):
        return self.request(self.objects + "/" + quote(key, safe="/"))

    def delete(self, key):
        with self.request(self.objects + "/" + quote(key, safe="/"), method="DELETE"):
            pass


def recorded_time(value):
    at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise ValueError("Checkpoint metadata requires a time zone")
    return at


def recovery_keys(receipt):
    previous = receipt.get("previous")
    generations = [receipt] + ([previous] if previous is not None else [])
    keys = set()
    for generation in generations:
        if generation.get("format") and not generation.get("base"):
            raise ValueError("A checkpoint delta has no recovery base")
        for dependency in (generation, generation.get("base")):
            if dependency is None:
                continue
            key = (
                dependency.get("key")
                or f"collector-state/slot{dependency.get('slot')}.sqlite"
            )
            if not (KEY.fullmatch(key) or SLOT.fullmatch(key)):
                raise ValueError("Unknown recovery checkpoint identity")
            keys.add(key)
            part_bytes = dependency.get("part_bytes")
            if part_bytes is not None:
                stored_bytes = dependency.get("stored_bytes")
                if (
                    not KEY.fullmatch(key) or dependency.get("compression") != "gzip"
                    or type(stored_bytes) is not int or type(part_bytes) is not int
                    or not 0 < stored_bytes <= MAX_STORED_BYTES or not 0 < part_bytes <= PART_BYTES
                ):
                    raise ValueError("Invalid active checkpoint parts")
                count = (stored_bytes + part_bytes - 1) // part_bytes
                if not 2 <= count <= MAX_PARTS:
                    raise ValueError("Invalid active checkpoint part count")
                keys.update(f"{key}.part-{index:04d}" for index in range(count))
            if dependency.get("block_digests_sha256") is not None:
                digest = dependency["block_digests_sha256"]
                if (
                    not KEY.fullmatch(key) or dependency.get("compression") != "gzip"
                    or dependency.get("format") or not isinstance(digest, str)
                    or not re.fullmatch(r"[a-f0-9]{64}", digest)
                ):
                    raise ValueError("Invalid active checkpoint digest index")
                keys.add(key + ".blocks")
    return keys


def object_identity(row):
    key, size, etag, modified = (
        row[field] for field in ("key", "size", "etag", "last_modified")
    )
    if (
        not generation_key(key)
        or type(size) is not int
        or size <= 0
        or not isinstance(etag, str)
        or not etag
    ):
        raise ValueError("Invalid generation object")
    recorded_time(modified)
    return {"key": key, "size": size, "etag": etag, "last_modified": modified}


def _proof_pins(proof, name):
    """Protect a whole generation for any named part, digest index or receipt."""
    if not isinstance(proof, dict) or proof.get("proof_key") != name:
        raise ValueError("Invalid backup proof identity")
    pins = set()

    def pin(key):
        root = generation_key(key) if isinstance(key, str) else None
        if not root:
            raise ValueError("Invalid backup checkpoint reference")
        pins.add(root)

    def visit(receipt):
        if not isinstance(receipt, dict) or not KEY.fullmatch(str(receipt.get("key", ""))):
            raise ValueError("Missing backup receipt")
        pin(receipt["key"])
        if receipt.get("format") and not receipt.get("base"):
            raise ValueError("Missing backup delta base")
        for field in ("base", "previous"):
            if field in receipt:
                visit(receipt[field])

    visit(proof.get("receipt"))
    uploads = proof.get("uploads")
    if not isinstance(uploads, list) or not uploads:
        raise ValueError("Missing backup uploads")
    for item in uploads:
        pin(item.get("key") if isinstance(item, dict) else None)

    # Extra proof fields can name dependencies outside the immediate receipt.
    def walk(value):
        if isinstance(value, dict):
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
        elif isinstance(value, str) and value.startswith(PREFIX):
            pin(value)

    walk(proof)
    return pins


def verified_backup_roots(store):
    pins, seen = set(), set()
    for row in store.inventory(PROOF_PREFIX):
        name, size = row["key"], row["size"]
        if (not name.startswith(PROOF_PREFIX) or not name.endswith(".json")
                or name in seen or type(size) is not int or not 0 < size <= MAX_PROOF_BYTES):
            raise ValueError("Invalid backup proof listing")
        seen.add(name)
        with store.get(name) as response:
            raw = response.read(size + 1)
        if len(raw) != size:
            raise ValueError("Incomplete backup proof")
        pins.update(_proof_pins(json.loads(raw), name))
    return pins


def require_unpinned(store, roots):
    if not roots.isdisjoint(verified_backup_roots(store)):
        raise ValueError("A planned generation is now required for a verified backup")


def plan(store, now, max_bytes):
    protected = recovery_keys(store.checkpoint()) | verified_backup_roots(store)
    cutoff = now - MIN_AGE
    candidates = []
    for key, rows in group_objects(store.inventory()).items():
        if key in protected or any(recorded_time(row["last_modified"]) > cutoff for row in rows):
            continue
        try:
            generation_members(key, rows)
        except ValueError:
            # Partial uploads and interrupted cleanup are not new archive batches.
            continue
        candidates.append((max(recorded_time(row["last_modified"]) for row in rows),
                           [object_identity(row) for row in rows]))
    selected, size = [], 0
    for _, rows in sorted(candidates, key=lambda item: item[0]):
        group_size = sum(row["size"] for row in rows)
        if size + group_size <= max_bytes:
            size += group_size
            selected.extend(rows)
    return {
        "schema": SCHEMA,
        "bucket": BUCKET,
        "planned_at": now.isoformat(),
        "eligible_objects": sum(len(rows) for _, rows in candidates),
        "eligible_bytes": sum(row["size"] for _, rows in candidates for row in rows),
        "bytes": size,
        "objects": selected,
    }


def load_plan(path):
    batch = json.loads(path.read_text(encoding="utf-8-sig"))
    if batch.get("schema") != SCHEMA or batch.get("bucket") != BUCKET:
        raise ValueError("This is not an RS checkpoint expiration plan")
    cutoff = recorded_time(batch["planned_at"]) - MIN_AGE
    rows = [object_identity(row) for row in batch["objects"]]
    if (
        len({row["key"] for row in rows}) != len(rows)
        or sum(row["size"] for row in rows) != batch["bytes"]
        or any(recorded_time(row["last_modified"]) > cutoff for row in rows)
    ):
        raise ValueError("The expiration batch identity or age changed")
    for key, members in group_objects(rows).items():
        generation_members(key, members)
    return rows


def archive_path(directory, row):
    path = directory / Path(row["key"]).name
    if path.is_symlink():
        raise ValueError("Archive generation must be a regular file on the destination")
    return path


def verify_size(path, row):
    if not path.is_file() or path.stat().st_size != row["size"]:
        raise ValueError(f"Archive copy missing or wrong size: {path.name}")


def download(store, row, target):
    remaining = row["size"]
    with target.open("xb") as out, store.get(row["key"]) as source:
        while data := source.read(min(1024 * 1024, remaining + 1)):
            remaining -= len(data)
            if remaining < 0:
                raise ValueError("Checkpoint exceeds the planned length")
            out.write(data)
        out.flush()
        os.fsync(out.fileno())


def archive(store, rows, directory):
    bytes_needed = sum(
        row["size"] for row in rows if not archive_path(directory, row).exists()
    )
    if bytes_needed > shutil.disk_usage(directory).free:
        raise ValueError("The batch exceeds the available archive space")
    for key, members in group_objects(rows).items():
        with tempfile.TemporaryDirectory(dir=directory, prefix=".rs-checkpoint-") as scratch:
            targets = {row["key"]: archive_path(directory, row) for row in members}
            paths = targets.copy()
            for row in members:
                name = row["key"]
                if not targets[name].exists():
                    paths[name] = Path(scratch) / targets[name].name
                    download(store, row, paths[name])
            verify_generation(key, members, paths, scratch)
            for name, path in paths.items():
                if path != targets[name]:
                    try:
                        os.link(path, targets[name])
                    except FileExistsError:
                        # Another archiver won the race. Verify all final names below.
                        pass
            verify_generation(key, members, targets, scratch)


def verify_generation(key, members, paths, scratch):
    payload, blocks = generation_members(key, members)
    for row in members:
        verify_size(paths[row["key"]], row)
    digest = hashlib.sha256()
    with tempfile.TemporaryFile(dir=scratch) if blocks else nullcontext() as image:
        for name in payload:
            with paths[name].open("rb") as source:
                while data := source.read(1024 * 1024):
                    digest.update(data)
                    if image is not None:
                        image.write(data)
        if digest.hexdigest() != KEY.fullmatch(key)[1]:
            raise ValueError(f"Archive copy failed SHA-256: {Path(key).name}")
        if blocks:
            image.seek(0)
            with gzip.GzipFile(fileobj=image) as decoded, paths[blocks].open("rb") as index:
                while data := decoded.read(BLOCK_BYTES):
                    if hashlib.sha256(data).digest() != index.read(32):
                        raise ValueError("Archive copy failed block digest verification")
                if index.read(1):
                    raise ValueError("Archive copy has an oversized block digest index")


def verify(rows, directory):
    for key, members in group_objects(rows).items():
        paths = {row["key"]: archive_path(directory, row) for row in members}
        verify_generation(key, members, paths, directory)


def expire(store, rows, directory):
    # Read every archived byte before the first deletion. An old, verified
    # generation is the only permitted target; the live pointer is read last.
    verify(rows, directory)
    require_unpinned(store, set(group_objects(rows)))
    deleted, missing = 0, 0
    cutoff = datetime.now(timezone.utc) - MIN_AGE
    for key, members in group_objects(rows).items():
        expected = {row["key"]: row for row in members}
        current = {row["key"]: row for row in store.inventory(key)
                   if generation_key(row["key"]) == key}
        if any(name not in expected or object_identity(row) != expected[name]
               or recorded_time(row["last_modified"]) > cutoff for name, row in current.items()):
            raise ValueError("Source object changed; rebuild the expiration plan")
        missing += len(expected) - len(current)
        for name in current:
            require_unpinned(store, {key})
            if key in recovery_keys(store.checkpoint()):
                raise ValueError("A planned generation is now required for checkpoint recovery")
            store.delete(name)
            deleted += 1
    return {"deleted_objects": deleted, "already_absent": missing}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    plan_parser = actions.add_parser(
        "plan", help="Read R2 and D1 metadata and write a JSON batch to stdout"
    )
    plan_parser.add_argument(
        "--max-bytes",
        required=True,
        type=int,
        help="Limit selected bytes to the archive space allocated for this batch",
    )
    for action in ("archive", "verify", "expire"):
        command = actions.add_parser(action)
        command.add_argument("--plan", type=Path, required=True)
        command.add_argument(
            "--destination",
            type=Path,
            required=True,
            help="Existing private archive outside R2",
        )
    args = parser.parse_args()
    store = (
        None if args.action == "verify" else Storage(os.environ["CLOUDFLARE_API_TOKEN"])
    )
    if args.action == "plan":
        if args.max_bytes <= 0:
            parser.error("--max-bytes must be positive")
        print(json.dumps(plan(store, datetime.now(timezone.utc), args.max_bytes)))
        return
    rows = load_plan(args.plan)
    directory = args.destination.resolve(strict=True)
    if not directory.is_dir():
        parser.error("--destination must be an existing directory")
    if args.action == "archive":
        archive(store, rows, directory)
    if args.action == "expire":
        print(json.dumps(expire(store, rows, directory)))
    else:
        verify(rows, directory)
        print(
            json.dumps(
                {
                    "verified_objects": len(rows),
                    "verified_bytes": sum(row["size"] for row in rows),
                }
            )
        )


if __name__ == "__main__":
    main()
