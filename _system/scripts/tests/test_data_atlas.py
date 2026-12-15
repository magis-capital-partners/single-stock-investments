import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_data_atlas as atlas


def test_atlas_tab_and_display_contract():
    dash = atlas.DASH
    html = (dash / "index.html").read_text(encoding="utf-8")
    assert 'data-view="atlas" data-parent-view="atlas" href="#/atlas"' in html
    assert "view === 'atlas' ? 'atlas'" in html
    display = json.loads((dash / "display-registry.json").read_text(encoding="utf-8"))
    assert any(view["path"] == "#/atlas" and view["sources"] == ["atlas"] for view in display["views"])


def test_atlas_uses_dashboard_navigation_and_display_settings():
    dash = atlas.DASH
    html = (dash / "index.html").read_text(encoding="utf-8")
    assert 'id="atlas-subnav"' in html
    assert "frame.src = 'atlas/'" not in html
    nav = html.split('id="atlas-subnav"', 1)[1].split('</nav>', 1)[0]
    chapters = re.findall(r'href="(#/atlas[^"]*)"', nav)
    assert chapters == ["#/atlas", "#/atlas/overview", "#/atlas/trace", "#/atlas/clock",
                        "#/atlas/databases", "#/atlas/views", "#/atlas/api"]
    registry = json.loads((dash / "display-registry.json").read_text(encoding="utf-8"))
    assert next(v for v in registry["views"] if v["path"] == "#/atlas")["prefix"]
    assert {case["route"] for case in registry["cases"] if case.get("view") == "#/atlas"} == set(chapters)
    css = (dash / "atlas/atlas.css").read_text(encoding="utf-8")
    assert "#atlas-panel" in css and "var(--bg-card)" in css and "var(--font-mono)" in css
    assert not re.search(r"#[0-9a-fA-F]{6}\b", css)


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
