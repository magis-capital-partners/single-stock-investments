#!/usr/bin/env python3
"""Two small collectors whose history cannot be bought back later: analyst estimates and rates.

Estimates (weekly): this-year and next-year earnings a share, how they moved over 90 days, how many
analysts raised or cut, and expected revenue growth, for the compounder watchlist and every stock
owned. Source: Yahoo Finance, free. Rates (daily): credit spreads, Treasury yields, the Fed funds
rate and the Chicago Fed's conditions index. Source: FRED, which serves only about three years of
the two spread series.

Neither is ours to republish and this repository is public, so output goes to the private working
folder and from there to private storage (``compounder_desk_channel.py``). It is never committed.

A feed that has died can still answer normally, so ``alarms`` judges the values: too few names, an
observation that is too old, or figures that have stopped changing. Estimates are then not saved. A rate
that looks wrong keeps its last good readings, and the others are saved. Either way the run fails.

    python _system/scripts/compounder_market_inputs.py estimates DIR [--every 6]
    python _system/scripts/compounder_market_inputs.py rates DIR

Each saves ``DIR/estimates/YYYY-MM-DD.json`` or ``DIR/rates/YYYY-MM-DD.json`` and compares itself with
the snapshot before it. ``--every`` skips a run when the last snapshot is younger than that many days.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from autonomous_compounders import SYMBOLS  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
ROSTER = ROOT / "dashboard/data/compounders.json"
OWNED = ROOT / "dashboard/data/owned_holdings.json"
MIN_COVERAGE = .80
FROZEN_SHARE = .95        # of names with the same figures as last time
FROZEN_AFTER_DAYS = 6     # two snapshots closer together than this may honestly match
PERIODS = {"this_year": "0y", "next_year": "+1y"}
LOOK_BACK = {"now": "current", "days_7": "7daysAgo", "days_30": "30daysAgo", "days_60": "60daysAgo", "days_90": "90daysAgo"}

# id: (label, longest honest gap in days, how many equal readings in a row mean it is stuck)
RATES = {
    "BAMLH0A0HYM2": ("High-yield bonds over Treasuries", 7, 8),
    "BAMLH0A3HYC": ("CCC-rated bonds over Treasuries", 7, 8),
    "DGS2": ("2-year Treasury", 7, 8),
    "DGS10": ("10-year Treasury", 7, 8),
    "DFII10": ("10-year Treasury after inflation", 7, 8),
    "DFF": ("Fed funds rate", 7, None),       # honestly flat between Fed meetings
    "NFCI": ("Chicago Fed financial conditions", 16, 4),
}


def figure(value, digits=4):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return round(value, digits) if math.isfinite(value) else None


def names():
    """Watchlist plus everything owned, by dashboard ticker, with the symbol Yahoo uses."""
    roster = [c["ticker"] for c in json.loads(ROSTER.read_text(encoding="utf-8"))["companies"]]
    owned = []
    if OWNED.exists():
        held = json.loads(OWNED.read_text(encoding="utf-8"))["by_ticker"]
        owned = [t for t, row in held.items() if row.get("role") == "long"]
    return {t: SYMBOLS.get(t, t) for t in dict.fromkeys(roster + sorted(owned))}


def change_pct(now, before):
    """Percent change, or nothing when the earlier figure was zero or a loss."""
    return round(100 * (now / before - 1), 2) if number(now) and number(before) and before > 0 else None


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def estimate_row(trend):
    """One company from Yahoo's list of forecast periods. Nothing is filled in when it is missing."""
    by_period = {row.get("period"): row for row in trend or [] if isinstance(row, dict)}

    def raw(block, key):
        value = (block or {}).get(key)
        return value.get("raw") if isinstance(value, dict) else value
    out = {}
    for name, period in PERIODS.items():
        row = by_period.get(period)
        if not row:
            continue
        eps = {key: figure(raw(row.get("epsTrend"), field)) for key, field in LOOK_BACK.items()}
        if eps["now"] is None:
            continue
        revisions, earnings, revenue = row.get("epsRevisions"), row.get("earningsEstimate"), row.get("revenueEstimate")
        growth, sales = figure(raw(earnings, "growth"), 6), figure(raw(revenue, "growth"), 6)
        out[name] = {
            "ends": row.get("endDate"), "eps": eps, "change_90d_pct": change_pct(eps["now"], eps["days_90"]),
            "growth_pct": None if growth is None else round(100 * growth, 2),
            "raised_30d": figure(raw(revisions, "upLast30days"), 0), "cut_30d": figure(raw(revisions, "downLast30days"), 0),
            "analysts": figure(raw(earnings, "numberOfAnalysts"), 0),
            "revenue_growth_pct": None if sales is None else round(100 * sales, 2),
        }
    if out:
        currency = next((raw(row.get("earningsEstimate"), "earningsCurrency") for row in by_period.values()
                         if raw(row.get("earningsEstimate"), "earningsCurrency")), None)
        out["currency"] = currency
    return out


