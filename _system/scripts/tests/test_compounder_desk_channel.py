"""The owner's private file: what it holds, what it refuses, and how it is stored. All figures invented."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compounder_desk_channel as channel  # noqa: E402
from test_compounder_desk import POLICY, model  # noqa: E402

NOW = datetime(2027, 3, 10, 21, tzinfo=timezone.utc)
MODEL = {**model(), "report": {**model()["report"], "period": "2026-12-31", "filed": "2027-02-10"}}
CLAIM = {"ticker": "AAA", "who": "A fund", "date": "2027-02-01", "doc": "January letter", "stance": "owns", "what": "Expects 10% growth", "measure": "growth_pct", "value": 10}


class Store:
    """Private storage and the page's bucket, in memory."""
    def __init__(self):
        self.records, self.files = {}, {}
        self.objects = SimpleNamespace(http=self, base="/bucket/")

    def request(self, method, name, body=None, *, limit):
        if method == "PUT":
            self.files[name] = body
        return self.files.get(name)

    def snapshot(self):
        return "commit", self.records.copy()

    def restore(self, path, *, records):
        return records[path]

    def publish(self, files, *, expected):
        assert self.records == expected
        self.records.update(files)


def save(folder, name, value):
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def estimates(day, now=5.0):
    eps = {"now": now, "days_7": now, "days_30": 4.8, "days_60": 4.7, "days_90": 4.5}
    return {"schema": "compounder_estimates.v1", "as_of": day, "source": "A free feed", "wanted": 2, "missing": {"BBB": "none"},
            "rows": {"AAA": {"symbol": "AAA", "currency": "USD", "this_year": {"eps": eps}, "next_year": {"eps": eps, "ends": "2028-12-31", "change_90d_pct": 11.1, "growth_pct": 9}}}}


def rates(day):
    return {"schema": "compounder_rates.v1", "as_of": day, "source": "A public source", "series": {"DGS10": {"label": "10-year Treasury", "rows": [["2027-02-01", 4.0], [day, 4.2]]}}}


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "desk"
    save(root, "policy.json", POLICY)
    save(root, "models/AAA.json", {**MODEL, "ticker": "AAA", "made_on": "2027-03-01"})
    save(root, "claims.json", {"claims": [CLAIM, {**CLAIM, "who": "Another fund", "date": "2027-03-01", "value": None, "measure": None}]})
    save(root, "estimates/2027-03-02.json", estimates("2027-03-02", 4.9))
    save(root, "estimates/2027-03-09.json", estimates("2027-03-09"))
    save(root, "rates/2027-03-09.json", rates("2027-03-09"))
    save(root, "notes.json", {"private": "left alone"})
    return root


def test_the_joined_file_takes_the_newest_snapshots_and_the_newest_claims_first(folder):
    desk = channel.build(folder, NOW)
    assert channel.problems(folder, desk) == []
    assert desk["schema"] == "compounder-desk/1" and list(desk["models"]) == ["AAA"] and desk["reviews"] == {}
    assert [c["who"] for c in desk["claims"]["AAA"]] == ["Another fund", "A fund"]
    assert desk["estimates"]["as_of"] == "2027-03-09" and desk["estimates"]["snapshots"] == 2 and desk["estimates"]["missing"] == ["BBB"]
    assert desk["estimates"]["rows"]["AAA"]["eps"] == 5.0 and desk["estimates"]["rows"]["AAA"]["analysts"] is None
    assert desk["rates"]["rows"][0]["value"] == 4.2 and "notes" not in json.dumps(desk)


@pytest.mark.parametrize("change, says", [
    (lambda p: p["hurdles"].update(start_pct=20), "out of order"), (lambda p: p["sizes"].reverse(), "rise with return"), (lambda p: p.update(sizes=[]), "rise with return"),
    (lambda p: p["sizes"][0].update(return_pct=p["hurdles"]["start_pct"] + .5), "start at the first return target"), (lambda p: p["sell_review"].pop("price_to_value"), "sell-review"),
    (lambda p: p.pop("models"), "how old")])
def test_an_incomplete_policy_is_refused(folder, change, says):
    policy = json.loads(json.dumps(POLICY))
    change(policy)
    save(folder, "policy.json", policy)
    assert any(says in text for text in channel.problems(folder, channel.build(folder, NOW)))


