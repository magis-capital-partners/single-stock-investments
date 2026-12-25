"""The owner-model arithmetic, checked against cases that can be worked by hand, and against the page.

The models here are invented. Real ones are private and never belong in this repository.
"""
import copy
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compounder_desk as desk  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
POLICY = {
    "hurdles": {"start_pct": 11, "full_pct": 14},
    "sizes": [{"return_pct": 11, "size_pct": 1}, {"return_pct": 14, "size_pct": 3}],
    "sell_review": {"price_to_value": 2, "value_return_pct": 9},
    "models": {"max_age_days": 200, "max_price_age_days": 7},
}


# Invented: 60% of the gap to a fair return counts, and a first purchase needs 65%, which is a base case of about 11%.
SURE = {**POLICY, "confidence": {"counted": .6, "error_pts": 3.1, "near_sure": 55, "start_sure": 65, "full_sure": 83, "full_size_pct": 6}}


def model(**changes):
    case = {"growth": 0, "payout": 100, "buyback": 0, "exit_multiple": 10, "why": "Steady."}
    out = {
        "status": "draft", "made_on": "2030-01-02", "currency": "USD", "price_currency": "USD", "cash_ps": 1.0, "shares_m": 100, "net_cash_ps": 0, "fx": 1,
        "price_when_made": {"close": 10.0, "as_of": "2030-01-02"},
        "cash_lines": [{"label": "Cash from operations", "m": 120.0}, {"label": "Capital spending", "m": -20.0}],
        "report": {"form": "10-Q", "period": "2029-09-30", "filed": "2029-10-30", "url": "https://www.sec.gov/example"},
        "cases": {"bear": {**case, "exit_multiple": 8}, "base": dict(case), "bull": {**case, "exit_multiple": 12}},
        "exit": {"fair_multiple": 10, "own_median": 12, "reason": None}, "breaks": ["Sales fall for two quarters"],
    }
    base = changes.pop("base", None)
    if base:
        out["cases"]["base"].update(base)
    out.update(changes)
    return out


GROWER = model(
    cash_ps=5.0, shares_m=200, net_cash_ps=3.0, price_currency="CAD", fx=1.4,
    cash_lines=[{"label": "Cash from operations", "m": 1300.0}, {"label": "Stock pay", "m": -300.0}],
    cases={
        "bear": {"growth": [4, 2], "payout": 20, "buyback": 40, "reinvest": 40, "exit_multiple": 14, "why": "Slows."},
        "base": {"growth": [12, 8], "payout": 20, "buyback": [30, 50], "reinvest": 20, "exit_multiple": 22, "why": "Continues."},
        "bull": {"growth": [17, 11], "payout": 20, "buyback": 60, "reinvest": 20, "exit_multiple": 27, "why": "Speeds up."}},
    exit={"fair_multiple": 23.3, "own_median": 30, "reason": None})
SPENDER = model(
    cash_ps=2.0, shares_m=100, net_cash_ps=-4.0,
    cash_lines=[{"label": "Cash from operations", "m": 260.0}, {"label": "Upkeep", "m": -60.0}],
    cases={
        "bear": {"growth": [6, 4], "payout": 0, "buyback": 0, "reinvest": [150, 120, 100, 80, 70, 60, 50, 50, 50, 50], "exit_multiple": 12, "why": "Low returns."},
        "base": {"growth": [20, 11], "payout": 0, "buyback": [0, 0, 0, 5, 20, 30, 40, 45, 50, 50],
                 "reinvest": [160, 130, 110, 90, 75, 60, 55, 50, 50, 50], "exit_multiple": 20, "why": "Fair returns."},
        "bull": {"growth": [27, 14], "payout": 0, "buyback": 10, "reinvest": 60, "exit_multiple": 26, "why": "High returns."}},
    exit={"fair_multiple": 20.5, "own_median": None, "reason": None})


def close(a, b, tolerance=1e-6):
    return a is None and b is None or a is not None and b is not None and math.isclose(a, b, rel_tol=tolerance, abs_tol=tolerance)


def test_a_flat_business_that_pays_everything_out_returns_its_yield():
    assert desk.outcome(model(), "base", 10) == pytest.approx(10)


def test_growth_alone_is_the_return_when_the_multiple_holds():
    flat = model(base={"growth": 10, "payout": 0, "exit_multiple": 20})
    assert desk.outcome(flat, "base", 20) == pytest.approx(10)


def test_buybacks_add_the_cash_yield():
    # All cash buys back shares at a steady 20 times cash, so one share in twenty goes each year.
    m = model(base={"growth": 5, "payout": 0, "buyback": 100, "exit_multiple": 20})
    assert desk.outcome(m, "base", 20) == pytest.approx((1.05 / .95 - 1) * 100)


