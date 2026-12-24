"""The covered-call paper record: when a month opens, how it settles, and what it refuses. Stocks are invented."""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import covered_call_paper as paper  # noqa: E402

ENTRY, EXPIRY = "2027-01-15", "2027-02-19"
BEFORE, AFTER = datetime(2027, 1, 15, 17, tzinfo=timezone.utc), datetime(2027, 2, 19, 21, 30, tzinfo=timezone.utc)


def call(symbol, *, delta=.2, strike=105.0, stock=100.0, bid=1.0, why=None, cover=50, value=20, liquid=True, veto=False, outside=False, expiry=EXPIRY):
    return {"symbol": symbol, "delta": delta, "strike": strike, "stock": stock, "bid": bid, "expiry": expiry, "score": 4 if why is None else 2, "liquid": liquid,
            "earnings_veto": veto, "value_bp": value, "cover_pct": cover if why is None else 0, "blocked": why, "outside": outside}


def scan(rows, day=ENTRY, coverage=.95, failed_days=()):
    return {"trading_date": day, "generated_at": day + "T15:00:00Z", "coverage": coverage, "failed_days": list(failed_days), "rows": rows}


def chart(closes, splits=()):
    stamp = lambda day: int(datetime.fromisoformat(day + "T14:30:00+00:00").timestamp())  # noqa: E731
    return {"chart": {"result": [{"timestamp": [stamp(d) for d in closes], "indicators": {"quote": [{"close": list(closes.values())}]},
                                  "events": {"splits": {str(i): {"date": stamp(d), "numerator": n, "denominator": m} for i, (d, n, m) in enumerate(splits)}}}]}}


def feed(ends, start=100.0):
    return lambda symbol, entered: chart({ENTRY: start, EXPIRY: ends[symbol]}) if symbol in ends else None


def near(value):
    return pytest.approx(value, abs=.11)        # figures are kept to a tenth of a basis point


def fresh():
    return {"schema": paper.SCHEMA, "updated_at": None, "months": []}


@pytest.mark.parametrize("year, month, day", [(2027, 1, 15), (2027, 2, 19), (2027, 6, 17), (2025, 4, 17)])
def test_the_monthly_expiry_is_the_third_friday_or_the_session_before_a_holiday(year, month, day):
    assert paper.monthly_expiry(year, month) == date(year, month, day)      # Juneteenth 2027 and Good Friday 2025 both move it to Thursday


def test_a_month_opens_once_in_its_window_and_only_from_a_good_scan():
    assert paper.expiry_to_open(date(2027, 1, 14)) is None, "36 days out is early"
    assert paper.expiry_to_open(date(2027, 1, 15)) == date(2027, 2, 19) == paper.expiry_to_open(date(2027, 1, 20))
    assert paper.expiry_to_open(date(2027, 1, 21)) is None, "29 days out is late"
    log = fresh()
    assert paper.open_month(log, scan([call("AAA")], coverage=.79), set()) is None
    assert paper.open_month(log, scan([call("AAA", expiry="2027-02-12")]), set()) is None, "a weekly expiry is not the month"
    rows = [call("AAA"), call("AAA", delta=.3), call("BBB", why="score"), call("CCC-B", why="thin", liquid=False, value=None, outside=True)]
    month = paper.open_month(log, scan(rows), {"CCC.B"})
    assert [(r["symbol"], r["delta"], r["why"], r["fair"], r["followed"], r["index"]) for r in month["rows"]] == [
        ("AAA", .2, None, True, False, True), ("BBB", .2, "score", True, False, True), ("CCC-B", .2, "thin", False, True, False)]
    assert paper.open_month(log, scan(rows, "2027-01-19"), set()) is None and len(log["months"]) == 1


