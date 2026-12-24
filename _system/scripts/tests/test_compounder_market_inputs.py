"""The estimate and rate collectors: what they keep, and when they refuse to save. All figures invented."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compounder_market_inputs as inputs  # noqa: E402

TODAY = "2027-03-10"


def trend(now=5.0, before=4.0, growth=.12):
    """Two forecast periods in the shape Yahoo sends them, figures wrapped as {raw: …}."""
    def period(code, end, factor):
        return {"period": code, "endDate": end, "epsTrend": {"current": {"raw": now * factor}, "7daysAgo": {"raw": now * factor}, "30daysAgo": {"raw": before * factor},
                                                             "60daysAgo": {"raw": before * factor}, "90daysAgo": {"raw": before * factor}},
                "epsRevisions": {"upLast30days": {"raw": 3}, "downLast30days": {"raw": 1}},
                "earningsEstimate": {"growth": {"raw": growth}, "numberOfAnalysts": {"raw": 9}, "earningsCurrency": "USD"}, "revenueEstimate": {"growth": {"raw": .08}}}
    return [period("0q", "2027-03-31", .25), period("0y", "2027-12-31", 1), period("+1y", "2028-12-31", 1.1)]


def snapshot(feed, wanted, as_of=TODAY):
    return inputs.collect_estimates(as_of, read=feed, wanted={t: t for t in wanted})


def days(count, end=TODAY, value=lambda i: 4 + i / 100):
    last = date.fromisoformat(end)
    return [((last - timedelta(days=count - 1 - i)).isoformat(), value(i)) for i in range(count)]


def test_an_estimate_row_keeps_what_was_sent_and_leaves_gaps_empty():
    row = inputs.estimate_row(trend())
    assert row["currency"] == "USD"
    assert row["next_year"] == {"ends": "2028-12-31", "eps": {"now": 5.5, "days_7": 5.5, "days_30": 4.4, "days_60": 4.4, "days_90": 4.4}, "change_90d_pct": 25.0,
                                "growth_pct": 12.0, "raised_30d": 3.0, "cut_30d": 1.0, "analysts": 9.0, "revenue_growth_pct": 8.0}
    bare = inputs.estimate_row([{"period": "+1y", "epsTrend": {"current": 2.0}}])["next_year"]
    assert bare["eps"]["now"] == 2.0 and bare["change_90d_pct"] is None and bare["growth_pct"] is None and bare["analysts"] is None
    assert inputs.estimate_row([{"period": "+1y", "epsTrend": {"current": None}}]) == {}
    assert inputs.estimate_row(None) == {} and inputs.estimate_row(["junk"]) == {}


@pytest.mark.parametrize("now, before, expected", [(5, 4, 25.0), (4, 5, -20.0), (1, 0, None), (1, -2, None), (None, 2, None), (float("nan"), 2, None)])
def test_a_change_from_a_loss_or_nothing_is_not_a_percentage(now, before, expected):
    assert inputs.change_pct(now, before) == expected


def test_one_failing_company_is_named_and_the_others_are_kept():
    tries = []

    def feed(symbol):
        if symbol == "BAD":
            tries.append(symbol)
            raise TimeoutError("slow")
        return [] if symbol == "NONE" else trend()
    got = snapshot(feed, ["AAA", "BAD", "NONE"])
    assert list(got["rows"]) == ["AAA"] and got["wanted"] == 3
    assert got["missing"] == {"BAD": "TimeoutError", "NONE": "Yahoo has no next-year estimate"}
    assert len(tries) == 2, "one retry, no more"


def test_too_few_companies_raises_the_alarm():
    names = [f"T{i}" for i in range(10)]
    good = snapshot(lambda s: trend(), names)
    assert inputs.estimate_alarms(good) == []
    edge = snapshot(lambda s: [] if s in names[:2] else trend(), names)
    assert inputs.estimate_alarms(edge) == [], "eight of ten is enough"
    thin = snapshot(lambda s: [] if s in names[:3] else trend(), names)
    assert inputs.estimate_alarms(thin) == ["only 7 of 10 companies have an estimate"]


def test_a_frozen_estimate_feed_raises_the_alarm_and_a_moving_one_does_not():
    names = [f"T{i}" for i in range(20)]
    first = snapshot(lambda s: trend(), names, "2027-03-03")
    frozen = snapshot(lambda s: trend(), names)
    assert "the feed looks frozen" in inputs.estimate_alarms(frozen, first)[0]
    assert inputs.estimate_alarms(snapshot(lambda s: trend(), names, "2027-03-05"), first) == [], "two days apart may honestly match"
    moving = snapshot(lambda s: trend(5.01) if s in names[:2] else trend(), names)
    assert inputs.estimate_alarms(moving, first) == [], "two of twenty moved"


def rates(rows=None, as_of=TODAY, **changed):
    feed = {key: rows or days(40) for key in inputs.RATES}
    feed.update(changed)
    return inputs.collect_rates(as_of, read=lambda key: (feed[key], None if feed[key] else "TimeoutError"))


def test_rates_that_are_missing_old_or_stuck_raise_the_alarm():
    assert inputs.rate_alarms(rates()) == {}
    assert inputs.rate_alarms(rates(DGS10=[])) == {"DGS10": "10-year Treasury: no data"}
    assert inputs.rate_alarms(rates(DGS10=days(40, "2027-03-02"))) == {"DGS10": "10-year Treasury: last reading is 8 days old"}
    stuck = inputs.rate_alarms(rates(DGS10=days(40, value=lambda i: 4.37)))
    assert stuck == {"DGS10": "10-year Treasury: the last 8 readings are all the same"}, "the log is public, so the reading is not named"
    assert inputs.rate_alarms(rates(DFF=days(40, value=lambda i: 4.0))) == {}, "the Fed funds rate is honestly flat between meetings"
    assert inputs.rate_alarms(rates(NFCI=days(40, "2027-02-26"))) == {}, "a weekly series is allowed two weeks"
    back = inputs.rate_alarms(rates(as_of="2027-03-06", DGS2=days(30, "2027-03-04")), rates(days(40, "2027-03-06"), "2027-03-06"))
    assert back == {"DGS2": "2-year Treasury: history went backwards, from 2027-03-06 to 2027-03-04"}


def test_a_reading_after_the_chosen_day_is_not_used():
    got = rates(days(40, "2027-03-20"))
    assert {row["rows"][-1][0] for row in got["series"].values()} == {TODAY}


def test_the_backdrop_compares_with_the_last_reading_at_least_that_old():
    shown = {row["id"]: row for row in inputs.backdrop(rates(days(400)))}
    ten = shown["DGS10"]
    assert (ten["value"], ten["change_30d"], ten["change_1y"]) == (7.99, .3, 3.65)
    assert (ten["low_1y"], ten["high_1y"]) == (4.34, 7.99)
    short = inputs.backdrop(rates(days(20)))[0]
    assert short["change_30d"] is None and short["change_1y"] is None
    assert [row["id"] for row in inputs.backdrop(rates(DGS10=[]))] == [key for key in inputs.RATES if key != "DGS10"]


def run(monkeypatch, what, folder, feed, *extra, as_of=TODAY):
    monkeypatch.setattr(getattr(inputs, "collect_" + what), "__defaults__", (feed, *getattr(inputs, "collect_" + what).__defaults__[1:]))
    return inputs.main([what, str(folder), "--as-of", as_of, *extra])


def test_an_alarm_saves_nothing_and_a_good_run_saves_one_file(tmp_path, monkeypatch, capsys):
    kept = tmp_path / "rates"
    assert run(monkeypatch, "rates", tmp_path, lambda key: ([], "TimeoutError")) == 1
    assert not kept.exists() and "ALARM, snapshot not saved" in capsys.readouterr().err
    assert run(monkeypatch, "rates", tmp_path, lambda key: (days(40), None)) == 0
    saved = json.loads((kept / f"{TODAY}.json").read_text(encoding="utf-8"))
    assert saved["schema"] == "compounder_rates.v1" and set(saved["series"]) == set(inputs.RATES)
    # The next day's run compares itself with that one, and a feed that lost its last days is caught.
    assert run(monkeypatch, "rates", tmp_path, lambda key: (days(40, "2027-03-08"), None), as_of="2027-03-11") == 1
    assert "history went backwards" in capsys.readouterr().err and [p.name for p in kept.iterdir()] == [f"{TODAY}.json"]


def test_one_missing_rate_does_not_hold_back_the_others(tmp_path, monkeypatch, capsys):
    outputs = tmp_path / "outputs.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    without = lambda key, end: ([], "TimeoutError") if key == "DGS10" else (days(40, end), None)  # noqa: E731
    # Nothing earlier to fall back on: the series is left out, never filled.
    assert run(monkeypatch, "rates", tmp_path / "new", lambda key: without(key, TODAY)) == 1
    first = json.loads((tmp_path / "new/rates" / f"{TODAY}.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in inputs.backdrop(first)] == [key for key in inputs.RATES if key != "DGS10"]
    assert run(monkeypatch, "rates", tmp_path, lambda key: (days(40), None)) == 0
    outputs.write_text("", encoding="utf-8")
    assert run(monkeypatch, "rates", tmp_path, lambda key: without(key, "2027-03-11"), as_of="2027-03-11") == 1
    saved = json.loads((tmp_path / "rates/2027-03-11.json").read_text(encoding="utf-8"))
    assert {row["id"]: row["as_of"] for row in inputs.backdrop(saved)} == {key: TODAY if key == "DGS10" else "2027-03-11" for key in inputs.RATES}
    assert saved["series"]["DGS10"]["error"] == "10-year Treasury: no data"
    assert "ALARM, the rest was saved: 10-year Treasury: no data" in capsys.readouterr().err and outputs.read_text(encoding="utf-8") == "saved=true\n"
    outputs.write_text("", encoding="utf-8")
    assert run(monkeypatch, "rates", tmp_path, lambda key: ([], "TimeoutError"), as_of="2027-03-12") == 1
    assert outputs.read_text(encoding="utf-8") == "" and not (tmp_path / "rates/2027-03-12.json").exists(), "nothing was read, so nothing is published"


def test_weekly_estimates_wait_for_their_week_and_notice_a_frozen_feed(tmp_path, monkeypatch, capsys):
    asked = []

    def feed(symbol):
        asked.append(symbol)
        return trend()
    monkeypatch.setattr(inputs, "names", lambda: {"AAA": "AAA", "BBB": "BBB"})
    weekly = lambda day, now=feed: run(monkeypatch, "estimates", tmp_path, now, "--every", "6", as_of=day)  # noqa: E731
    assert weekly("2027-03-01") == 0 and len(asked) == 2
    assert weekly("2027-03-01") == 0 and weekly("2027-03-05") == 0 and len(asked) == 2, "too soon, so nothing is read"
    assert weekly("2027-03-08") == 1 and "the feed looks frozen" in capsys.readouterr().err
    assert weekly("2027-03-09", lambda s: trend(5.2)) == 0
    assert sorted(p.stem for p in (tmp_path / "estimates").iterdir()) == ["2027-03-01", "2027-03-09"]


def test_a_folder_git_would_pick_up_is_refused(tmp_path):
    repo = tmp_path / "repo"
    (repo / "kept").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("hidden/\n", encoding="utf-8")
    assert inputs.inside_git(repo / "kept") and inputs.inside_git(repo / "kept/not/there/yet") and not inputs.inside_git(repo / "hidden/desk")
    with pytest.raises(SystemExit):
        inputs.main(["rates", str(repo / "kept")])


def test_a_key_never_reaches_an_error_message(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "secret-key")
    asked = []

    def refuse(url, timeout):
        asked.append(url)
        raise OSError(url)
    monkeypatch.setattr(inputs.urllib.request, "urlopen", refuse)
    rows, error = inputs.read_fred("DGS10")
    assert rows == [] and error == "API OSError; OSError"
    assert "secret-key" in asked[0] and "secret-key" not in asked[1] + error


def test_the_watchlist_and_owned_stocks_are_both_read():
    wanted = inputs.names()
    roster = [c["ticker"] for c in json.loads(inputs.ROSTER.read_text(encoding="utf-8"))["companies"]]
    assert set(roster) <= set(wanted) and wanted["8697.T"] == "8697.T" and wanted["CSU"] == "CSU.TO"
