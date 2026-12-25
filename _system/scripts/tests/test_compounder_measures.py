"""Measures read from filings: what they count, what they refuse to guess, and when they stop."""
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compounder_measures as cm  # noqa: E402

AS_OF = date(2026, 12, 23)
ENDS = ["2022-12-31", "2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31", "2024-03-31", "2024-06-30", "2024-09-30",
        "2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


def quarter_start(end):
    day = date.fromisoformat(end)
    return date(day.year, day.month - 2, 1).isoformat()


def row(start, end, value, filed=None, form="10-Q"):
    filed = filed or (date.fromisoformat(end) + timedelta(days=30)).isoformat()
    return {"start": start, "end": end, "val": value, "filed": filed, "form": form, "accn": "0001-26-000001"}


def quarterly(values, ends=ENDS):
    return [row(quarter_start(e), e, v) for e, v in zip(ends, values)]


def spot(value_of, ends=ENDS):
    return [{"end": e, "val": value_of(i), "filed": (date.fromisoformat(e) + timedelta(days=30)).isoformat(), "form": "10-Q"} for i, e in enumerate(ends)]


def company(**changes):
    n = len(ENDS)
    lines = {
        "Revenues": quarterly([1000 * 1.03 ** i for i in range(n)]), "OperatingIncomeLoss": quarterly([400 * 1.03 ** i for i in range(n)]),
        "NetCashProvidedByUsedInOperatingActivities": quarterly([350 * 1.03 ** i for i in range(n)]),
        "PaymentsToAcquirePropertyPlantAndEquipment": quarterly([40] * n), "ShareBasedCompensation": quarterly([10] * n),
        "NetIncomeLoss": quarterly([300] * n),
        "StockholdersEquity": spot(lambda i: 5000 + 100 * i), "CashAndCashEquivalentsAtCarryingValue": spot(lambda i: 500),
    }
    lines.update(changes)
    facts = {"cik": 1, "facts": {"us-gaap": {tag: {"units": {"USD": rows}} for tag, rows in lines.items() if rows}}}
    facts["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"] = {"units": {"shares": quarterly([100 - i / 2 for i in range(n)])}}
    return facts


def chart(price=lambda i: 200.0, months=140, splits=None, currency="USD"):
    days = []
    year, month = AS_OF.year, AS_OF.month
    for _ in range(months):
        days.append(datetime(year, month, 1, 5, tzinfo=timezone.utc))
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    days.reverse()
    return {"meta": {"currency": currency}, "timestamp": [int(d.timestamp()) for d in days],
            "indicators": {"quote": [{"close": [price(i) for i in range(months)]}]}, "events": {"splits": splits or {}}}


def measured(ticker="MA", facts=None, px=None, provider=None):
    return cm.from_filings(ticker, facts or company(), px or chart(), None, None, None, AS_OF, provider)


def test_cash_is_after_capital_spending_and_stock_pay():
    m = measured()
    expected = sum(350 * 1.03 ** i for i in range(12, 16)) - 4 * 40 - 4 * 10
    assert m["period"] == "2026-09-30" and m["basis"] == "last twelve months"
    assert m["cash"]["after_stock_pay_m"] == pytest.approx(expected / 1e6, abs=.1)
    assert m["cash"]["a_share"] == pytest.approx(expected / 92.5, abs=.001)
    assert m["source"].startswith("https://data.sec.gov/")


def test_software_on_its_own_line_is_capital_spending_too():
    """Mastercard, ICE and MSCI report it apart from property and equipment."""
    m = measured(facts=company(PaymentsToAcquireSoftware=quarterly([25] * 16)))
    assert measured()["cash"]["a_share"] - m["cash"]["a_share"] == pytest.approx(100 / 92.5, abs=.002)


def test_a_line_that_changes_name_mid_year_keeps_its_trailing_total():
    """Cboe moved its capital spending to another tag in the middle of 2026."""
    old = [r for r in quarterly([40] * 16) if r["end"] < "2026-06-30"]
    facts = company(PaymentsToAcquirePropertyPlantAndEquipment=old, PaymentsToAcquireProductiveAssets=[
        row("2026-01-01", "2026-06-30", 90), row("2026-01-01", "2026-09-30", 150)])
    quarters, _ = cm.flow(facts, cm.FLOWS["capex"], "USD", renamed=True)
    assert quarters["2026-06-30"]["value"] == 50 and quarters["2026-09-30"]["value"] == 60
    assert cm.trailing(quarters)["2026-09-30"] == 40 + 40 + 50 + 60


def test_cash_flow_before_and_after_a_spin_off_is_never_subtracted():
    """S&P Global restated its nine months without Mobility. Nine months of one less six of the other is no quarter."""
    total = [r for r in quarterly([350] * 16) if r["end"] < "2026-06-30"] + [row("2026-01-01", "2026-06-30", 700)]
    facts = company(NetCashProvidedByUsedInOperatingActivities=total,
                    NetCashProvidedByUsedInOperatingActivitiesContinuingOperations=[row("2026-01-01", "2026-09-30", 900)])
    assert measured("SPGI", facts)["period"] == "2026-06-30"


def test_a_year_reported_as_a_whole_stands_in_until_its_quarters_add_up_again():
    """S&P left Mobility out of nine months of 2026, but not out of the six before them. Its row stopped at June."""
    rest = "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"
    until_march = [r for r in quarterly([350] * 16) if r["end"] <= "2026-03-31"]
    split = {"NetCashProvidedByUsedInOperatingActivities": until_march, rest: [row("2025-10-01", "2026-06-30", 990)]}
    assert measured(facts=company(**split))["period"] == "2026-03-31"
    split[rest].append(row("2025-10-01", "2026-09-30", 1310, form="10-K"))
    m = measured(facts=company(**split))
    assert m["period"] == "2026-09-30" and m["cash"]["a_share"] == pytest.approx((1310 - 160 - 40) / 92.5, abs=.001)
    # Four quarters that add up are never replaced by a year that ends no later.
    years = {"2025-12-31": {"value": 1.0}, "2026-09-30": {"value": 2.0}, "2026-12-31": {"value": 3.0}}
    assert cm.with_years({"2026-09-30": 5.0}, years) == {"2026-09-30": 5.0, "2026-12-31": 3.0}


def test_spin_offs_do_not_change_the_share_count_and_splits_do():
    stamp = int(datetime(2025, 6, 1, tzinfo=timezone.utc).timestamp())
    odd = chart(splits={"a": {"date": stamp, "numerator": 1057, "denominator": 1000}})
    ten = chart(splits={"a": {"date": stamp, "numerator": 10, "denominator": 1}})
    assert cm.real_splits(odd) == [] and cm.real_splits(ten) == [("2025-06-01", 10.0)]
    shares = cm.share_series(company(), cm.real_splits(ten))
    assert shares["2024-12-31"] == pytest.approx(960) and shares["2026-09-30"] == pytest.approx(92.5)


def test_yahoo_s_share_counts_follow_a_split_or_are_not_used():
    """Visa, Brookfield and 18 others have their shares counted by Yahoo. After a split the old count halved the price to cash."""
    counts = lambda *values: {"points": {"shares": dict(zip(("2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"), values))}}  # noqa: E731
    split = [("2026-05-01", 2.0)]
    new = {"2025-09-30": 200, "2025-12-31": 200, "2026-03-31": 198, "2026-06-30": 196, "2026-09-30": 194}
    assert cm.yahoo_counts(counts(200, 200, 198, 196, 194), split) == (new, None), "restated, as after both splits on file"
    assert cm.yahoo_counts(counts(100, 100, 99, 196, 194), split) == (new, None), "not restated"
    assert cm.yahoo_counts(counts(50, 100, 99, 196, 194), [("2025-11-01", 2.0), *split]) == ({**new, "2025-09-30": 200}, None), "two splits"
    assert cm.yahoo_counts(counts(100, 100, 100, 103, 103), [("2026-05-01", 1.1)])[0]["2026-03-31"] == 100, "a few new shares are no split of 11 for 10"
    assert cm.yahoo_counts(counts(1000, 1000, 1000, 101, 101), [("2026-05-01", .1)])[0]["2025-09-30"] == pytest.approx(100), "a reverse split"
    assert cm.yahoo_counts(counts(100, 100, 99, 98, 97), [("2010-05-01", 2.0)])[0]["2025-09-30"] == 100, "older than every count"
    assert cm.yahoo_counts(None, split) == ({}, None)
    merged = {"2022-12-31": 50, "2023-12-31": 100, "2025-12-31": 100, "2026-03-31": 99, "2026-06-30": 98}
    assert cm.yahoo_counts({"points": {"shares": merged}}, split) == (merged, None), "a merger years before the split is not the split"
    # Brookfield as Yahoo has it. The September quarter ended before its 3-for-2 split of October 10, 2025, and was reported after it.
    brookfield = {"2022-12-31": 1576.1, "2023-12-31": 1523.5, "2024-12-31": 1506.6, "2025-09-30": 2245.4, "2025-12-31": 2244.7}
    whole = {"2022-12-31": 2364.15, "2023-12-31": 2285.25, "2024-12-31": 2259.9, "2025-09-30": 2245.4, "2025-12-31": 2244.7}
    for known in (brookfield, {end: n for end, n in brookfield.items() if end < "2025-12"}):       # now, and in the weeks after the split
        found, why = cm.yahoo_counts({"points": {"shares": known}}, [("2025-10-10", 1.5)])
        assert found == pytest.approx({end: whole[end] for end in known}) and why is None
    found, why = cm.yahoo_counts(counts(100, 100, 99, 98, 97), [("2026-12-22", 2.0)])
    assert found == {} and why == "No per-share figures until its next report: the shares were split on December 22, 2026, and the last count is from before that."


def test_a_split_after_yahoo_s_last_count_hides_the_figures_a_share(monkeypatch):
    stamp = int(datetime(2026, 12, 22, 14, 30, tzinfo=timezone.utc).timestamp())
    price = lambda i: 100.0  # noqa: E731
    before, after = chart(price), chart(price, splits={"a": {"date": stamp, "numerator": 2, "denominator": 1}})
    yahoo = {"currency": "USD", "trailing": {}, "quarterly": {}, "annual": {"ocf": {"2025-09-30": 1200.0, "2026-09-30": 1300.0}, "capex": {"2025-09-30": 100.0, "2026-09-30": 100.0}},
             "points": {"shares": {"2025-09-30": 100.0, "2026-09-30": 98.0}, "equity": {"2026-09-30": 5000.0}, "cash": {"2026-09-30": 500.0}}}
    row = lambda px: cm.from_provider("CSU", yahoo, px, None, AS_OF, "https://finance.yahoo.com/x")  # noqa: E731
    known, unknown = row(before), row(after)
    assert known["cash"]["a_share"] and known["shares"]["count_m"] is not None and known["multiple"]
    assert (unknown["cash"]["a_share"], unknown["shares"]["count_m"], unknown["multiple"], unknown["growth_in_price_pct"]) == (None,) * 4
    assert unknown["cash"]["after_stock_pay_m"] == known["cash"]["after_stock_pay_m"] and "split on December 22, 2026" in unknown["cash"]["note"]
    # Visa files with the SEC, and only its share count comes from Yahoo.
    facts = company()
    del facts["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"]
    yahoo["points"]["shares"] = {e: 100.0 for e in ENDS}
    assert measured("V", facts, before, yahoo)["cash"]["a_share"]
    visa = measured("V", facts, after, yahoo)["cash"]
    assert visa["a_share"] is None and "split on December 22, 2026" in visa["note"]
    # A count from the filings follows the split at once.
    assert measured(px=after)["shares"]["count_m"] == pytest.approx(2 * measured(px=before)["shares"]["count_m"], abs=.02)


def test_a_reply_that_has_lost_a_split_is_not_used(monkeypatch, tmp_path):
    """Yahoo's prices are on today's split basis. Without the split beside them every figure a share would be wrong, and an old model would pass."""
    roster, registry = tmp_path / "roster.json", tmp_path / "registry.json"
    roster.write_text(json.dumps({"companies": [{"ticker": "MA"}]}), encoding="utf-8")
    registry.write_text(json.dumps({"holdings": {"MA": {"download": {"cik": "1"}}}}), encoding="utf-8")
    monkeypatch.setattr(cm, "business_figures", lambda as_of: {})
    monkeypatch.setattr(cm, "ROSTER", roster)
    monkeypatch.setattr(cm, "REGISTRY", registry)
    at = lambda year, month, day: int(datetime(year, month, day, tzinfo=timezone.utc).timestamp())  # noqa: E731
    split = {"date": at(2026, 12, 1), "numerator": 2, "denominator": 1}

    class Prices(Fake):
        def __init__(self, splits):
            super().__init__()
            self.splits = splits

        def chart(self, *_):
            return chart(splits=self.splits)
    first = cm.collect(AS_OF, Prices({"a": split}))
    next_day = AS_OF + timedelta(days=1)
    lost = cm.collect(next_day, Prices({}), previous=first)
    assert lost["events"] == first["events"] and lost["companies"]["MA"] == {**first["companies"]["MA"], "kept_from": "2026-12-23"}
    assert lost["errors"]["MA"] == "ValueError: today's prices leave out a split or spin-off they had before"
    found = lambda splits, before, as_of=AS_OF: cm.lost_its_splits(cm.share_dates(chart(splits=splits)), before, as_of)  # noqa: E731
    was = {"split": {"date": "2019-06-03", "ratio": 2.0}, "spin_off": "2026-07-01"}
    assert found({"a": {**split, "date": at(2019, 6, 3)}}, was), "the spin-off is gone"
    assert not found({"a": split}, was) and not found({}, None) and not found({}, {"split": None, "spin_off": None})
    assert not found({"a": {**split, "date": at(2026, 11, 28)}}, first["events"]["MA"]), "Yahoo corrected the day"
    old = {"split": {"date": "2010-05-03", "ratio": 2.0}, "spin_off": None}
    assert found({}, old, date(2026, 12, 31)) and not found({}, old, date(2028, 1, 3)), "a split older than the prices asked for is not lost"


def test_the_newest_split_and_spin_off_are_published_so_a_model_from_before_them_is_not_used():
    day = lambda year: int(datetime(year, 6, 1, tzinfo=timezone.utc).timestamp())  # noqa: E731
    splits = {"a": {"date": day(2025), "numerator": 3, "denominator": 1}, "b": {"date": day(2019), "numerator": 2, "denominator": 1},
              "spin-off": {"date": day(2026), "numerator": 1057, "denominator": 1000}, "older": {"date": day(2022), "numerator": 1237, "denominator": 1000}}
    assert cm.share_dates(chart(splits=splits)) == {"split": {"date": "2025-06-01", "ratio": 3.0}, "spin_off": "2026-06-01"}
    assert cm.share_dates(chart()) == {"split": None, "spin_off": None}
    assert cm.share_dates(chart(splits={"a": splits["a"]}))["spin_off"] is None


def test_a_company_without_usable_accounts_still_shows_its_splits(monkeypatch, tmp_path):
    """Japan Exchange and Permian Basin have models and no measures. A split there went unseen."""
    roster, registry = tmp_path / "roster.json", tmp_path / "registry.json"
    roster.write_text(json.dumps({"companies": [{"ticker": t} for t in ("8697.T", "MA")]}), encoding="utf-8")
    registry.write_text(json.dumps({"holdings": {"MA": {"download": {"cik": "1"}}}}), encoding="utf-8")
    monkeypatch.setattr(cm, "business_figures", lambda as_of: {})
    monkeypatch.setattr(cm, "ROSTER", roster)
    monkeypatch.setattr(cm, "REGISTRY", registry)
    stamp = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())
    split = {"split": {"date": "2026-12-01", "ratio": 2.0}, "spin_off": None}

    class Splits(Fake):
        def chart(self, name, *_):
            if name in self.broken:
                raise ValueError("no prices")
            return chart(splits={"a": {"date": stamp, "numerator": 2, "denominator": 1}})
    first = cm.collect(AS_OF, Splits())
    assert "8697.T" not in first["companies"] and first["errors"]["8697.T"] == cm.UNREADABLE["8697.T"]
    assert first["events"] == {t: {**split, "read_on": "2026-12-23"} for t in ("8697.T", "MA")}
    # Prices that stop coming leave the last known split standing, and after ten days the check asks for a person.
    late = [cm.collect(AS_OF + timedelta(days=days), Splits(broken={"8697.T"}), previous=first) for days in (10, 11)]
    assert all(doc["events"]["8697.T"] == first["events"]["8697.T"] for doc in late)
    assert [cm.overdue(doc) for doc in late] == [[], ["8697.T splits: not read since 2026-12-23"]]
    never = cm.collect(AS_OF, Splits(broken={"8697.T"}))
    assert "8697.T" not in never["events"] and cm.overdue(never) == ["8697.T splits: not read"]
    assert cm.collect(AS_OF, Splits(), {"MA"}, late[1])["events"]["8697.T"] == first["events"]["8697.T"]


