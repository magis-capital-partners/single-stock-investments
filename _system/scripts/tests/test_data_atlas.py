import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_data_atlas as atlas


def test_build_from_migrations_and_schedules(tmp_path):
    atlas.build(tmp_path)
    data = json.loads((tmp_path / "atlas/catalog.json").read_text(encoding="utf-8"))
    assert ["43 16 * * 1-5", "America/New_York"] in data["jobs"]["market-close"]["slots"]
    assert "api/v2/portfolio/rs-pilot" in data["api"]
    tables = {d["code"]: d["t"] for d in data["db"]}
    assert "price_observations" not in tables["DB"]
    assert "rs_events" in tables["RS"]
    assert "fl_letters" in tables["FL"]
    assert len(data["r"]) == 30
    for route in data["r"]:
        assert len(route) in (12, 13)
        if route[10] in tables:
            assert set(route[11].split()).issubset(tables[route[10]])
        if route[7] != "—":
            assert set(route[7].split()).issubset(data["jobs"])
