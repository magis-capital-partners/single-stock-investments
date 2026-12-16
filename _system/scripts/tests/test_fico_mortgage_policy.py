"""A current price matrix is independent of lender comments and SEC filing times."""
from datetime import date
from pathlib import Path
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import build_fico_watch as watch
import fico_mortgage_policy as policy

DAY = date(2026,12,16)


def matrix():
    title = "Fannie Mae supersedes any earlier dated version 12.10.2026 Loan-Level Price Adjustment Matrix"
    header = "LLPA by Credit Score/LTV Ratio Classic FICO® or VantageScore 4.0 LTV Range"
    return [title] + [f"12.10.2026 {label} {header} 780 " + "0.25% "*30 for label in
                      ["Purchase Money Loans","Limited Cash-out Refinances","Cash-out Refinance Loans"]]


def get(url):
    if url==policy.GRID:
        return b"grid"
    return (b"Vantage Score 4.0 and Classic FICO are now both eligible for manually underwritten loans. "
            b"Nov. 4, 2026 Fannie Mae-approved lenders can now deliver manually underwritten loans "
            b"using VantageScore 4.0 or Classic FICO.")


def payload(proof):
    def row(key):
        return {"id": key, "label": key, "display": "prior", "as_of": "2026-09-28", "source": "prior"}

    facts = {
        "policy": [row(key) for key in ("single_llpa_grid", "manual_underwrite", "fha_10t")],
        "lenders": [row("lender")],
        "gates": [{"kpi_id": "mortgage_exclusivity", "label": "Exclusive", "expected": {"op": "eq", "value": 0},
                   "actual_from": "policy.single_llpa_grid", "recheck_with_policy": True}],
    }
    p=watch.build_payload(facts,None,None,today=DAY,policy=proof)
    ledger=watch.ledger_from_payload(p,DAY)
    return next(g for g in ledger["kpis"] if g["kpi_id"]=="mortgage_exclusivity"),p["groups"]


def test_confirmed_shared_grid_fails_without_refreshing_lender_opinions():
    proof=policy.refresh(DAY,fetch=get,pages=lambda _:matrix())
    gate,groups=payload(proof)
    assert gate["actual"]=={"value":1,"as_of":"2026-12-10"} and gate["status"]=="fail"
    assert gate["last_checked"]=="2026-12-16" and gate["source"]==policy.GRID
    assert all(r["status"]=="stale" for r in groups[3]["rows"])
    assert groups[4]["rows"][1]["as_of"]=="2026-11-04"
    assert groups[4]["rows"][2]["status"]=="stale"


@pytest.mark.parametrize("bad",["wrong_member","wrong_table","mismatched_date","future","truncated"])
def test_recheck_preserves_real_publication_and_last_check(bad):
    pages=matrix()
    previous=policy.refresh(date(2026,12,12),fetch=get,pages=lambda _:matrix())
    if bad=="wrong_member":pages[2]=pages[2].replace("or VantageScore","without VantageScore")
    elif bad=="wrong_table":pages[3]=pages[2]
    elif bad=="mismatched_date":pages[2]=pages[2].replace("12.10","10.02")
    elif bad=="future":pages=[x.replace("2026","2027") for x in pages]
    else:pages.pop()
    proof=policy.refresh(DAY,previous,fetch=get,pages=lambda _:pages)
    gate,_=payload(proof)
    assert gate["status"]=="stale" and gate["actual"]["as_of"]=="2026-12-10"
    assert gate["last_checked"]=="2026-12-12"
    assert proof["manual_underwrite"]["verified"]


def test_denial_and_missing_manual_proof():
    def fail(_):raise OSError("unavailable")
    assert policy.refresh(DAY,fetch=fail)=={}
    assert "manual_underwrite" not in policy.refresh(DAY,fetch=lambda _:b"",pages=lambda _:matrix())
