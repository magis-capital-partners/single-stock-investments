"""Independent, dated agreement is required before changing membership."""
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify_darwin_universe as sp


def inputs():
    names = [f"A{chr(i//26 + 65)}{chr(i%26 + 65)}" for i in range(503)]
    members = [{"ticker": s, "company": "Company " + s} for s in names]
    sheet = [("Fund Name:", "State Street S&P 500"), ("Ticker Symbol:", "SPY"),
             ("Holdings:", "As of 15-Dec-2026"), (None, None),
             ("Name", "Ticker", "Identifier", "SEDOL", "Weight")]
    sheet.extend((s, s, "id" + s, None, 0.198, "-", 50, "USD") for s in names)
    sheet += [("US DOLLAR", "-", "USD", "-", 0.4, "-", 200, "USD"),
              ("CONTRA CORP", "2000H", "2000H", "-", 0.001, "-", 1, "USD")]
    return members, sheet


@pytest.mark.parametrize("fault", ["future", "stale", "fund", "missing", "excess", "duplicate",
                                   "name", "duplicate_company", "partial", "cash_only", "currency"])
def test_no_change_from_conflicting_or_incomplete_inputs(fault):
    members, sheet = inputs()
    if fault in {"future", "stale"}:
        sheet[2] = ("Holdings:", "As of " + ("16" if fault == "future" else "14") + "-Dec-2026")
    elif fault == "fund":
        sheet[1] = ("Ticker Symbol:", "IVV")
    elif fault == "missing":
        del sheet[19]
    elif fault == "excess":
        sheet.append(("Other", "ZZZ", "123", None, 0.1, "-", 50, "USD"))
    elif fault == "duplicate":
        sheet.append(sheet[18])
    elif fault == "name":
        members[9]["ticker"] = "ZZZ"
    elif fault == "duplicate_company":
        members.append(deepcopy(members[9]))
    elif fault == "partial":
        members.pop()
    elif fault == "currency":
        sheet[11] = (*sheet[11][:-1], "EUR")
    else:
        sheet = sheet[:5] + sheet[-2:]
    with pytest.raises(ValueError):
        sp.corroborate(members, sheet, "2026-12-15")


def test_keep_dated_list_through_short_outages_and_stop_after_bound(tmp_path):
    path = tmp_path / "members.json"
    members, sheet = inputs()
    prior = sp.refresh(path, fetch=lambda: b"bytes", members=lambda: members, parse=lambda _: sheet,
                       expected="2026-12-15")
    assert prior == json.loads(path.read_text()) and len(prior["tickers"]) == 503
    assert sp.age(prior, "2026-12-15") == 0

    def unavailable():
        raise OSError

    assert sp.refresh(path, fetch=unavailable, expected="2026-12-18") == prior
    with pytest.raises(RuntimeError):
        sp.refresh(path, fetch=unavailable, expected="2026-12-21")
    with pytest.raises(ValueError):
        sp.refresh(path, fetch=unavailable, expected="2026-12-14")
    assert json.loads(path.read_text()) == prior
    del prior["verification"]
    path.write_text(json.dumps(prior), encoding="utf-8")
    with pytest.raises(RuntimeError):
        sp.refresh(path, fetch=unavailable, expected="2026-12-16")