def test_a_cost_gone_for_over_a_year_has_ended():
    rows, cash = {"2025-12-31": 50.0}, {"2025-12-31": 400.0}
    assert cm.dropped(rows, "2026-03-31", cash) and cm.dropped(rows, "2026-12-31", cash), "a year's report without it may be a slip"
    assert not cm.dropped(rows, "2027-03-31", cash)


def test_a_cost_that_stops_being_reported_is_not_taken_as_zero():
    """Stock pay is a tenth of Meta's sales. A renamed line must not add it back to the cash."""
    for line in ("ShareBasedCompensation", "PaymentsToAcquireSoftware"):
        gone = measured(facts=company(**{line: quarterly([100] * 15)}))
        assert gone["period"] == "2026-06-30" and gone["cash"]["stock_pay_reported"] is True
    assert measured(facts=company(ShareBasedCompensation=quarterly([10] * 15)))["period"] == "2026-06-30", "two percent of the cash still counts"
    small = measured(facts=company(ShareBasedCompensation=quarterly([4] * 15)))
    assert small["period"] == "2026-09-30" and small["cash"]["stock_pay_reported"] is False
    never = measured(facts=company(ShareBasedCompensation=None))
    assert never["period"] == "2026-09-30" and never["cash"]["stock_pay_reported"] is False