def with_confidence(**changes):
    # Levels of confidence that match the return targets of the invented policy.
    start, full = POLICY["hurdles"]["start_pct"], POLICY["hurdles"]["full_pct"]
    error = 3.0
    level = lambda pct: channel.engine.confidence(pct, {"confidence": {"counted": .6, "error_pts": error}})["sure"]  # noqa: E731
    return {**POLICY, "confidence": {"counted": .6, "error_pts": error, "near_sure": 52, "start_sure": level(start), "full_sure": level(full), "full_size_pct": 6, **changes}}


@pytest.mark.parametrize("policy, says", [
    (with_confidence(), None), (with_confidence(error_pts=None), "are incomplete"), (with_confidence(near_sure=99), "must rise"), (with_confidence(counted=0), "must rise"),
    (with_confidence(near_sure=with_confidence()["confidence"]["start_sure"] - .5), "first purchase would have no size"),
    (with_confidence(full_sure=100), "must rise"), (with_confidence(counted=.3), "for the first purchase works out at a return of"),
    ({**POLICY, "models": {**POLICY["models"], "carry": {"cash_pct": 10, "sales_pct": 5}}}, None), ({**POLICY, "models": {**POLICY["models"], "carry": {"cash_pct": 10}}}, "brought forward is incomplete")])
def test_confidence_settings_have_to_agree_with_the_return_targets(folder, policy, says):
    save(folder, "policy.json", policy)
    found = channel.problems(folder, channel.build(folder, NOW))
    assert any(says in text for text in found) if says else found == []


@pytest.mark.parametrize("change, says", [({"who": ""}, "needs a company"), ({"date": "Feb 2027"}, "YYYY-MM-DD"), ({"stance": "loves"}, "stance"), ({"measure": None}, "needs the measure")])
def test_a_claim_without_its_source_is_refused(change, says):
    assert channel.claim_problems([CLAIM]) == []
    assert any(says in text for text in channel.claim_problems([{**CLAIM, **change}]))


def test_a_model_under_the_wrong_name_or_date_and_a_review_without_a_reason_are_refused(folder):
    save(folder, "models/ZZZ.json", {**MODEL, "ticker": "AAA", "made_on": "2027-04-01"})
    save(folder, "reviews.json", {"AAA": {"since": "2027-03-01", "reason": " "}})
    found = channel.problems(folder, channel.build(folder, NOW))
    assert "ZZZ: the file holds a model of AAA" in found and "ZZZ: the model is dated in the future" in found and "AAA: a review needs a date and a reason" in found


def test_publishing_stores_every_piece_first_and_restoring_brings_back_the_newest(folder, tmp_path):
    store = Store()
    desk = channel.publish(store, folder, NOW)
    served = store.files["/bucket/" + channel.DELIVERY]
    assert json.loads(served) == desk
    kept = {name.removeprefix(channel.ARCHIVE) for name in store.records}
    assert kept == {"policy.json", "models/AAA.json", "claims.json", "estimates/2027-03-02.json", "estimates/2027-03-09.json", "rates/2027-03-09.json", "index.json", "desk.json"}
    fresh = tmp_path / "fresh"
    names = channel.restore(store, fresh)
    assert set(names) == {"policy.json", "models/AAA.json", "claims.json", "estimates/2027-03-09.json", "rates/2027-03-09.json"}
    with pytest.raises(ValueError, match="empty folder"):
        channel.restore(store, fresh)
    # A later run that starts from those pieces keeps the older snapshot listed and counted.
    save(fresh, "estimates/2027-03-16.json", estimates("2027-03-16", 5.2))
    later = channel.publish(store, fresh, NOW.replace(day=16))
    assert later["estimates"]["snapshots"] == 3
    assert "estimates/2027-03-02.json" in json.loads(store.records[channel.INDEX])["files"]
    # The owner's own folder has not seen that snapshot. Publishing a new model there must not go back a week.
    save(folder, "models/BBB.json", {**MODEL, "ticker": "BBB", "made_on": "2027-03-10"})
    mine = channel.publish(store, folder, NOW.replace(day=17))
    assert mine["estimates"]["as_of"] == "2027-03-16" and mine["estimates"]["snapshots"] == 3 and set(mine["models"]) == {"AAA", "BBB"}


