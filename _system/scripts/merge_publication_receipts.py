"""Combine disjoint receipts and verify media-only edits to the private Insights manifest."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

MANIFEST = "dashboard/private-assets.json"
SECTIONS = ("assets", "repository_assets")


def merge(base, upstream, incoming):
    for document in (base, upstream, incoming):
        if document.get("schema_version") != 1 or document.get("publication_format") != "metadata-only-v1":
            raise ValueError("Unsupported publication receipt format")
        if any(not isinstance(document.get(name), dict) for name in SECTIONS):
            raise ValueError("Incomplete publication receipt")
    # A history migration or other policy change must be reviewed separately.
    def header(document):
        return {k: v for k, v in document.items() if k not in SECTIONS}

    result = header(base)
    if header(upstream) != result or header(incoming) != result:
        raise ValueError("Publication metadata changed during rebase")
    changed = {}
    for section in SECTIONS:
        old, main, new = base[section], upstream[section], incoming[section]
        if old.keys() - main.keys() or old.keys() - new.keys():
            raise ValueError("Refusing to remove a protected publication entry")
        entries = dict(main)
        for key, item in new.items():
            if item == old.get(key) or item == main.get(key):
                continue
            if main.get(key) != old.get(key):
                raise ValueError(f"Competing private revisions of {section}/{key}")
            entries[key] = item
            if item.get("public_sha256") != (old.get(key) or {}).get("public_sha256"):
                path = "dashboard/" + key if section == "assets" else key
                changed[path] = item.get("public_sha256")
        for key, item in entries.items():
            path = PurePosixPath(key)
            if (not key or path.is_absolute() or ".." in path.parts or str(path) != key
                    or any(c in key for c in "\\\r\n:")):
                raise ValueError("Unexpected publication path")
            if (set(item) != {"public_sha256", "private_sha256"} or
                    not all(re.fullmatch("[a-f0-9]{64}", value) for value in item.values())):
                raise ValueError("Invalid publication digests")
        result[section] = entries
    return result, changed


INSIGHTS = "data/insights/manifest.json"
MEDIA = {"videos": "video_index", "podcasts": "podcast_index"}


def patch_media(base, main, incoming, media):
    from reconcile_insights_event_summary import apply_media_fields, is_publishable_manifest

    if not all(is_publishable_manifest(doc) for doc in (base, main, incoming)):
        raise ValueError("Cannot combine incomplete Insights manifests")
    if apply_media_fields(base, main, **media) != main:
        raise ValueError("Competing non-media edits to Insights")
    # Preserve the nightly event generation, including its exact summary.
    # A media publisher can also reserialize the same object with no edits.
    if base == main:
        return incoming
    return apply_media_fields(incoming, main, **media)


def media_changes(base, main, incoming, read):
    """Only a research rebuild rebasing over an independently published index."""
    old, live, new = (doc["assets"] for doc in (base, main, incoming))
    if (not all(INSIGHTS in assets for assets in (old, live, new))
            or live[INSIGHTS] in (old[INSIGHTS], new[INSIGHTS]) or new[INSIGHTS] == old[INSIGHTS]):
        return {}
    research = ["data/insights/" + k + ".json" for k in ("events", "registry", "letters", "consensus")]
    if (any(old.get(k) != live.get(k) for k in research)
            or not any(old.get(k) != new.get(k) for k in research)):
        return {}
    paths = {k: "dashboard/data/insights/" + k + ".json" for k in MEDIA}
    changed = subprocess.check_output(["git", "diff", "--name-only", "REBASE_HEAD^", "HEAD",
                                       "--", *paths.values()], text=True).splitlines()
    if not changed:
        return {}
    for path in changed:
        if read(":0:" + path) != read("HEAD:" + path):
            raise ValueError("Competing media index revisions")
    return {k: path in changed for k, path in paths.items()}


def verified_indexes(merged, media, read, *, legacy):
    """Older off-main media publishers could re-encode the old manifest verbatim."""
    import copy

    result = copy.deepcopy(merged)
    for name, changed in media.items():
        if not changed:
            continue
        index = json.loads(read(":0:dashboard/data/insights/" + name + ".json"))
        rows = index.get(MEDIA[name])
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid Insights media index")
        if legacy and name == "videos":
            # The published index is authoritative for these aggregates.
            # Do not copy stale depth or infer any missing episode details.
            from build_insights import analysis_depth
            result["video_count"] = len(rows)
            result["source_health"]["videos"] = {
                "status": "ok" if rows else "empty", "items": len(rows), "video_count": len(rows),
                "with_analysis": analysis_depth(rows),
                "claims": sum(int(row.get("claim_count") or 0) for row in rows),
                "as_of": index.get("video_newest_published"), "generated_at": index.get("generated_at"),
                "path": "data/insights/videos.json",
            }
            for key in ("video_status_counts", "video_newest_published"):
                if key in index and key in result:
                    result[key] = index[key]
        if legacy and name == "podcasts":
            # The slim episode index records analyses and claims, but cannot
            # certify transcript availability or the depth of reader summaries.
            if index.get("episode_count") != len(rows):
                raise ValueError("Invalid podcast episode count")
            if "episode_count" in result:
                result["episode_count"] = len(rows)
            result["source_health"]["podcasts"] = {
                "status": "ok" if rows else "empty", "items": len(rows), "episode_count": len(rows),
                "with_analysis": sum(bool(row.get("has_analysis")) for row in rows),
                "claims": sum(int(row.get("claim_count") or 0) for row in rows),
                "generated_at": index.get("generated_at"), "path": "data/insights/podcasts.json",
            }
        if result["source_health"].get(name, {}).get("items") != len(rows):
            raise ValueError("Insights media count does not match its staged index")
    return result


def preserve_media_merge(documents, result, media, read, storage):
    """Verify three immutable inputs, then publish and read back the private result."""
    from migrate_dashboard_sources import public_snapshot
    from private_dashboard_assets import decode_object_bytes
    from private_storage import PrivateStorage

    storage = storage if storage is not None else PrivateStorage()
    _, records = storage.snapshot()
    prefix = "dashboard-private/objects/"
    def load(document):
        digest = document["assets"][INSIGHTS]["private_sha256"]
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid private Insights digest")
        raw = storage.restore(prefix + digest, records=records)
        if not raw:
            raise RuntimeError("Missing private Insights manifest")
        return json.loads(decode_object_bytes(raw, digest))

    base, main, incoming = map(load, documents)
    merged = patch_media(base, main, incoming, media)
    merged = verified_indexes(merged, media, read, legacy=base == main)
    marker = read(":0:dashboard/" + INSIGHTS)
    receipt = result["assets"][INSIGHTS]
    if (hashlib.sha256(marker).hexdigest() != receipt["public_sha256"]
            or json.loads(marker) != public_snapshot(merged)):
        raise ValueError("Insights public placeholder would change")
    if merged == incoming:
        return
    raw = (json.dumps(merged, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()
    digest = hashlib.sha256(raw).hexdigest()
    storage.publish({prefix + digest: raw}, expected=records)
    if storage.restore(prefix + digest) != raw:
        raise RuntimeError("Private Insights merge failed verification")
    result["assets"][INSIGHTS] = {**receipt, "private_sha256": digest}


def resolve(*, storage=None):
    def read(*args):
        return subprocess.check_output(["git", "show", *args])

    documents = [json.loads(read(f":{stage}:{MANIFEST}")) for stage in (1, 2, 3)]
    base, upstream, incoming = documents
    media = media_changes(base, upstream, incoming, read)
    if media:
        # Handle just this object below. All other overlaps still fail closed.
        upstream = {**upstream, "assets": {**upstream["assets"], INSIGHTS: base["assets"][INSIGHTS]}}
    result, changed = merge(base, upstream, incoming)
    # Only compare staged public placeholders. A hydrated worktree is never proof.
    for key, expected in changed.items():
        if hashlib.sha256(read(f":0:{key}")).hexdigest() != expected:
            raise ValueError(f"Redacted content does not match its receipt for {key}")
    if media:
        preserve_media_merge(documents, result, media, read, storage)
    Path(MANIFEST).write_text(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n",
                              encoding="utf-8", newline="\n")


if __name__ == "__main__":
    resolve()