def test_a_share_count_tagged_in_thousands_is_dropped():
    assert set(cm.plausible({"a": 100e6, "b": 101e6, "c": 99e6, "d": 1e5})) == {"a", "b", "c"}


def test_london_prices_are_read_as_pounds():
    closes = cm.monthly_closes(chart(lambda i: 10965.0, currency="GBp"))
    assert closes["2026-12"] == pytest.approx(109.65)


def test_the_price_range_only_uses_reports_that_were_out():
    cash = {"2024-12-31": 10.0, "2025-12-31": 20.0}
    closes = {"2026-01": 200.0, "2026-02": 200.0, "2026-12": 200.0}
    found = cm.multiple_range(cash, closes, None, AS_OF, annual=True)
    # January and February 2026 still look at 2024's cash; December sees 2025's.
    assert found["now"] == 10.0 and found["months"] == 3 and found["median"] is None


def test_an_old_price_is_not_shown_as_todays():
    cash = {e: 10.0 for e in ENDS}
    assert cm.multiple_range(cash, {"2026-08": 200.0}, None, AS_OF) is None


def test_growth_is_compared_with_a_year_earlier():
    steady = measured()["growth"]
    assert steady["word"] == "steady" and steady["latest_pct"] == pytest.approx(12.6, abs=.1)
    faster = company(Revenues=quarterly([1000 * 1.02 ** i for i in range(14)] + [1000 * 1.02 ** 13 * 1.1, 1000 * 1.02 ** 13 * 1.2]))
    assert measured(facts=faster)["growth"]["word"] == "speeding up"


def test_quarters_restated_after_a_spin_off_are_not_mixed_with_the_ones_before_it():
    """S&P's third quarter of 2026 took Mobility out of 2025's quarters, but 2025 as a year still has it."""
    ends = ENDS[:-1]
    rows = [row(quarter_start(e), e, 1000.0) for e in ends if not e.endswith("12-31")]
    for year in ("2023", "2024", "2025"):
        rows += [row(f"{year}-01-01", f"{year}-09-30", 3000.0), row(f"{year}-01-01", f"{year}-12-31", 4000.0, f"{int(year) + 1}-02-10", "10-K")]
    late = "2026-10-30"
    rows += [row("2026-07-01", "2026-09-30", 954.0, late), row("2025-07-01", "2025-09-30", 900.0, late), row("2025-01-01", "2025-09-30", 2700.0, late)]
    m = measured(facts=company(Revenues=rows, NetCashProvidedByUsedInOperatingActivities=quarterly([350] * 15, ends)))
    assert m["period"] == "2026-06-30" and m["revenue"]["m"] == pytest.approx(4000 / 1e6, abs=.1)
    facts = company(Revenues=rows)
    quarters = cm.flow(facts, cm.FLOWS["revenue"], "USD")[0]
    assert sum(quarters[e]["value"] for e in ENDS[-5:-1]) == 4200, "the year less the restated nine months is not a quarter"
    sums = cm.totals(facts, "USD", quarters)
    assert sums["2026-06-30"] == 4000 and sums["2026-09-30"] == 3954, "each quarter as it was first reported"
    assert m["growth"]["latest_pct"] == pytest.approx(3, abs=.1) and m["growth"]["year_ago_pct"] == 0


def yearly(year, quarter, filed=None):
    """One fiscal year as filings give it: three quarters, nine months and the year."""
    spans = [("01-01", "03-31", 1), ("04-01", "06-30", 1), ("07-01", "09-30", 1), ("01-01", "09-30", 3), ("01-01", "12-31", 4)]
    return [row(f"{year}-{a}", f"{year}-{b}", quarter * n, filed or (f"{year + 1}-02-10" if n == 4 else None)) for a, b, n in spans]


def test_a_restatement_that_reached_every_quarter_is_used():
    """Markel took investment gains out of its sales and out of the year before, so the newest filings agree."""
    rows = yearly(2024, 1000.0) + yearly(2025, 920.0) + yearly(2024, 880.0, "2025-10-29") + yearly(2025, 900.0, "2026-10-28")
    facts = company(Revenues=rows)
    quarters = cm.flow(facts, cm.FLOWS["revenue"], "USD")[0]
    assert cm.totals(facts, "USD", quarters)["2025-03-31"] == 3 * 880 + 900