def test_cash_that_is_neither_paid_nor_spent_waits_at_three_percent():
    m = model(base={"payout": 0, "buyback": 0, "reinvest": 0})
    saved = sum(1.03 ** year for year in range(10))
    assert desk.project(m, "base", 10)["value"] == pytest.approx(10 + saved)


def test_net_debt_comes_off_the_value():
    m = model(net_cash_ps=-2.0)
    assert desk.project(m, "base", 8)["value"] == pytest.approx(10 - 2 * 1.03 ** 10)


@pytest.mark.parametrize("m", [model(), GROWER, SPENDER], ids=["flat", "grower", "spender"])
def test_solved_prices_and_growth_return_what_was_asked(m):
    price = desk.price_for(m, "base", 12)
    assert desk.outcome(m, "base", price) == pytest.approx(12, abs=1e-6)
    growth = desk.growth_needed(m, price, 9)
    steady = copy.deepcopy(m)
    steady["cases"]["base"]["growth"] = growth
    assert desk.outcome(steady, "base", price) == pytest.approx(9, abs=1e-6)
    pieces = desk.parts(m, "base", price)
    assert sum(pieces.values()) == pytest.approx(12, abs=1e-6)


def test_exit_multiple_is_a_growing_perpetuity_when_growth_has_already_faded():
    g = desk.END_GROWTH / 100
    assert desk.fair_multiple(desk.END_GROWTH) == pytest.approx((1 + g) / (.09 - g))
    # Growth that has to be paid for is worth less.
    assert desk.fair_multiple(10, return_on_new_capital=15) < desk.fair_multiple(10)


def test_growth_in_a_multiple_is_the_inverse_of_the_value_of_growth():
    for growth in (0, 6, 14):
        assert desk.growth_in_price(desk.value_from_growth(growth)) == pytest.approx(growth, abs=1e-6)
    assert desk.growth_in_price(None) is None and desk.growth_in_price(-4) is None


def test_low_exit_changes_only_the_sale_price():
    assert desk.low_exit(model(), 10) == pytest.approx(desk.outcome(model(base={"exit_multiple": 8}), "base", 10))


def test_egregious_needs_both_a_hopeless_bull_case_and_a_price_far_above_value():
    m = model()
    rich = desk.summary(m, 40, POLICY)
    assert rich["return_pct"]["bull"] < 5 and 40 > 2 * rich["value"]
    assert desk.egregious(rich, 40, 5, POLICY)
    assert not desk.egregious(rich, 40, None, POLICY), "no Treasury yield, no verdict"
    assert not desk.egregious(rich, 40, -9, POLICY), "the bull case still beats Treasuries"
    dear = desk.summary(m, 19, POLICY)
    assert not desk.egregious(dear, 19, 5, POLICY), "rich, but short of twice its value"


def test_how_sure_we_are_follows_the_part_of_the_gap_that_counts():
    fair, high = desk.confidence(desk.BUYER_RETURN, SURE), desk.confidence(12.1, SURE)
    assert fair["sure"] == 50 and fair["likely"] == 9
    assert high["sure"] == pytest.approx(72.5747, abs=1e-4), "0.6 standard errors above a fair price"
    assert high["likely"] == pytest.approx(9 + .6 * 3.1) and high["high"] - high["low"] == pytest.approx(2 * 1.2816 * 3.1)
    assert desk.confidence(6, SURE)["sure"] == pytest.approx(100 - desk.confidence(12, SURE)["sure"]), "as sure that it is dear"
    assert desk.confidence(12, POLICY) is None and desk.confidence(None, SURE) is None


def test_the_prices_to_buy_at_are_where_we_are_sure_enough():
    start, full = desk.targets(SURE)
    assert desk.confidence(start, SURE)["sure"] == pytest.approx(65) and desk.confidence(full, SURE)["sure"] == pytest.approx(83)
    found = desk.summary(model(), 10, SURE)
    assert desk.outcome(model(), "base", found["buy_price"]) == pytest.approx(start) and found["full_price"] < found["buy_price"]
    assert desk.targets(POLICY) == (11, 14)


