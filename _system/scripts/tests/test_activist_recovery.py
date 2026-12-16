"""Recover only complete scans. Keep weekly discovery progress across attempts."""
import json
from datetime import datetime, timezone
from pathlib import Path
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_activist_freshness as freshness
import sec_filer_discovery as discovery
import scan_activist_sources as scan


def test_reuse_needs_each_collection_and_every_current_holding():
    now = datetime(2026, 12, 15, 18, tzinfo=timezone.utc)
    stamp = "2026-12-15T14:00:00Z"
    state = {phase: {"last_run": dict(at=stamp, total=1, scanned=1, remaining=0, failed=0)}
             for phase in ("sec", "sites", "wires")}
    state["sec"]["last_scanned"] = {"AAA": stamp}
    assert freshness.reusable_scan(state, ["AAA"], now)
    assert not freshness.reusable_scan(state, ["AAA", "NEW"], now)
    state["sec"]["last_run"]["failed"] = 1
    assert not freshness.reusable_scan(state, ["AAA"], now)
    state["sec"]["last_run"]["failed"] = 0
    state["wires"]["last_run"]["at"] = "2026-12-14T14:00:00Z"
    assert not freshness.reusable_scan(state, ["AAA"], now)


def test_discovery_resumes_only_incomplete_firms(tmp_path, monkeypatch):
    out = tmp_path / "discovery.json"
    state = {}
    calls = []
    monkeypatch.setattr(scan, "DISCOVERY_OUTPUT", out)
    monkeypatch.setattr(discovery, "active_firms", lambda: [{"id": "a"}, {"id": "b"}])
    monkeypatch.setattr(discovery, "firm_has_ingest", lambda *_: True)
    monkeypatch.setattr(discovery, "portfolio_tickers", lambda: [])
    monkeypatch.setattr(discovery, "_issuer_cik_to_ticker", lambda *_: {})
    monkeypatch.setattr(discovery, "_portfolio_stamp", lambda: ())
    def one_firm(firm_ids, **kwargs):
        calls.extend(firm_ids)
        return dict(complete=True, rows=[], firm_count=1, resolved_firm_count=1,
                    lookup_error_count=int(len(calls) == 1))
    monkeypatch.setattr(discovery, "discover", one_firm)
    assert not scan.run_discovery_phase(state, scan.Budget(1), scan_date="2026-12-15")
    assert not out.exists()
    assert state["discovery"]["progress"]["remaining"] == 1
    assert "last_completed_at" not in state["discovery"]
    assert scan.run_discovery_phase(state, scan.Budget(1), scan_date="2026-12-16")
    assert calls == ["a", "b", "a"]
    assert json.loads(out.read_text())["resolved_firm_count"] == 2
    assert "progress" not in state["discovery"]


def test_vault_must_match_rebased_receipts_and_timeouts_fit():
    path = Path(__file__).resolve().parents[3] / ".github/workflows/data-pipeline.yml"
    job = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["activist"]
    steps = job["steps"]
    vault = next(i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/checkout-vault")
    checks = [i for i, s in enumerate(steps) if s.get("with", {}).get("scan-checkpoint") == "true"]
    snapshot = next(i for i, s in enumerate(steps) if s.get("id") == "snapshot")
    rebuild = next(i for i, s in enumerate(steps) if s.get("id") == "phase_rebuild")
    assert vault < checks[0] < checks[1] < snapshot < rebuild
    assert "cmp -s dashboard/private-assets.json" in steps[snapshot]["run"]
    assert "steps.snapshot.outputs.reuse" in steps[rebuild]["with"]["reuse-checked-vault"]
    assert sum(step["timeout-minutes"] for step in steps) + 10 <= job["timeout-minutes"] <= 300
    assert not any("--fetch-sec" in s.get("run","") for s in steps)


def test_scan_clock_uses_completed_inputs_on_a_resumed_finalize(tmp_path):
    stamp = "2026-12-15T14:00:00Z"
    now = datetime(2026, 12, 15, 18, tzinfo=timezone.utc)
    state = {name: {"last_run": dict(at=stamp, total=1, scanned=1, remaining=0, failed=0)}
             for name in ("sec", "sites")}
    state["sec"]["last_scanned"] = {"AAA": stamp}
    state["sites"]["last_run"]["at"] = "2026-12-15T14:10:00Z"
    state["wires"] = {"last_run": dict(at="2026-12-15T14:20:00Z", hits=0)}
    done = dict(at="2026-12-15T17:00:00Z", stage="done", tickers=1, budget_hit=False)
    state["finalize"] = {"last_run": done}
    assert freshness.completed_scan_at(state, ["AAA"], now) == stamp
    assert not freshness.completed_scan_at(state, ["NEW"], now)
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps(state))
    path = tmp_path / "feed.json"
    def check(last):
        path.write_text(json.dumps(dict(generated_at="2026-12-15T18:00:00Z", last_scan=last,
                                        feed=[{"id": "one"}], summary={"activist_row_count": 1})))
        return freshness.check(now=now, min_rows=1, state_path=state_file, tickers=["AAA"], feed_path=path)[0]
    assert check(stamp)
    assert not check("2026-10-27T13:06:41Z")
    assert not check(done["at"])
    assert not check(None)
    done["budget_hit"] = True
    assert not freshness.completed_scan_at(state, ["AAA"], now)
    done["budget_hit"] = False
    state["wires"]["last_run"]["at"] = "2026-12-15T17:05:00Z"
    assert not freshness.completed_scan_at(state, ["AAA"], now)