def test_totals_stay_on_one_line_and_ignore_small_or_mistaken_changes():
    # Berkshire reports sales with and without insurance premiums, and the shorter line can be the newer one.
    ends = ENDS[4:12]
    both = company(Revenues=quarterly([1000.0] * 16), RevenueFromContractWithCustomerExcludingAssessedTax=quarterly([600.0] * 8, ends))
    quarters = cm.flow(both, cm.FLOWS["revenue"], "USD")[0]
    assert set(cm.totals(both, "USD", quarters).values()) == {4000.0}
    # A quarter moved by a rounding error, and one tagged at a tenth of its size and put right a year later.
    for wrong in (1000.5, 100.0):
        rows = [r for r in quarterly([1000.0] * 16) if r["end"] != "2025-09-30"]
        rows += [row("2025-07-01", "2025-09-30", wrong), row("2025-07-01", "2025-09-30", 1000.0, "2026-10-30")]
        facts = company(Revenues=rows)
        assert cm.totals(facts, "USD", cm.flow(facts, cm.FLOWS["revenue"], "USD")[0])["2026-06-30"] == 4000


def test_return_on_new_capital_compares_three_years():
    r = measured()["return_on_new_capital"]
    gain = .75 * 400 * (sum(1.03 ** i for i in range(12, 16)) - sum(1.03 ** i for i in range(4)))
    assert (r["from"], r["to"]) == ("2023-09-30", "2026-09-30")
    assert r["pct"] == pytest.approx(gain / 1200 * 100, abs=.1)


def test_heavy_spenders_are_charged_for_upkeep_only():
    facts = company(PaymentsToAcquirePropertyPlantAndEquipment=quarterly([300] * 16), DepreciationDepletionAndAmortization=quarterly([90] * 16))
    m = measured("GOOGL", facts)
    operating = sum(350 * 1.03 ** i for i in range(12, 16))
    assert m["cash"]["after_stock_pay_m"] == pytest.approx((operating - 360 - 40) / 1e6, abs=.1)
    assert m["cash"]["after_all_spending_m"] == pytest.approx((operating - 1200 - 40) / 1e6, abs=.1)
    # Growth that has to be paid for cannot be read off the price this way.
    assert m["growth_in_price_pct"] is None and "upkeep" in m["cash"]["note"]


def test_lenders_and_holding_companies_get_their_own_measure():
    assert measured("AXP", company(RevenuesNetOfInterestExpense=quarterly([900] * 16)))["cash"]["after_stock_pay_m"] == pytest.approx(1200 / 1e6, abs=.1)
    held = measured("MKL")
    assert held["cash"]["a_share"] is None and held["book"]["a_share"] == pytest.approx(6500 / 92.5, abs=.01)
    assert held["return_on_new_capital"] is None


def test_unclear_share_counts_give_no_per_share_figures():
    m = measured("LB")
    assert m["cash"]["a_share"] is None and m["multiple"] is None and m["shares"]["one_year_pct"] is None
    assert "Class B" in m["cash"]["note"]


MOVES = [
    ("Item 5.02 Ling Hai, age 56, the Company's President, will be appointed to succeed Mr. Mehra as Chief Financial Officer of the Company.", True),
    ("Item 5.02 Mr. Tobin will assume the role of Chief Financial Officer in March 2027.", True),
    ("Item 5.02 In connection with Mr. Hamburg's retirement as Berkshire's Chief Financial Officer, the Board", True),
    ("Item 5.02 Jane Roe notified the Company of her decision to resign from her position as Chief Financial Officer.", True),
    ("Item 5.02 The Board appointed Mr. Wiechmann, the Company's Chief Financial Officer, to serve as principal accounting officer until a successor is designated. "
     "Mr. Wiechmann will continue to serve as the Company's Chief Financial Officer.", False),
    ("Item 5.02 The Board elected Thomas Stoddard as a director. Prior to joining Bank of America, Mr. Stoddard served as Group Chief Financial Officer of Athora.", False),
    ("Item 5.02 Mr. Isaacson, Chief Operating Officer, will retire. SIGNATURES By: Jill Doe, Chief Financial Officer", False),
    ("Item 8.01 The Chief Financial Officer will retire.", False),
]


@pytest.mark.parametrize("text, expected", MOVES)
def test_only_news_about_the_finance_chief_counts(text, expected):
    assert cm.names_finance_chief(text) is expected


def provider_reply(currency="USD", **fields):
    results = []
    for key, rows in fields.items():
        results.append({"meta": {"type": [key]}, key: [{"asOfDate": e, "currencyCode": currency, "reportedValue": {"raw": v}} for e, v in rows.items()]})
    return cm.parse_provider({"timeseries": {"result": results}}, AS_OF)


YEARS = {"2022-12-31": 100., "2023-12-31": 110., "2024-12-31": 121., "2025-12-31": 133.1}


def test_a_company_outside_the_sec_uses_its_newest_twelve_months():
    p = provider_reply("GBP", annualOperatingCashFlow=YEARS, trailingOperatingCashFlow={"2026-06-30": 150.}, annualCapitalExpenditure={e: -10. for e in YEARS},
                       trailingCapitalExpenditure={"2026-06-30": -12.}, annualOperatingRevenue={e: 5 * v for e, v in YEARS.items()},
                       trailingOperatingRevenue={"2026-06-30": 720.}, annualOrdinarySharesNumber={e: 10. for e in YEARS})
    m = cm.from_provider("LSEG", p, chart(currency="GBp"), None, AS_OF, "https://example.test/")
    assert (m["period"], m["basis"], m["currency"]) == ("2026-06-30", "last twelve months", "GBP")
    assert m["cash"]["a_share"] == pytest.approx(13.8) and m["shares"]["basis"] == cm.PERIOD_END


def test_rent_on_long_leases_is_a_cost_under_international_rules_too():
    p = provider_reply("SEK", annualOperatingCashFlow=YEARS, trailingOperatingCashFlow={"2026-09-30": 150.}, annualCapitalExpenditure={e: -10. for e in YEARS},
                       trailingCapitalExpenditure={"2026-09-30": -12.}, annualOrdinarySharesNumber={e: 10. for e in YEARS},
                       annualCurrentCapitalLeaseObligation={e: 20. for e in YEARS}, quarterlyCurrentCapitalLeaseObligation={"2026-09-30": 28.})
    m = cm.from_provider("TEQ.ST", p, chart(currency="SEK"), None, AS_OF, "https://example.test/")
    assert m["cash"]["a_share"] == pytest.approx((150 - 12 - 28) / 10)
    # A filer reports what it paid. Yahoo's newer months carry no such line, so the last full year stands in.
    series = {**{name: {} for name in cm.FLOWS}, "ocf": dict(YEARS), "capex": {e: 10. for e in YEARS}, "rent": {max(YEARS): 7.}}
    cm.newer_year("RACE", series, {name: {} for name in cm.BALANCES}, p)
    assert series["rent"] == {max(YEARS): 7., "2026-09-30": 7.}
    assert cm.owner_cash("RACE", series)["2026-09-30"] == 150 - 12 - 7


