#!/usr/bin/env python3
"""A paper record of the covered-call rule: what it sold, what it turned down, and how both ended.

Once a month, 30 to 35 days before the monthly expiry, the scan's 10- and 20-delta call on every
scored stock is written down the way the rule saw it: sold at its bid, or turned down and why. After
the expiry each one is settled at the stock's close. No money is involved and no position is read,
so the file is public.

The rule's own average says little, because every sold call looks good in a month when stocks fall.
What counts is the gap to the calls it turned down in the same month at the same delta, leaving out
thin quotes and calls with a report due. A year of this can show the rule failing. It cannot prove
that the rule works.

    python _system/scripts/covered_call_paper.py --reference FILE    (after a scan; FILE from its --reference)
    python _system/scripts/covered_call_paper.py                     (settle only)
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from market_sessions import NEW_YORK, completed_session, is_session  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
LOG = ROOT / "dashboard/data/covered_call_paper.json"
ROSTER = ROOT / "dashboard/data/compounders.json"
SCHEMA = "covered_call_paper.v1"
ENTRY_DAYS = (30, 35)       # calendar days before the expiry
DELTAS = (0.1, 0.2)
MIN_COVERAGE = .80          # of index stocks scanned, before a month is opened
MIN_SETTLED = .90           # of stocks with a close, before a month is settled
COMMISSION = 0.0065         # dollars a share
KEEP = ("symbol", "delta", "strike", "stock", "bid_bp", "value_bp", "cover_pct", "score", "why")


def monthly_expiry(year, month):
    """The third Friday, or the session before it when the exchange is closed."""
    first = date(year, month, 1)
    day = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
    while not is_session(day):
        day -= timedelta(days=1)
    return day


def expiry_to_open(today):
    """The monthly expiry whose entry window includes today, if there is one."""
    for days in range(ENTRY_DAYS[1], ENTRY_DAYS[0] - 1, -1):
        day = today + timedelta(days=days)
        if monthly_expiry(day.year, day.month) == day:
            return day
    return None


def next_month(today, months):
    """The next entry day and its expiry, so the page can say when to expect a new month."""
    taken = {m["expiry"] for m in months}
    for days in range(400):
        day = today + timedelta(days=days)
        expiry = expiry_to_open(day)
        if expiry and expiry.isoformat() not in taken and is_session(day):
            return {"opens": day.isoformat(), "expiry": expiry.isoformat()}
    return None


def norm(symbol):
    return str(symbol).upper().replace("-", ".")


def last_chance(today, expiry):
    """No later session falls in this expiry's entry window."""
    later = (today + timedelta(days=days) for days in range(1, ENTRY_DAYS[1] - ENTRY_DAYS[0] + 1))
    return not any(is_session(day) and expiry_to_open(day) == expiry for day in later)


def open_month(log, reference, followed):
    """Write down this month's calls from the first good scan in the window. None when there is nothing to open.

    When a day of the earnings calendar before the expiry could not be read, the rule turns down every call. That
    says nothing about the rule, so the month waits for the next session while one is left."""
    today = date.fromisoformat(reference["trading_date"])
    expiry = expiry_to_open(today)
    if not expiry or reference["coverage"] < MIN_COVERAGE or any(m["expiry"] == expiry.isoformat() for m in log["months"]):
        return None
    if any(today.isoformat() <= day <= expiry.isoformat() for day in reference["failed_days"]) and not last_chance(today, expiry):
        return None
    rows = []
    for r in reference["rows"]:
        if r["expiry"] != expiry.isoformat() or r["delta"] not in DELTAS:
            continue
        rows.append({
            "symbol": r["symbol"], "delta": r["delta"], "strike": r["strike"], "stock": round(r["stock"], 2),
            # Rounded like every other option figure on the page: no quote is republished.
            "bid_bp": round(r["bid"] / r["stock"] * 1e4 / 5) * 5, "value_bp": r["value_bp"], "cover_pct": r["cover_pct"],
            "score": r["score"], "why": r["blocked"], "fair": bool(r["liquid"] and not r["earnings_veto"]),
            "followed": norm(r["symbol"]) in followed, "index": not r["outside"]})
    if not rows:
        return None
    month = {"expiry": expiry.isoformat(), "entered": today.isoformat(), "scan": reference["generated_at"], "status": "open", "rows": rows}
    log["months"].append(month)
    log["months"].sort(key=lambda m: m["expiry"])
    return month


def close_on(chart, entered, expiry, stock):
    """The close on the expiry, on the share basis of the entry day. None when it cannot be matched."""
    try:
        result = chart["chart"]["result"][0]
        closes = {datetime.fromtimestamp(t, timezone.utc).astimezone(NEW_YORK).date().isoformat(): c
                  for t, c in zip(result["timestamp"], result["indicators"]["quote"][0]["close"]) if c}
        # Yahoo restates closes for later splits. The strike was set before them.
        basis = 1.0
        for split in ((result.get("events") or {}).get("splits") or {}).values():
            if datetime.fromtimestamp(split["date"], timezone.utc).astimezone(NEW_YORK).date().isoformat() > entered:
                basis *= split["numerator"] / split["denominator"]
        start = next(c for d, c in sorted(closes.items()) if d >= entered) * basis
    except (KeyError, IndexError, TypeError, StopIteration, ZeroDivisionError):
        return None
    if expiry not in closes or abs(start / stock - 1) > .2:     # another company under the same symbol
        return None
    return closes[expiry] * basis


