"""Generate the owner dashboard's atlas from release inputs, without querying production."""
import json
import sqlite3
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DASH = ROOT / "dashboard"


def schema(code, directory):
    # SQL is versioned with the application. Never copy live rows, account IDs,
    # restore metadata or database credentials into the artifact.
    db = sqlite3.connect(":memory:")
    try:
        for migration in sorted(directory.glob("*.sql")):
            db.executescript(migration.read_text(encoding="utf-8"))
        tables = {}
        for (key,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            if key.startswith("sqlite_"):
                continue
            tables[key] = {
                "cols": [[name, kind, pk, nn] for _, name, kind, nn, _, pk in
                         db.execute("SELECT * FROM pragma_table_info(?)", (key,))],
                "refs": [[col, target, parent] for _, _, target, col, parent, *_ in
                         db.execute("SELECT * FROM pragma_foreign_key_list(?)", (key,))],
            }
        return {"code": code, "name": code if code == "DB" else "REVERSE_SPLITS", "t": tables}
    finally:
        db.close()


def catalog():
    jobs = {}
    for file in sorted((ROOT / ".github/workflows").glob("*.yml")):
        doc = yaml.load(file.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        triggers = doc.get("on") or {}
        jobs[file.stem] = {
            "title": doc.get("name", file.stem), "events": list(triggers),
            "slots": [[s["cron"], s.get("timezone", "UTC")] for s in triggers.get("schedule", [])],
            "jobs": list(doc.get("jobs", {})), "runs": [],
        }
    graph = json.loads((ROOT / "_system/graph/graph_sources.json").read_text(encoding="utf-8"))
    lanes = {s["name"]: Path(s["workflow_file"]).stem for s in graph["lanes"] if s.get("workflow_file")}
    cadence = {s["name"]: s["cadence_cron"] for s in graph["lanes"] if s.get("cadence_cron")}
    main = schema("DB", DASH / "cloudflare/migrations")
    # Publish table metadata without shipping the private SQL migrations.
    split = json.loads((ROOT / "_system/reference/atlas-rs-schema.json").read_text(encoding="utf-8"))
    letters = {"code": "FL", "name": "FUND_LETTERS_DB",
               "t": {k: v for k, v in main["t"].items() if k.startswith("fl_")}}
    paths = (ROOT / "_system/reference/atlas-routes.txt").read_text(encoding="utf-8")
    api = sorted(file.relative_to(DASH / "functions").with_suffix("").as_posix()
                 for file in (DASH / "functions/api").rglob("*.js") if not file.name.startswith("_"))
    return {"jobs": jobs, "lanes": lanes, "cadence": cadence, "db": [main, split, letters], "api": api,
            "r": [line.split("|") for line in paths.splitlines() if line.strip()]}


def build(site):
    target = site / "atlas"
    target.mkdir(parents=True, exist_ok=True)
    data = catalog()
    observation = target / "public-observation.json"
    if observation.is_file():
        data["publicFunds"] = json.loads(observation.read_text(encoding="utf-8"))
        observation.unlink()
    # Read the staged news file, including only its source clock.
    news = site / "data/portfolio_news.json"
    if news.is_file():
        data["news"] = json.loads(news.read_text(encoding="utf-8")).get("build_time")
    (target / "catalog.json").write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    build(ROOT / "_cf_project/site")