def test_a_reply_that_drops_the_rent_does_not_raise_the_cash(monkeypatch, tmp_path):
    roster, registry = tmp_path / "roster.json", tmp_path / "registry.json"
    roster.write_text(json.dumps({"companies": [{"ticker": "TEQ.ST"}]}), encoding="utf-8")
    registry.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cm, "ROSTER", roster)
    monkeypatch.setattr(cm, "REGISTRY", registry)
    row = lambda cash, rent: {"period": "2026-09-30", "source": "https://example.test/", "currency": "SEK", "trail": [], "cash": {"a_share": cash, "rent_m": rent, "after_stock_pay_m": 300.0}}  # noqa: E731
    reply = {"row": row(9.5, 55.7)}
    monkeypatch.setattr(cm, "measure", lambda *args: reply["row"])
    first = cm.collect(AS_OF, Fake())
    reply["row"] = row(12.7, None)
    second = cm.collect(AS_OF + timedelta(days=1), Fake(), previous=first)
    assert second["companies"]["TEQ.ST"]["cash"]["a_share"] == 9.5 and "rent" in second["errors"]["TEQ.ST"]
    later = cm.collect(AS_OF + timedelta(days=101), Fake(), previous=second)
    assert later["companies"]["TEQ.ST"]["cash"]["a_share"] == 12.7 and not later["errors"]
    # PrairieSky's rent is 0.03% of its cash, and Yahoo has shown it as zero.
    reply["row"] = row(1.4, .1)
    slight = cm.collect(AS_OF, Fake())
    reply["row"] = row(1.5, 0.0)
    assert cm.collect(AS_OF + timedelta(days=1), Fake(), previous=slight)["companies"]["TEQ.ST"]["cash"]["a_share"] == 1.5


def test_the_recent_period_ends_are_published_so_a_model_can_be_brought_forward():
    m = measured()
    ends = [p["period"] for p in m["trail"]]
    assert ends == ENDS[-9:], "two years and a quarter, oldest first, so a year before the model's own period is still there"
    assert m["trail"][-1]["cash_a_share"] == pytest.approx(m["cash"]["a_share"], abs=.001)
    sales = sum(1000 * 1.03 ** i for i in range(12, 16))
    assert m["trail"][-1]["sales_a_share"] == pytest.approx(sales / 92.5, abs=1e-4) and m["trail"][-2]["sales_a_share"] == pytest.approx(sales / 1.03 / 93, abs=1e-4)
    split = {"a": {"date": int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()), "numerator": 2, "denominator": 1}}
    for key in ("cash_a_share", "sales_a_share"):
        assert [p[key] for p in measured(px=chart(splits=split))["trail"]] == pytest.approx([p[key] / 2 for p in m["trail"]], abs=1e-4)
    assert measured("BN")["trail"] == [], "no cash a share, so nothing to bring a model forward with"
    assert cm.trail({"2026-03-31": 180.0, "2026-06-30": 190.0, "2026-09-30": 200.0, "2026-12-31": 300.0}, {"2026-06-30": 500.0}, {"2026-06-30": 100.0, "2026-09-30": 100.0, "2026-12-31": 100.0}, "2026-09-30") == [
        {"period": "2026-06-30", "cash_a_share": 1.9, "sales_a_share": 5.0}, {"period": "2026-09-30", "cash_a_share": 2.0, "sales_a_share": None}], "nothing after the newest period"


def test_points_yahoo_no_longer_has_are_kept_until_a_split_or_a_new_currency():
    point = lambda period, cash: {"period": period, "cash_a_share": cash, "sales_a_share": 100.0}  # noqa: E731
    row = {"period": "2026-12-31", "currency": "CAD", "trail": [point("2025-12-31", 8.0), point("2026-12-31", 9.5)]}
    before = {"period": "2026-09-30", "currency": "CAD", "read_on": "2027-02-01",
              "trail": [point("2024-06-30", 6.0), point("2025-12-31", 8.1), point("2026-06-30", 8.8), point("2026-09-30", 9.2), point("2027-03-31", 99.0)]}
    kept = cm.keep_trail(row, before, None)
    assert [(p["period"], p["cash_a_share"]) for p in kept] == [("2025-12-31", 8.0), ("2026-06-30", 8.8), ("2026-09-30", 9.2), ("2026-12-31", 9.5)], \
        "today's reading comes first, and points too old or after the newest results are left out"
    assert cm.keep_trail(row, before, {"date": "2027-01-15", "ratio": 2.0}) == kept, "a split the last reading already knew"
    assert cm.keep_trail(row, before, {"date": "2027-02-02", "ratio": 2.0}) == row["trail"]
    assert cm.keep_trail(row, {**before, "currency": "USD"}, None) == row["trail"] and cm.keep_trail(row, None, None) == row["trail"]
    assert cm.keep_trail(row, {k: v for k, v in before.items() if k != "trail"}, None) == row["trail"], "the file published before this was added"


def test_the_night_s_run_keeps_the_points_and_the_newest_exchange_rate(monkeypatch, tmp_path):
    """Constellation reports in US dollars and trades in Canadian ones. Yahoo has only its last twelve months and its fiscal years."""
    roster, registry = tmp_path / "roster.json", tmp_path / "registry.json"
    roster.write_text(json.dumps({"companies": [{"ticker": "CSU"}]}), encoding="utf-8")
    registry.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cm, "business_figures", lambda as_of: {})
    monkeypatch.setattr(cm, "ROSTER", roster)
    monkeypatch.setattr(cm, "REGISTRY", registry)

    class Yahoo(Fake):
        def __init__(self, end, cash):
            super().__init__()
            self.end, self.cash = end, cash

        def chart(self, *_):
            return chart(currency="CAD")

        def exchange_rate(self, reports, priced, as_of):
            assert (reports, priced) == ("USD", "CAD")
            return {"2026-11": 1.38, "2026-12": 1.4123456, "2026-10": 1.5}

        def provider(self, *_):
            return provider_reply(annualOperatingCashFlow=YEARS, trailingOperatingCashFlow={self.end: self.cash}, annualCapitalExpenditure={e: -10. for e in YEARS},
                                  trailingCapitalExpenditure={self.end: -10.}, annualOperatingRevenue=YEARS, trailingOperatingRevenue={self.end: 5 * self.cash},
                                  annualOrdinarySharesNumber={**{e: 10. for e in YEARS}, self.end: 10.})
    first = cm.collect(AS_OF, Yahoo("2026-06-30", 140.))
    assert first["companies"]["CSU"]["fx"] == {"from": "USD", "to": "CAD", "rate": 1.41235, "month": "2026-12"}, "the newest month"
    second = cm.collect(AS_OF + timedelta(days=1), Yahoo("2026-09-30", 150.), previous=first)
    assert [(p["period"], p["cash_a_share"]) for p in second["companies"]["CSU"]["trail"]] == [("2024-12-31", 11.1), ("2025-12-31", 12.31), ("2026-06-30", 13.0), ("2026-09-30", 14.0)]
    assert measured()["fx"] is None, "accounts and price in one currency"