def test_a_month_waits_while_a_day_of_the_earnings_calendar_is_missing():
    """Every call is turned down on such a day, so the month would hold nothing the rule sold."""
    turned_down = [call("AAA", why="earnings")]
    log = fresh()
    for unread in ("2027-01-15", "2027-02-03", EXPIRY):
        assert paper.open_month(log, scan(turned_down, failed_days=[unread]), set()) is None, unread
    assert paper.open_month(log, scan([call("AAA")], "2027-01-19", failed_days=["2027-01-18"]), set())["entered"] == "2027-01-19", "a day already past"
    log = fresh()
    assert paper.open_month(log, scan([call("AAA")], failed_days=["2027-02-22"]), set())["entered"] == ENTRY, "a day after the expiry"
    log = fresh()
    assert paper.open_month(log, scan(turned_down, "2027-01-19", failed_days=["2027-02-03"]), set()) is None
    month = paper.open_month(log, scan(turned_down, "2027-01-20", failed_days=["2027-02-03"]), set())
    assert [r["why"] for r in month["rows"]] == ["earnings"], "the last session: the record says the rule sold nothing"


def test_no_raw_quote_is_published():
    log = fresh()
    paper.open_month(log, scan([call("AAA", bid=1.234)]), set())
    row = log["months"][0]["rows"][0]
    assert row["bid_bp"] == 125 and "bid" not in row and "ask" not in json.dumps(log)


def test_results_are_the_bid_less_commission_less_what_the_stock_ran_past_the_strike():
    log = fresh()
    rows = [call("UP", cover=100, value=30), call("FLAT", cover=50, value=20), call("DOWN", why="score"), call("RAN", why="score"),
            call("THIN", why="thin", liquid=False), call("DUE", why="earnings", veto=True), call("MINE", why="score", outside=True)]
    ends = {"UP": 108.0, "FLAT": 100.0, "DOWN": 90.0, "RAN": 115.0, "THIN": 200.0, "DUE": 200.0, "MINE": 104.0}
    assert paper.update(log, scan(rows), {"MINE"}, BEFORE, feed(ends)) == ["opened 2027-02-19 with 7 calls"]
    assert paper.update(log, None, set(), BEFORE, feed(ends)) == [], "nothing settles before the expiry"
    assert paper.update(log, None, set(), AFTER, feed(ends)) == ["settled 2027-02-19"]
    month = log["months"][0]
    got = {r["symbol"]: r for r in month["rows"]}
    assert set(got) == {"UP", "FLAT", "MINE"}, "sold calls and followed names stay; the others live on in the averages"
    assert got["UP"]["result_bp"] == near(-200.65) and got["UP"]["called"]          # 100 bp taken in, $3 a share owed
    assert got["FLAT"]["result_bp"] == near(99.35) and not got["FLAT"]["called"]
    assert "fair" not in got["UP"] and "index" not in got["UP"]
    twenty = month["by_delta"]["0.2"]
    assert twenty["sold"] == {"calls": 2, "mean_bp": near(-50.65), "called_pct": 50}
    assert twenty["turned_down"] == {"calls": 2, "mean_bp": near(-400.65), "called_pct": 50}, "thin quotes, reports due and names outside the index are left out"
    assert month["gap_bp"] == near(350)
    assert month["suggested"]["per_share_covered_bp"] == near(-100.65), "twice as many shares ride on the first call"
    assert log["record"] == {"months": 1, "suggested": {"months": 1, "mean_bp": near(-100.65), "t": None}, "gap": {"months": 1, "mean_bp": near(350), "t": None}}


def test_the_gap_compares_like_with_like_and_the_page_suggests_one_call_a_stock():
    log = fresh()
    rows = [call("AAA", delta=.1, strike=110, bid=.5, value=10, cover=20), call("AAA", delta=.2, value=25, cover=60),
            call("BBB", delta=.1, strike=110, bid=.5, why="score"), call("BBB", delta=.2, why="score")]
    paper.update(log, scan(rows), set(), BEFORE)
    paper.update(log, None, set(), AFTER, feed({"AAA": 100.0, "BBB": 106.0}))
    month = log["months"][0]
    assert month["by_delta"]["0.1"]["sold"]["calls"] == month["by_delta"]["0.2"]["sold"]["calls"] == 1
    assert month["gap_bp"] == near(50), "nothing at 10 delta, 100 bp at 20 delta"
    assert month["suggested"]["calls"] == 1 and month["suggested"]["per_share_covered_bp"] == near(99.35)