def test_the_scheduled_run_cannot_put_an_older_model_back(folder, tmp_path):
    store, lane = Store(), tmp_path / "lane"
    channel.publish(store, folder, NOW)
    channel.restore(store, lane)
    save(folder, "models/AAA.json", {**MODEL, "ticker": "AAA", "made_on": "2027-03-09"})     # the owner publishes meanwhile
    channel.publish(store, folder, NOW)
    save(lane, "rates/2027-03-10.json", rates("2027-03-10"))
    with pytest.raises(ValueError, match="Changed elsewhere since this folder was last in step: models/AAA.json"):
        channel.publish(store, lane, NOW)
    assert json.loads(store.files["/bucket/" + channel.DELIVERY])["models"]["AAA"]["made_on"] == "2027-03-09"
    # A second folder that never restored anything is held to the same rule, and removing a model on purpose still works.
    other = tmp_path / "other"
    save(other, "policy.json", POLICY)
    with pytest.raises(ValueError, match="claims.json, models/AAA.json"):
        channel.publish(store, other, NOW)
    late = tmp_path / "late"
    channel.restore(store, late)
    (folder / "models/AAA.json").unlink()
    assert channel.publish(store, folder, NOW)["models"] == {}
    # A folder that still holds the removed model does not bring it back.
    with pytest.raises(ValueError, match=r"models/AAA\.json \(removed\)"):
        channel.publish(store, late, NOW)
    assert json.loads(store.files["/bucket/" + channel.DELIVERY])["models"] == {}


def test_of_two_runs_that_finish_together_the_page_keeps_the_newer_file(folder, tmp_path):
    class Overtaken(Store):
        """The moment this run has written the page's copy, another run publishes a newer file."""
        newer = None

        def request(self, method, name, body=None, *, limit):
            answer = super().request(method, name, body, limit=limit)
            if method == "PUT" and self.newer is not None:
                self.records[channel.ARCHIVE + "desk.json"], self.newer = self.newer, None
            return answer
    store = Overtaken()
    store.newer = b'{"schema": "compounder-desk/1", "from": "the other run"}'
    channel.publish(store, folder, NOW)
    assert json.loads(store.files["/bucket/" + channel.DELIVERY])["from"] == "the other run"

    class Restless(Store):
        def request(self, method, name, body=None, *, limit):
            if method == "PUT":
                self.records[channel.ARCHIVE + "desk.json"] = b"%d" % len(self.files.setdefault("log", []))
                self.files["log"].append(name)
            return super().request(method, name, body, limit=limit)
    with pytest.raises(RuntimeError, match="kept changing"):
        channel.publish(Restless(), folder, NOW)


def test_a_problem_or_a_bad_copy_never_replaces_what_the_page_reads(folder):
    store = Store()
    channel.publish(store, folder, NOW)
    before = store.files["/bucket/" + channel.DELIVERY]
    save(folder, "claims.json", {"claims": [{**CLAIM, "who": ""}]})
    with pytest.raises(ValueError, match="Not published"):
        channel.publish(store, folder, NOW)
    save(folder, "claims.json", {"claims": [CLAIM]})

    class Garbled(Store):
        def restore(self, path, *, records):
            return b"garbled" if path.endswith("policy.json") else super().restore(path, records=records)
    broken = Garbled()
    with pytest.raises(RuntimeError, match="did not read back"):
        channel.publish(broken, folder, NOW)
    assert broken.files == {} and store.files["/bucket/" + channel.DELIVERY] == before


def test_a_changed_or_unexpected_piece_is_not_restored(folder, tmp_path):
    store = Store()
    channel.publish(store, folder, NOW)
    store.records[channel.ARCHIVE + "policy.json"] = b"{}"
    with pytest.raises(RuntimeError, match="changed: policy.json"):
        channel.restore(store, tmp_path / "a")
    index = json.loads(store.records[channel.INDEX])
    index["files"] = {"../escape.json": "x"}
    store.records[channel.INDEX] = channel.encode(index)
    with pytest.raises(ValueError, match="Unexpected private piece"):
        channel.restore(store, tmp_path / "b")
    assert channel.restore(Store(), tmp_path / "c") == []


def test_a_folder_git_would_pick_up_is_refused(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    with pytest.raises(SystemExit):
        channel.main(["build", str(tmp_path / "desk")])