def test_a_year_end_counts_the_shares_of_its_last_quarter():
    """Filings give the whole year's average there. Beside the next quarter, MSCI's buybacks then looked like 7.9% more sales a share, not 3.4%."""
    facts, plain = company(), measured()["trail"]
    counts = facts["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"]["units"]["shares"]
    in_year = lambda year, rows: [r for r in rows if r["end"].startswith(year)]  # noqa: E731

    def filed_by_year(scale=1.0, drop=(), split_on=None):
        """The last quarter of each year is missing, and the year's average stands in its place."""
        rows = [r for r in counts if not r["end"].endswith("12-31") and r["end"] not in drop]
        rows += [row(f"{y}-01-01", f"{y}-12-31", scale * sum(r["val"] for r in in_year(y, counts)) / 4, form="10-K") for y in ("2023", "2024", "2025")]
        rows = [{**r, "val": r["val"] * (10 if split_on and r["filed"] >= split_on else 1)} for r in rows]
        return {**facts, "facts": {"us-gaap": {**facts["facts"]["us-gaap"], "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": rows}}}}}

    def same(found, wanted, times=1.0):
        return [p["period"] for p in found] == [p["period"] for p in wanted] and all(
            f[key] == pytest.approx(w[key] * times, abs=2e-4) for f, w in zip(found, wanted) for key in ("cash_a_share", "sales_a_share"))
    assert same(measured(facts=filed_by_year())["trail"], plain), "as if every quarter had been filed"
    stamp = int(datetime(2025, 6, 1, tzinfo=timezone.utc).timestamp())
    ten = chart(splits={"a": {"date": stamp, "numerator": 10, "denominator": 1}})
    assert same(measured(facts=filed_by_year(split_on="2025-06-01"), px=ten)["trail"], plain, .1), "with a split between the quarters of one year"
    at = lambda m: next(p for p in m["trail"] if p["period"] == "2025-12-31")["cash_a_share"]  # noqa: E731
    average = sum(r["val"] for r in in_year("2025", counts)) / 4
    cash = next(p for p in plain if p["period"] == "2025-12-31")["cash_a_share"] * next(r["val"] for r in counts if r["end"] == "2025-12-31")
    assert at(measured(facts=filed_by_year(drop=("2025-06-30",)))) == pytest.approx(cash / average, abs=1e-3), "without all three quarters the average has to do"
    assert at(measured(facts=filed_by_year(scale=1.6))) == pytest.approx(cash / average / 1.6, abs=1e-3), "and so it does when the result makes no sense"
    assert measured(facts=filed_by_year())["shares"] == measured()["shares"], "nothing else on the page uses it"


def test_an_exchange_rate_that_leaps_is_a_slip_in_the_feed():
    def rates(last):
        reader = cm.Reader.__new__(cm.Reader)
        reader.chart = lambda *_: chart(lambda i: last if i == 139 else 1.40)
        return reader.exchange_rate("USD", "CAD", AS_OF)
    assert rates(1.44)["2026-12"] == 1.44 and rates(1.25)["2026-12"] == 1.25
    for slip in (14.4, .144, 1.62, 1.2):
        with pytest.raises(ValueError, match="USDCAD rate leaps from 1.4 last month to"):
            rates(slip)
    young = cm.Reader.__new__(cm.Reader)
    young.chart = lambda *_: chart(lambda i: 1.4, months=1)
    assert young.exchange_rate("USD", "CAD", AS_OF) == {"2026-12": 1.4} and young.exchange_rate("USD", "USD", AS_OF) is None


def test_newer_months_are_added_to_an_annual_filer():
    p = provider_reply(annualOperatingCashFlow=YEARS, trailingOperatingCashFlow={"2026-09-30": 200.}, trailingCapitalExpenditure={"2026-09-30": -900.},
                       annualOrdinarySharesNumber={e: 10. for e in YEARS})
    series = {name: {} for name in cm.FLOWS}
    series["ocf"] = dict(YEARS)
    assert cm.newer_year("FNV", series, {name: {} for name in cm.BALANCES}, p) == "2026-09-30"
    # A royalty company's purchases are not upkeep.
    assert series["asset_purchases"] == {"2026-09-30": 900.} and "2026-09-30" not in series["capex"]


def test_a_year_end_yahoo_moves_to_the_end_of_the_month_is_not_a_newer_report():
    """Costco's year ended on Sunday, August 30, and its November quarter is out."""
    ends = ["2022-08-28", "2023-08-27", "2024-08-25", "2025-08-31", "2026-08-30"]
    yearly = lambda value: [row((date.fromisoformat(e) - timedelta(days=363)).isoformat(), e, value, form="10-K") for e in ends]  # noqa: E731
    facts = company(**{tag: yearly(value) for tag, value in {"Revenues": 1000, "OperatingIncomeLoss": 400, "NetCashProvidedByUsedInOperatingActivities": 350,
                                                             "PaymentsToAcquirePropertyPlantAndEquipment": 40, "ShareBasedCompensation": 10, "NetIncomeLoss": 300}.items()})
    facts["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"] = {"units": {"shares": yearly(10)}}
    filed = {"filings": {"recent": {"form": ["10-Q", "10-K"], "reportDate": ["2026-11-22", "2026-08-30"], "filingDate": ["2026-12-16", "2026-10-07"]}}}
    newest = {"period": "2026-11-22", "filed": "2026-12-16", "form": "10-Q"}

    def read(end, **prices):
        p = provider_reply(annualOperatingCashFlow={"2025-08-31": 340., "2026-08-31": 350.}, trailingOperatingCashFlow={end: 360.}, trailingCapitalExpenditure={end: -40.},
                           trailingStockBasedCompensation={end: 10.}, annualOrdinarySharesNumber={"2026-08-31": 10.})
        return cm.from_filings("COST", facts, chart(**prices), None, filed, None, AS_OF, p)
    m = read("2026-08-31")
    assert (m["period"], m["basis"], m["newest_report"]) == ("2026-08-30", "fiscal year", newest)
    m = read("2026-11-30")      # the twelve months to November are newer, and still the same report
    assert (m["period"], m["basis"], m["newest_report"]) == ("2026-11-30", "last twelve months", newest)
    # After a split the counts in its filings are put on the new basis. Yahoo's, which the newer months need, may be on either.
    split = {"a": {"date": int(datetime(2026, 12, 22, 14, 30, tzinfo=timezone.utc).timestamp()), "numerator": 2, "denominator": 1}}
    m = read("2026-08-31", splits=split)
    assert m["cash"]["a_share"] == 15 and m["multiple"] and m["cash"]["note"] is None
    m = read("2026-11-30", splits=split)
    assert m["cash"]["a_share"] is None and m["multiple"] is None and "split on December 22, 2026" in m["cash"]["note"]


class Fake:
    def __init__(self, broken=()):
        self.broken = set(broken)

    def chart(self, *_):
        return chart()

    def exchange_rate(self, *_):
        return None

    def facts(self, ticker, cik):
        if ticker in self.broken:
            raise ValueError("no answer")
        return {**company(), "cik": cik}

    def submissions(self, *_):
        return None

    def filing(self, *_):
        return ""

    def provider(self, *_):
        return None


def test_one_company_that_cannot_be_read_keeps_its_last_row_and_says_so(monkeypatch, tmp_path):
    roster = tmp_path / "roster.json"
    roster.write_text(json.dumps({"companies": [{"ticker": t} for t in ("MA", "V")]}), encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"holdings": {t: {"download": {"cik": "1"}} for t in ("MA", "V")}}), encoding="utf-8")
    monkeypatch.setattr(cm, "ROSTER", roster)
    monkeypatch.setattr(cm, "REGISTRY", registry)
    first = cm.collect(AS_OF - timedelta(days=1), Fake())
    assert set(first["companies"]) == {"MA", "V"} and not first["errors"]
    second = cm.collect(AS_OF, Fake(broken={"V"}), previous=first)
    assert second["companies"]["V"]["kept_from"] == "2026-12-22" and "kept_from" not in second["companies"]["MA"]
    assert any("only 1 of 2" in f for f in cm.faults(second))
    partial = cm.collect(AS_OF, Fake(), {"MA"}, second)
    assert partial["errors"] == {"V": second["errors"]["V"]} and partial["companies"]["V"] == second["companies"]["V"]