def read_yahoo(symbol):
    import yfinance
    ticker = yfinance.Ticker(symbol)
    ticker.eps_trend      # loads the page that holds every forecast period
    return getattr(ticker._analysis, "_earnings_trend", None) or []


def collect_estimates(today, read=read_yahoo, wanted=None, workers=4):
    wanted = wanted or names()
    rows, missing = {}, {}

    def one(item):
        ticker, symbol = item
        for attempt in range(2):
            try:
                return ticker, estimate_row(read(symbol)), None
            except Exception as error:  # one company must not stop the others
                reason = type(error).__name__
        return ticker, {}, reason
    with ThreadPoolExecutor(workers) as pool:
        for ticker, row, reason in pool.map(one, wanted.items()):
            if number((row.get("next_year") or {}).get("eps", {}).get("now")):
                rows[ticker] = {"symbol": wanted[ticker], **row}
            else:
                missing[ticker] = reason or "Yahoo has no next-year estimate"
    return {"schema": "compounder_estimates.v1", "as_of": today, "read_at": stamp(), "source": "Yahoo Finance",
            "wanted": len(wanted), "rows": dict(sorted(rows.items())), "missing": dict(sorted(missing.items()))}


def estimate_alarms(snapshot, previous=None):
    """Reasons not to trust a snapshot. The last good one stays in place while any of these stands."""
    out, rows = [], snapshot["rows"]
    if len(rows) < MIN_COVERAGE * snapshot["wanted"]:
        out.append(f"only {len(rows)} of {snapshot['wanted']} companies have an estimate")
    if previous and days_between(previous["as_of"], snapshot["as_of"]) >= FROZEN_AFTER_DAYS:
        shared = [t for t in rows if t in previous["rows"]]
        same = [t for t in shared if rows[t]["next_year"]["eps"] == previous["rows"][t]["next_year"]["eps"]]
        if shared and len(same) >= FROZEN_SHARE * len(shared):
            out.append(f"{len(same)} of {len(shared)} estimates are the same as on {previous['as_of']}: the feed looks frozen")
    return out