def test_a_split_before_the_expiry_is_undone_and_a_stranger_under_the_symbol_is_not_used():
    halved = chart({ENTRY: 50.0, "2027-02-01": 51.0, EXPIRY: 54.0}, [("2027-02-01", 2, 1)])
    assert paper.close_on(halved, ENTRY, EXPIRY, 100.0) == 108.0
    earlier = chart({ENTRY: 100.0, EXPIRY: 108.0}, [(ENTRY, 2, 1)])
    assert paper.close_on(earlier, ENTRY, EXPIRY, 100.0) == 108.0, "a split on the entry day is already in the strike"
    assert paper.close_on(chart({ENTRY: 20.0, EXPIRY: 21.0}), ENTRY, EXPIRY, 100.0) is None
    assert paper.close_on(chart({ENTRY: 100.0}), ENTRY, EXPIRY, 100.0) is None, "stopped trading before the expiry"
    assert paper.close_on(None, ENTRY, EXPIRY, 100.0) is None and paper.close_on({"chart": {"result": None}}, ENTRY, EXPIRY, 100.0) is None


def test_a_dead_price_feed_cannot_settle_a_month(tmp_path):
    log = fresh()
    names = [f"S{i}" for i in range(20)]
    paper.update(log, scan([call(s) for s in names]), set(), BEFORE)
    with pytest.raises(ValueError, match="only 17 of 20 stocks"):
        paper.update(log, None, set(), AFTER, feed({s: 100.0 for s in names[:17]}))
    assert log["months"][0]["status"] == "open" and len(log["months"][0]["rows"]) == 20
    paper.update(log, None, set(), AFTER, feed({s: 100.0 for s in names[:18]}))
    assert log["months"][0]["status"] == "settled" and log["months"][0]["missing"] == ["S18", "S19"]


def test_the_score_counts_months_not_calls():
    settled = [{"status": "settled", "suggested": {"per_share_covered_bp": v}, "gap_bp": g} for v, g in ((10, 5), (20, None), (-6, 7), (16, 9))]
    got = paper.record([*settled, {"status": "open"}])
    assert got["months"] == 4 and got["suggested"] == {"months": 4, "mean_bp": 10.0, "t": 1.7} and got["gap"] == {"months": 3, "mean_bp": 7.0, "t": 6.1}


def test_a_run_with_nothing_due_leaves_the_file_alone(tmp_path, capsys):
    target = tmp_path / "log.json"
    assert paper.main(["--log", str(target), "--reference", str(tmp_path / "missing.json")]) == 0
    before = target.read_bytes()
    assert set(json.loads(before)["next"]) == {"opens", "expiry"}
    assert paper.main(["--log", str(target)]) == 0
    assert target.read_bytes() == before and "nothing due" in capsys.readouterr().out


def test_the_page_is_told_when_the_next_month_opens():
    assert paper.next_month(date(2026, 12, 23), []) == {"opens": "2027-01-15", "expiry": "2027-02-19"}
    assert paper.next_month(date(2027, 1, 18), []) == {"opens": "2027-01-19", "expiry": "2027-02-19"}, "a missed first day, after a holiday"
    assert paper.next_month(date(2027, 1, 15), [{"expiry": "2027-02-19"}]) == {"opens": "2027-02-12", "expiry": "2027-03-19"}


def test_the_published_record_is_readable():
    log = paper.load()
    assert log["schema"] == paper.SCHEMA and isinstance(log["months"], list)