def read_chart(symbol, entered):
    begin = int(datetime.combine(date.fromisoformat(entered), datetime.min.time(), timezone.utc).timestamp())
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol.replace('.', '-'))}"
           f"?period1={begin}&period2={int(time.time())}&interval=1d&events=split")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as response:
                return json.load(response)
        except (OSError, ValueError):
            time.sleep(1.5 ** attempt)
    return None


def summary(rows):
    return {"calls": len(rows), "mean_bp": round(statistics.mean(r["result_bp"] for r in rows), 1),
            "called_pct": round(100 * statistics.mean(r["called"] for r in rows))} if rows else {"calls": 0, "mean_bp": None, "called_pct": None}


def settle(month, closes):
    """Fill in the results. Raises when too many stocks have no close, so a dead feed cannot settle a month."""
    symbols = {r["symbol"] for r in month["rows"]}
    missing = sorted(s for s in symbols if not closes.get(s))
    if len(symbols) - len(missing) < MIN_SETTLED * len(symbols):
        raise ValueError(f"only {len(symbols) - len(missing)} of {len(symbols)} stocks have a close for {month['expiry']}")
    done = []
    for r in month["rows"]:
        close = closes.get(r["symbol"])
        if close:
            owed = max(0.0, close - r["strike"])
            done.append({**r, "close": round(close, 2), "called": owed > 0, "result_bp": round(r["bid_bp"] - (COMMISSION + owed) / r["stock"] * 1e4, 1)})
    by_delta, gaps = {}, []
    for delta in DELTAS:
        index = [r for r in done if r["delta"] == delta and r["index"]]
        sold, down = summary([r for r in index if not r["why"]]), summary([r for r in index if r["why"] and r["fair"]])
        by_delta[str(delta)] = {"sold": sold, "turned_down": down}
        if sold["calls"] and down["calls"]:
            gaps.append(sold["mean_bp"] - down["mean_bp"])
    # What the page suggests: each stock's best call, for the share of the position it supports.
    best = {}
    for r in sorted((r for r in done if not r["why"] and r["index"]), key=lambda r: r["value_bp"]):
        best[r["symbol"]] = r
    covered = sum(r["cover_pct"] for r in best.values())
    month.update(
        status="settled", missing=missing, by_delta=by_delta, gap_bp=round(statistics.mean(gaps), 1) if gaps else None,
        suggested={**summary(list(best.values())), "per_share_covered_bp": round(sum(r["result_bp"] * r["cover_pct"] for r in best.values()) / covered, 1) if covered else None},
        # Only the calls sold and the followed names stay. The rest live on in the averages above.
        rows=[{**{k: r[k] for k in KEEP}, **({"followed": True} if r["followed"] else {}), **{k: r[k] for k in ("close", "called", "result_bp")}}
              for r in done if not r["why"] or r["followed"]])
    return month


def record(months):
    """The running score, one observation a month."""
    done = [m for m in months if m["status"] == "settled"]

    def line(values):
        values = [v for v in values if v is not None]
        spread = statistics.stdev(values) if len(values) > 2 else 0
        return {"months": len(values), "mean_bp": round(statistics.mean(values), 1) if values else None,
                "t": round(statistics.mean(values) / (spread / len(values) ** .5), 1) if spread else None}
    return {"months": len(done), "suggested": line([m["suggested"]["per_share_covered_bp"] for m in done]), "gap": line([m["gap_bp"] for m in done])}


def update(log, reference, followed, now, read=read_chart, workers=6):
    """Settle what has expired, open what is due. Returns what happened, in words."""
    news = []
    session = completed_session(now)
    for month in log["months"]:
        if month["status"] == "open" and month["expiry"] <= session:
            stocks = {r["symbol"]: r["stock"] for r in month["rows"]}
            with ThreadPoolExecutor(workers) as pool:
                charts = dict(zip(stocks, pool.map(lambda s: read(s, month["entered"]), stocks)))
            settle(month, {s: close_on(charts[s], month["entered"], month["expiry"], stock) for s, stock in stocks.items()})
            news.append(f"settled {month['expiry']}")
    if reference:
        opened = open_month(log, reference, followed)
        if opened:
            news.append(f"opened {opened['expiry']} with {len(opened['rows'])} calls")
    log["record"] = record(log["months"])
    log["next"] = next_month(now.astimezone(NEW_YORK).date(), log["months"])
    return news


def load(path=LOG):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"schema": SCHEMA, "updated_at": None, "months": []}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reference", type=Path, help="The scan's full list of calls, from build_darwin_covered_call.py --reference")
    parser.add_argument("--log", type=Path, default=LOG)
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    log = load(args.log)
    before = json.dumps(log)
    reference = json.loads(args.reference.read_text(encoding="utf-8")) if args.reference and args.reference.is_file() else None
    followed = {norm(c["ticker"]) for c in json.loads(ROSTER.read_text(encoding="utf-8"))["companies"]}
    news = update(log, reference, followed | {norm(r["symbol"]) for r in (reference or {}).get("rows", []) if r["outside"]}, now)
    if json.dumps(log) != before:
        log["updated_at"] = now.isoformat(timespec="seconds")
        args.log.write_text(json.dumps(log, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print("; ".join(news) or "nothing due")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