@pytest.mark.parametrize("change, said", [
    (dict(cash_ps=2.0), "does not follow from its lines"),
    (dict(report={"period": "2029-09-30"}), "not named"),
    (dict(breaks=[]), "prove it wrong"),
    (dict(exit={"fair_multiple": None}), "not tied to growth"),
    (dict(exit={"fair_multiple": 7, "own_median": 12}), "gives no reason"),
    (dict(shares_m=None), "share count is missing"),
    (dict(shares_m=0), "share count is missing"),
    (dict(made_on="Jan 2, 2030"), "the day it was made is not a date"),
    (dict(made_on="2030-02-30"), "the day it was made is not a date"),
    (dict(report={"period": "2029-9-30", "filed": "2029-10-30", "url": "https://www.sec.gov/example"}), "the end of its report's period is not a date"),
    (dict(report={"period": "2029-09-30", "filed": "2030-10-30", "url": "https://www.sec.gov/example"}), "its dates are out of order"),
    (dict(report={"period": "2030-09-30", "filed": "2029-10-30", "url": "https://www.sec.gov/example"}), "its dates are out of order"),
    (dict(made_on="2028-01-02"), "its dates are out of order"),
    (dict(adjusted_for="2030-01-03"), "adjusted_for"),
    (dict(adjusted_for="2029-13-01"), "adjusted_for"),
    (dict(price_currency=None), "currency of its accounts or its price is missing"),
    (dict(price_currency="CAD", fx=None), "no exchange rate"),
    (dict(fx=1.4), "its price and accounts are in one currency"),
    (dict(net_cash_ps="5"), "net cash a share is not a number"),
    (dict(price_when_made=None), "price on the day it was made is missing"),
    (dict(base={"growth": ["9", "7"]}), "the base case is incomplete"),
    (dict(base={"growth": "10"}), "the base case is incomplete"),
])
def test_an_incomplete_model_is_refused_with_the_reason(change, said):
    assert any(said in text for text in desk.problems(model(**change)))


def test_a_model_may_name_the_last_split_or_spin_off_it_allows_for():
    assert desk.problems(model(adjusted_for="2029-12-01")) == [] == desk.problems(model(adjusted_for=model()["made_on"]))


def test_a_price_in_another_currency_needs_an_exchange_rate():
    assert desk.problems(GROWER) == []
    with pytest.raises(ValueError, match="exchange rate"):
        desk.summary({**GROWER, "fx": None}, 100, POLICY)


def test_a_case_without_a_reason_or_out_of_order_is_refused():
    assert desk.problems(model()) == []
    assert any("gives no reason" in p for p in desk.problems(model(base={"why": " "})))
    assert any("out of order" in p for p in desk.problems(model(base={"growth": 20})))
    assert any("more than it earns" in p for p in desk.problems(model(base={"buyback": 30})))
    two = model()
    del two["cases"]["bull"]
    assert any("bear, a base and a bull" in p for p in desk.problems(two))


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is required to compare with the page")
def test_the_page_and_this_file_agree_on_every_figure():
    jobs = [{"model": m, "price": price} for m, prices in ((model(), (6, 10, 40)), (GROWER, (80, 150, 400)), (SPENDER, (20, 60, 150))) for price in prices]
    script = """
      const vm = require('node:vm'), fs = require('node:fs'), { jobs, policies, file } = JSON.parse(fs.readFileSync(0, 'utf8'));
      const box = { window: {}, Map, Set, Date }; vm.createContext(box); vm.runInContext(fs.readFileSync(file, 'utf8'), box);
      const { engine } = box.window.CompounderDesk;
      console.log(JSON.stringify(policies.flatMap(policy => jobs.map(({ model, price }) => {
        const result = engine.summary(model, price, policy);
        return { ...result, egregious: engine.egregious(result, price, 5, policy), rows: engine.project(model, model.cases.base, price).rows, trust: engine.confidence(result.return_pct.base, policy) };
      }))));
    """
    sent = json.dumps({"jobs": jobs, "policies": [POLICY, SURE], "file": str(ROOT / "dashboard/compounder-desk.js")})
    ran = subprocess.run(["node", "-e", script], input=sent, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert ran.returncode == 0, ran.stderr
    checked = 0

    def compare(a, b, where):
        nonlocal checked
        if isinstance(a, dict):
            assert set(a) == set(b), where
            for key in a:
                compare(a[key], b[key], f"{where}.{key}")
        elif isinstance(a, list):
            assert len(a) == len(b), where
            for i, pair in enumerate(zip(a, b)):
                compare(*pair, f"{where}[{i}]")
        elif isinstance(a, bool):
            assert a is b, where
        else:
            assert close(a, b), f"{where}: {a} here, {b} on the page"
            checked += 1
    pages, every = json.loads(ran.stdout), [(policy, job) for policy in (POLICY, SURE) for job in jobs]
    assert len(pages) == len(every)
    for (policy, job), page in zip(every, pages):
        mine = desk.summary(job["model"], job["price"], policy)
        mine["egregious"] = desk.egregious(mine, job["price"], 5, policy)
        mine["rows"] = desk.project(job["model"], "base", job["price"])["rows"]
        mine["trust"] = desk.confidence(mine["return_pct"]["base"], policy)
        compare(mine, page, f"price {job['price']}")
    assert checked > 800