def read_fred(key, timeout=30):
    """FRED's own API when a key is set, otherwise its public file.

    The public site answers Python's default agent and leaves unusual ones hanging, so none is set.
    """
    secret = os.environ.get("FRED_API_KEY", "").strip()
    error = None
    if secret:
        url = "https://api.stlouisfed.org/fred/series/observations?" + urllib.parse.urlencode(
            {"series_id": key, "api_key": secret, "file_type": "json"})
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                found = json.load(response).get("observations") or []
            return [(row["date"], float(row["value"])) for row in found if row.get("value") not in (None, "", ".")], None
        except Exception as problem:            # never print it: the address holds the key
            error = f"API {type(problem).__name__}"
    try:
        with urllib.request.urlopen(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={key}", timeout=timeout) as response:
            text = response.read().decode("utf-8")
    except Exception as problem:
        return [], "; ".join(filter(None, [error, type(problem).__name__]))
    return [(row[0], float(row[1])) for row in list(csv.reader(io.StringIO(text)))[1:] if len(row) > 1 and row[1] not in ("", ".")], None


def collect_rates(today, read=read_fred):
    series = {}
    for key, (label, _, _) in RATES.items():
        rows, error = read(key)
        rows = [[day, value] for day, value in rows if day <= today]
        series[key] = {"label": label, "rows": rows[-800:], "error": None if rows else error or "empty"}
    return {"schema": "compounder_rates.v1", "as_of": today, "read_at": stamp(), "source": "FRED, Federal Reserve Bank of St. Louis",
            "series": series}


def rate_alarms(snapshot, previous=None):
    """Series id -> why it looks wrong. No reading is named: the scheduled run's log is public."""
    out = {}
    for key, (label, gap, stuck) in RATES.items():
        rows = (snapshot["series"].get(key) or {}).get("rows") or []
        before = ((previous or {}).get("series", {}).get(key) or {}).get("rows") or []
        age = days_between(rows[-1][0], snapshot["as_of"]) if rows else None
        if not rows:
            out[key] = f"{label}: no data"
        elif before and rows[-1][0] < before[-1][0]:
            out[key] = f"{label}: history went backwards, from {before[-1][0]} to {rows[-1][0]}"
        elif age > gap:
            out[key] = f"{label}: last reading is {age} days old"
        elif stuck and len(rows) >= stuck and len({value for _, value in rows[-stuck:]}) == 1:
            out[key] = f"{label}: the last {stuck} readings are all the same"
    return out


def with_last_good(snapshot, previous, alarms):
    """The snapshot with each wrong-looking series put back to its last good readings, which carry their own dates."""
    before = (previous or {}).get("series") or {}
    old = {key: {**(before.get(key) or {"label": RATES[key][0], "rows": []}), "error": why} for key, why in alarms.items()}
    return {**snapshot, "series": {**snapshot["series"], **old}}


def backdrop(snapshot):
    """The few figures the risk page shows: the latest reading, and the change over a month and a year."""
    out = []
    for key, (label, _, _) in RATES.items():
        rows = (snapshot["series"].get(key) or {}).get("rows") or []
        if not rows:
            continue
        day, value = rows[-1]

        def back(days):
            older = [v for d, v in rows if days_between(d, day) >= days]
            return round(value - older[-1], 2) if older else None
        year = [v for d, v in rows if days_between(d, day) <= 365]
        out.append({"id": key, "label": label, "as_of": day, "value": round(value, 2), "change_30d": back(30), "change_1y": back(365),
                    "low_1y": round(min(year), 2), "high_1y": round(max(year), 2)})
    return out


def days_between(first, last):
    return (date.fromisoformat(str(last)[:10]) - date.fromisoformat(str(first)[:10])).days


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def inside_git(folder):
    """True when git would pick this folder up. Private pieces must never land there."""
    folder = Path(folder).resolve()
    here = next(p for p in (folder, *folder.parents) if p.exists())
    top = subprocess.run(["git", "-C", str(here), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if top.returncode:
        return False
    return subprocess.run(["git", "-C", top.stdout.strip(), "check-ignore", "-q", str(folder / "policy.json")], capture_output=True).returncode != 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=("estimates", "rates"))
    parser.add_argument("folder", type=Path, help="The private working folder: outside the repository, or one git ignores")
    parser.add_argument("--every", type=int, default=0, metavar="DAYS", help="Do nothing when the last snapshot is younger than this")
    parser.add_argument("--as-of", default=date.today().isoformat())
    args = parser.parse_args(argv)
    if inside_git(args.folder):
        parser.error("That folder is tracked by git. Use a folder outside the repository, or one git ignores.")
    kept = args.folder / args.what
    saved = [p for p in sorted(kept.glob("????-??-??.json")) if p.stem <= args.as_of]
    if saved and days_between(saved[-1].stem, args.as_of) < args.every:
        print(f"nothing to do: the last snapshot is from {saved[-1].stem}")
        return 0
    before = [p for p in saved if p.stem < args.as_of]
    previous = json.loads(before[-1].read_text(encoding="utf-8")) if before else None
    if args.what == "estimates":
        snapshot = collect_estimates(args.as_of)
        alarms = estimate_alarms(snapshot, previous)
        usable = not alarms
        print(f"{len(snapshot['rows'])} of {snapshot['wanted']} companies; missing {', '.join(snapshot['missing']) or 'none'}")
    else:
        snapshot = collect_rates(args.as_of)
        wrong = rate_alarms(snapshot, previous)
        alarms, usable = list(wrong.values()), len(wrong) < len(RATES)
        snapshot = with_last_good(snapshot, previous, wrong)
        for row in backdrop(snapshot):      # dates only: the scheduled run's log is public
            print(f"{row['label']}: read to {row['as_of']}")
    if alarms:
        text = ("ALARM, the rest was saved: " if usable else "ALARM, snapshot not saved: ") + "; ".join(alarms)
        print(f"::error::{text}" if os.environ.get("GITHUB_ACTIONS") else text, file=sys.stderr)
    if usable:
        kept.mkdir(parents=True, exist_ok=True)
        target = kept / f"{args.as_of}.json"
        target.write_text(json.dumps(snapshot, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"saved {target.name}")
        if os.environ.get("GITHUB_OUTPUT"):         # the workflow publishes only when there is something new
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
                out.write("saved=true\n")
    return 1 if alarms else 0


if __name__ == "__main__":
    raise SystemExit(main())