def test_a_new_company_is_not_shown_with_the_figures_of_the_ones_before_it(monkeypatch, tmp_path):
    roster = tmp_path / "roster.json"
    roster.write_text(json.dumps({"companies": [{"ticker": "MA", "issuer_effective": "2026-12-01"}, {"ticker": "V", "issuer_effective": "2008-03-19"}]}), encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"holdings": {t: {"download": {"cik": "1"}} for t in ("MA", "V")}}), encoding="utf-8")
    monkeypatch.setattr(cm, "ROSTER", roster)
    monkeypatch.setattr(cm, "REGISTRY", registry)
    before = {"companies": {"MA": {"period": "2026-06-30", "read_on": "2026-12-22"}}, "errors": {}}
    doc = cm.collect(AS_OF, Fake(), previous=before)
    assert set(doc["companies"]) == {"V"} and doc["errors"]["MA"].startswith("This company dates from December 1, 2026.")


def test_a_filer_without_figures_is_read_elsewhere_but_a_failed_request_is_not_mistaken_for_one(monkeypatch):
    class Sec:
        code = 404

        def get_json(self, url):
            raise cm.urllib.error.HTTPError(url, self.code, "no", None, None)
    reader = cm.Reader.__new__(cm.Reader)
    reader.sec, reader.cache, reader.charts = Sec(), None, {}
    reader.chart, reader.provider = lambda *_: chart(), lambda *_: None
    assert reader.facts("FRMO", 1) == {}
    if (cm.STORE / "FRMO.json").is_file():
        assert cm.measure("FRMO", 1, reader, AS_OF) is None
        kept = cm.from_stored_report("FRMO", chart(), AS_OF)
        assert kept["book"]["a_share"] > 0 and kept["source"].startswith("https://")
    Sec.code = 503
    with pytest.raises(cm.urllib.error.HTTPError):
        reader.facts("FRMO", 1)


def test_requests_say_nothing_about_us(monkeypatch):
    sent = []

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, *_):
            return b"{}"
    monkeypatch.setattr(cm.urllib.request, "urlopen", lambda request, timeout: sent.append(request) or Reply())
    assert cm.get_json("https://example.org/chart") == {}
    assert sent[0].headers == {"User-agent": "Mozilla/5.0"}


def test_business_figures_follow_the_watchlist_and_leave_the_accounts_out(monkeypatch, tmp_path):
    watchlist = tmp_path / "watchlist.json"
    watchlist.write_text(json.dumps({"tickers": ["MA", "V"], "issuers": {"MA": {"kpi_ids": ["cross_border_volume_growth_pct", "payments_volume_growth_pct", "capex_m"]},
                                                                          "V": {"kpi_ids": ["payments_volume_growth_pct"]}}}), encoding="utf-8")
    point = {"period": "2026Q3", "value": 7, "unit": "pct", "yoy": -2, "yoy_basis": "percentage_points", "source_url": "https://issuer.test/r"}
    store = {"MA": {"points": [{**point, "kpi": "payments_volume_growth_pct"}, {**point, "kpi": "cross_border_volume_growth_pct", "value": 11},
                               {**point, "kpi": "capex_m", "period": "2025", "source_kind": "primary"}]}}
    monkeypatch.setattr(cm, "WATCHLIST", watchlist)
    monkeypatch.setattr(cm, "load_ticker_store", store.get)
    found = cm.business_figures(AS_OF)
    assert list(found) == ["MA"]
    assert [(row["label"], row["latest"]) for row in found["MA"]] == [("Growth in cross-border volume", "11.0%"), ("Growth in payments volume", "7.0%")]
    assert any("figures of their own" in f for f in cm.faults({"business": found, "as_of": "2026-12-23"}))


def test_business_figures_outlast_an_empty_store_for_three_days_only(monkeypatch):
    rows = lambda end, *ids: [{"id": name, "ends": end} for name in ids or ("volume",)]  # noqa: E731
    store = {"V": rows("2026-09-30")}
    monkeypatch.setattr(cm, "business_figures", lambda as_of: dict(store))
    listed = {"MA": {}, "V": {}}
    before = {"business": {"MA": rows("2026-09-30"), "V": rows("2026-06-30"), "GONE": rows("2026-09-30")}}      # GONE left the list
    first = date(2026, 12, 24)
    found, kept = cm.business_or_last(first, listed, before)
    assert found == {"V": rows("2026-09-30"), "MA": rows("2026-09-30")} and kept == {"MA": "2026-12-24"}
    later = {"business": found, "business_kept": kept}
    assert cm.business_or_last(date(2026, 12, 27), listed, later) == (found, kept)      # the first day is remembered
    assert cm.business_or_last(date(2026, 12, 28), listed, later) == ({"V": rows("2026-09-30")}, {})
    # The night after a merge the store has the company, but only as it was before the new reader. The page must not go back.
    store["MA"] = [*rows("2026-06-30"), *rows("2026-12-31", "goal_for_the_year")]
    page = {"business": {"MA": [*rows("2026-09-30"), *rows("2026-12-31", "goal_for_the_year")]}}
    assert cm.business_or_last(first, listed, page) == ({**store, **page["business"]}, {"MA": "2026-12-24"})
    store["MA"] = rows("2026-09-30", "volume", "price")
    assert cm.business_or_last(date(2026, 12, 25), listed, later) == (store, {}), "as soon as the store has caught up it leads"
    assert cm.business_or_last(first, listed, {}) == (store, {})
    page = {"business": {"MA": rows("2026-09-30", "volume", "taken_off_the_list")}}
    assert cm.business_or_last(first, listed, page) == (store, {}), "a figure taken off the list leaves at once"


def test_a_run_that_lost_its_filings_is_not_published():
    doc = {"schema": cm.SCHEMA, "roster": 2, "as_of": "2026-12-23",
           "companies": {t: {"period": "2026-09-30", "source": "https://finance.yahoo.com/x"} for t in ("A", "B")}}
    assert any("SEC filings" in f for f in cm.faults(doc))


def test_what_a_published_file_can_hide_fails_the_check(monkeypatch, tmp_path, capsys):
    fine = {"period": "2026-09-30", "basis": "last twelve months", "newest_report": {"period": "2026-09-30"}, "source": "https://data.sec.gov/x"}
    new, late = {"ends": "2026-11-30", "late": False}, {"ends": "2026-03-31", "late": True}
    goal = {"ends": "2026-12-31", "late": False, "span": "year"}
    business = {**{str(i): [new] for i in range(30)}, "MIAX": [new, late], "CSU": [late, {**late, "ends": "2025-12-31"}], "MCO": [late], "FNV": [late, goal], "TPL": [goal]}
    doc = {"schema": cm.SCHEMA, "roster": 5, "as_of": "2026-12-23", "errors": {"B": "ValueError: no answer"}, "business": business, "companies": {
        "A": fine, "B": {**fine, "kept_from": "2026-12-12"}, "C": {**fine, "kept_from": "2026-12-14"},
        "D": {**fine, "period": "2026-03-31"}}}
    readers = [{"ticker": "BN", "status": "partial", "note": "a sentence changed", "as_of": "2026-11-12"},
               {"ticker": "CPRT", "status": "partial", "note": "an old release", "as_of": "2026-02-12"},
               {"ticker": "MCO", "status": "layout_error", "note": "no table"}, {"ticker": "MIAX", "status": "blocked", "note": "HTTP 403"}]
    said = cm.overdue(doc, readers)
    assert [text.split(":")[0] for text in said] == ["B accounts", "D accounts", *(f"{t} business figures" for t in ("BN", "MCO", "CSU", "FNV"))], \
        "once each, and not a site that refused us for a night"
    assert said[-2:] == [f"{t} business figures: the newest are for 2026-03-31" for t in ("CSU", "FNV")], "a goal for the year hides no missing quarter"
    monkeypatch.setattr(cm, "MIN_FILERS", 1)
    monkeypatch.setattr(cm, "MIN_COVERAGE", .1)
    monkeypatch.setattr(cm, "OUTPUT", tmp_path / "measures.json")
    monkeypatch.setattr(cm, "READERS", tmp_path / "_status.json")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    cm.OUTPUT.write_text(json.dumps(doc), encoding="utf-8")
    cm.READERS.write_text(json.dumps({"adapters": readers}), encoding="utf-8")
    assert cm.main(["--check"])
    printed = capsys.readouterr().out.splitlines()
    assert "MCO business figures: no table" in printed
    assert [line for line in printed if line.startswith("::error::")] == printed[-1:], "GitHub keeps ten errors a step, so the details are not marked as errors"
    assert printed[-1] == "::error::Not up to date: B accounts, BN business figures, CSU business figures, D accounts, FNV business figures, MCO business figures"
    healthy = {**doc, "companies": {"A": fine}, "errors": {}, "roster": 1, "business": {str(i): [new] for i in range(30)}}
    cm.OUTPUT.write_text(json.dumps(healthy), encoding="utf-8")
    cm.READERS.unlink()
    assert not cm.main(["--check"]) and capsys.readouterr().out == "ok\n"
    # A part of the run that failed turns it red although the file is in order.
    monkeypatch.setenv("STEPS", json.dumps({"measures": {"outcome": "success"}, "read_rates": {"outcome": "failure", "outputs": {}}, "estimates": {"outcome": "skipped"}}))
    assert cm.main(["--check"]) and capsys.readouterr().out == "::error::Failed: read rates\n"


def test_a_company_that_reports_its_cash_once_a_year_is_called_behind_too():
    """Costco's row moves once a year. It could have stayed on 2025's figures for good, and nothing would have said so."""
    row = lambda period, form, filed, basis="fiscal year": cm.overdue({"as_of": "2026-12-23", "companies": {"COST": {  # noqa: E731
        "period": "2025-08-31", "basis": basis, "newest_report": {"period": period, "form": form, "filed": filed}}}})
    assert row("2026-05-10", "10-Q", "2026-06-05") == [], "quarterly reports in between"
    assert row("2026-08-30", "10-K", "2026-12-20") == [], "a new annual report takes a few days to reach the figures"
    assert row("2026-08-30", "10-K", "2026-10-07") == ["COST accounts: shown to 2025-08-31, and the newest report is for 2026-08-30"]
    assert len(row("2026-11-22", "10-Q", "2026-12-16")) == 1, "the next quarterly report does not hide the missing year"
    assert len(row("2026-05-10", "10-Q", "2026-06-05", "last twelve months")) == 1


def test_results_that_were_never_found_are_reported_once_the_accounts_are_out():
    """American Express's figures come from the second exhibit. Under a new file name nothing would be read, and nothing said for half a year."""
    def said(ends, report, as_of="2026-12-23", span="quarter"):
        company = {"period": "2026-09-30", "basis": "last twelve months", "newest_report": report}
        return cm.overdue({"as_of": as_of, "companies": {"AXP": company}, "business": {"AXP": [{"ends": ends, "late": False, "span": span}, {"ends": "2026-12-31", "late": False, "span": "year"}]}})
    filed = {"period": "2026-09-30", "filed": "2026-10-23", "form": "10-Q"}
    assert said("2026-06-30", filed) == ["AXP business figures: the newest are for 2026-06-30, and the newest report is for 2026-09-30"]
    assert said("2026-09-30", filed) == [] and said("2026-11-30", filed, span="month") == [] and said("2026-06-30", {**filed, "filed": "2026-12-15"}) == []
    unfiled = {"period": "2026-09-30", "filed": None, "form": "interim"}       # Yahoo names no filing day
    assert said("2026-06-30", unfiled) == [] and len(said("2026-06-30", unfiled, "2027-01-09")) == 1
    assert said("2026-06-30", None) == []


def test_the_last_line_of_a_failed_run_names_everything_that_went_wrong(monkeypatch, tmp_path, capsys):
    """The health supervisor files a run under the first error GitHub lists, and GitHub lists the newest first.
    Seen in this repository's own runs: a step printed A, B, C and the list came back C, B, A."""
    from supervise_repository_health import extract_error, issue_key, normalize_error
    sp, wcn = "SPGI accounts: shown to 2024-09-30, and the newest report is for 2025-03-31", "WCN accounts: not read since 2026-12-20: HTTPError"

    def filed_under(late, failed=(), why=None):
        last = cm.headline([], late, {name: {"outcome": "failure", "outputs": {"why": why} if why else {}} for name in failed})
        kind, line = extract_error([{"annotation_level": "failure", "message": text} for text in ("Process completed with exit code 1.", last)], None)
        return issue_key(kind, normalize_error(line))
    alone, few = filed_under([sp]), "only 38 of 63 companies were read"
    others = [filed_under([sp, wcn]), filed_under([sp], ["measures"], few), filed_under([sp], ["rates"]), filed_under([sp], ["restore_private_file"]), filed_under([], ["measures"]),
              filed_under([wcn]), filed_under(["SPGI business figures: row not found"]), filed_under([], ["measures"], few), filed_under([], ["measures"], "wrong schema")]
    assert len({alone, *others}) == 10, "a company that stays late hides no other failure"
    assert filed_under([sp.replace("2025-03-31", "2025-06-30")]) == alone, "and keeps one issue while it lasts"
    assert filed_under([], ["measures"], few.replace("38", "41")) == filed_under([], ["measures"], few)
    said = cm.headline(["only 3 of 63 companies were read"], [sp, sp], {"publish_measures": {"outcome": "failure"}, "rates": {"outcome": "success"}})
    assert said == "Failed: publish measures. Not up to date: SPGI accounts. only 3 of 63 companies were read"
    assert cm.headline([], [f"T{i} accounts: late" for i in range(40)], {})[:240].count(",") > 12, "the supervisor reads 240 characters"
    # The step that refuses a file hands its reason to the last one.
    monkeypatch.setattr(cm, "OUTPUT", tmp_path / "measures.json")
    monkeypatch.setattr(cm, "collect", lambda *_: {"errors": {}, "business_kept": {}, "roster": 63, "companies": {}})
    monkeypatch.setattr(cm, "Reader", lambda cache: None)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    assert cm.main(["--collect"]) == 1 and "Not published: " in capsys.readouterr().out and not cm.OUTPUT.exists()
    name, _, why = (tmp_path / "out").read_text(encoding="utf-8").strip().partition("=")
    assert name == "why" and "only 0 of 63 companies were read" in why and len(why) <= 150


def test_the_run_ends_with_the_check_and_gives_it_every_part_s_outcome():
    flow = (cm.ROOT / ".github/workflows/compounder-desk.yml").read_text(encoding="utf-8")
    steps = re.split(r"^      - ", flow, flags=re.M)[1:]
    assert "compounder_measures.py --check" in steps[-1] and "STEPS: ${{ toJSON(steps) }}" in steps[-1] and "continue-on-error" not in steps[-1]
    unnamed = [step.splitlines()[0] for step in steps[:-1] if "continue-on-error: true" in step and "\n        id: " not in step]
    assert unnamed == [], "a step that may fail without stopping the others needs an id, or its failure is seen by no one"


def test_the_published_file_passes_its_own_check():
    if not cm.OUTPUT.is_file():
        pytest.skip("not checked out")
    doc = json.loads(cm.OUTPUT.read_text(encoding="utf-8"))
    assert cm.faults(doc) == []
    text = json.dumps(doc).lower()
    assert "quantity" not in text and "cost_basis" not in text
