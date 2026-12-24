#!/usr/bin/env python3
"""Darwin Covered Call signal: which calls on S&P 500 stocks are worth selling against a long position.

For a holder, a covered call adds premium received minus whatever it owes at expiry. Over 2016-2026
(698,668 calls on point-in-time S&P 500 members) that was negative on average for monthly calls and
about zero for weeklies; the calls were fairly priced and the loss was upside handed away. Four
stock conditions, each stable across 2016-20 and 2021-26, separated the calls that paid:

  low_beta            252-day beta below the universe median
  rich_call_skew      25-delta call IV minus ATM IV (~30-day expiry) above median
  iv_above_forecast   the call's IV over the technical-fear-v3 21-day vol forecast above median
  near_52w_high       distance below the 52-week high smaller than median

and an earnings report inside the call's window is a veto.

A call is valued at its own price, not at the average price of calls like it. Its (tenor bucket,
delta, score) cell in _system/data/darwin_cc/lookup_v2.json supplies one number, the share of the
midpoint such calls went on to owe at expiry. What is left of the bid after that and the commission
is the value of selling it now. Only calls meeting all four conditions kept an edge after paying the
spread, so nothing less is ever suggested. How much of a position to cover rises with that value.

Quotes that cannot be right are removed first: a call bid above a lower strike's ask, or one priced
at more than four times the stock's volatility forecast.

Inputs
  * chains: dated Nasdaq composite and Yahoo Finance monthly quotes with modeled IV and delta,
    or a separate Polygon snapshot
  * stock state: dashboard/data/technical_signals.json (beta, 52-week drawdown, vol forecast)
  * earnings: Nasdaq calendar or Yahoo Finance dated earnings windows. The latter
    excludes names without a verified event window and marks estimates. Cached
    Nasdaq calendars expire after 24 hours at the original retrieval clock.
  * universe: _system/reference/market-data/index/sp500_constituents.json, plus the followed names
    outside the index in _system/data/darwin_cc/extra_names.json. Medians, coverage and the ranked
    list use index members only, because that is the group the evidence comes from

Output: dashboard/data/darwin_cc.json -- derived values only (scores, flags, strikes, rounded premium
and value as % of price). No raw bid/ask/IV/open-interest tables are written: vendor datasets
may not be copied to public exports (_system/trading/portfolio_hub/MARKET_DATA_SOURCES.md).
"""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
import urllib.parse
import os
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from darwin_nasdaq import fetch_nasdaq, quote_window
from darwin_monthly import SOURCE as MONTHLY, fetch_monthly
from market_sessions import completed_session

ROOT = Path(__file__).resolve().parents[2]
LOOKUP = ROOT / "_system/data/darwin_cc/lookup_v2.json"
EXTRA_NAMES = ROOT / "_system/data/darwin_cc/extra_names.json"
TECHNICALS = ROOT / "dashboard/data/technical_signals.json"
UNIVERSE = ROOT / "_system/reference/market-data/index/sp500_constituents.json"
OUTPUT = ROOT / "dashboard/data/darwin_cc.json"

NASDAQ_URL = "https://api.nasdaq.com/api/calendar/earnings?date={day}"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126 Safari/537.36")
NASDAQ_HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*",
                  "Accept-Language": "en-US,en;q=0.9", "Origin": "https://www.nasdaq.com",
                  "Referer": "https://www.nasdaq.com/"}
EARNINGS_ATTEMPTS = 4          # per calendar day
EARNINGS_BACKOFF_BASE = 2.0    # seconds, doubled per retry plus up to the same again in jitter
EARNINGS_BACKOFF_CAP = 30.0
MIN_EARNINGS_DAYS = 0.80       # refuse to publish if fewer calendar days than this loaded
FALLBACK_MAX_AGE = timedelta(hours=24)

# Research windows from lookup_v2.json. They are contiguous except 25-29 days, the hole
# between the 21-day and 35-day buckets. tenor_for_dte fills that hole; do not widen these
# tuples or the bucket centre used to pick an expiry will move.
TENORS = {"7d": (4, 10), "14d": (11, 17), "21d": (18, 24), "35d": (30, 38), "42d": (39, 46)}
DELTAS = (0.10, 0.20, 0.30, 0.40, 0.50)
DELTA_TOLERANCE = 0.07
MAX_REL_SPREAD = 0.50          # the backtest dropped quotes wider than this
LIQUID_OPEN_INTEREST = 500     # a thinner quote is shown without a value
LIQUID_REL_SPREAD = 0.25
MAX_IV_TO_FORECAST = 4.0       # a quote above this multiple of the volatility forecast is not a market
COMMISSION = 0.0065            # dollars a share, $0.65 a contract
MIN_CELL_MONTHS = 24           # a cell needs this much history before it counts as evidence
MIN_TOP_CELL_T = 2.0           # and its average must have been clearly positive when sold at the bid
MIN_TOP_SCORE = 4              # sold at the bid, three of four conditions lost money (35-day 20-delta: -7 bp)
FULL_COVER_BP = 35.0           # value at the bid per 30 days that supports covering the whole position
MIN_COVERAGE = 0.80            # refuse to publish if fewer names than this scored
CONDITIONS = ("low_beta", "rich_call_skew", "iv_above_forecast", "near_52w_high")
# Why a call is not worth selling, in the order the checks run. A name reports the check that its
# best candidate failed, so "no call" always comes with a reason.
GATES = ("score", "earnings", "evidence", "thin", "value")
OCC = re.compile(r"^(?P<root>.+?)(?P<yy>\d{2})(?P<mm>\d{2})(?P<dd>\d{2})(?P<cp>[CP])(?P<strike>\d{8})$")


# --------------------------------------------------------------------------- #
# fetching
# --------------------------------------------------------------------------- #

def fetch_chains(symbols: list[str], workers: int = 6) -> dict[str, dict]:
    """Keep each chain and its original observation time together."""
    chains = fetch_nasdaq(symbols,workers)
    now = datetime.now(timezone.utc)
    if not quote_window(now):
        return chains
    from market_sessions import NEW_YORK
    today = now.astimezone(NEW_YORK).date()
    first = next(iter(chains.values()),None)
    rate = (date.fromisoformat(first["rate_date"]),first["treasury_1m"]) if first else None

    def candidates(chain):
        if not chain:
            return False
        spot, rows = parse_chain(chain, today)
        return bool(spot and candidate_calls(rows,spot))

    # Replace only unpriceable symbols. Both sources use the same midpoint
    # solver and a common Treasury observation. Never mix legs of a spread.
    missing = [s for s in symbols if not candidates(chains.get(s))]
    supplement = fetch_monthly(missing,rate_point=rate)
    chains.update({s:chain for s,chain in supplement.items() if candidates(chain)})
    return chains


def snapshot_rows(symbol, results, today, now):
    """Translate dated standard contracts. Never estimate quotes or Greeks."""
    from zoneinfo import ZoneInfo
    options = []
    spot = None
    for row in results:
        asset, details = row.get("underlying_asset") or {}, row.get("details") or {}
        quote, greeks = row.get("last_quote") or {}, row.get("greeks") or {}
        if asset.get("ticker") != symbol or details.get("shares_per_contract") != 100:
            continue
        name = str(details.get("ticker") or "").removeprefix("O:")
        match = OCC.fullmatch(name)
        if not match or match["root"] != symbol.replace(".", ""):
            continue
        try:
            ts = quote["last_updated"] / 1e9
            if not math.isfinite(ts) or ts > now + 60 or now - ts > 86400:
                continue
            if datetime.fromtimestamp(ts, ZoneInfo("America/New_York")).date() != today:
                continue
            price, bid, ask = asset["price"], quote["bid"], quote["ask"]
            delta, iv = greeks["delta"], row["implied_volatility"]
            if not all(math.isfinite(x) for x in (price, bid, ask, delta, iv)):
                continue
            if price <= 0 or not 0 < bid <= ask or not -1 <= delta <= 1 or iv <= 0.01:
                continue
            expiry = date.fromisoformat(details["expiration_date"])
            if match["yy"] + match["mm"] + match["dd"] != expiry.strftime("%y%m%d"):
                continue
        except (TypeError, KeyError, ValueError):
            continue
        spot = spot or price
        options.append({"option": name, "bid": bid, "ask": ask, "delta": delta, "iv": iv,
                        "open_interest": row.get("open_interest") or 0})
    return spot, options


def fetch_snapshot_chains(symbols, today, token, *, open_url=urllib.request.urlopen):
    """Use the existing Polygon entitlement only when the primary source is down."""
    host = "https://api.polygon.io"
    query = urllib.parse.urlencode({"expiration_date.gte": (today + timedelta(days=1)).isoformat(),
                                    "expiration_date.lte": (today + timedelta(days=50)).isoformat(),
                                    "limit": 250, "order": "asc", "sort": "ticker"})
    chains = {}
    deadline = time.monotonic() + 17 * 60
    sample = [s for s in ("MSFT", "AAPL", "NVDA") if s in symbols]
    ordered = sample + [s for s in symbols if s not in sample]
    calls = 0
    for index, symbol in enumerate(ordered):
        if index >= 3 and not chains:
            print("::warning::No complete current Polygon chains with quotes, IV, spot and delta")
            break
        path = "/v3/snapshot/options/" + urllib.parse.quote(symbol, safe="")
        url = host + path + "?" + query
        spot, options = None, []
        for _ in range(6):
            if calls >= 1200 or time.monotonic() >= deadline:
                print("::warning::Snapshot request budget reached")
                return chains
            request = urllib.request.Request(url, headers={"Accept": "application/json"})
            request.add_unredirected_header("Authorization", "Bearer " + token)
            try:
                calls += 1
                with open_url(request, timeout=15) as response:
                    doc = json.load(response)
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403, 429):
                    print(f"::warning::Options snapshot unavailable (HTTP {exc.code}). Stopping requests.")
                    return chains
                break
            except (OSError, ValueError):
                break
            price, rows = snapshot_rows(symbol, doc.get("results") or [], today, time.time())
            spot = spot or price
            options.extend(rows)
            if not doc.get("next_url"):
                if spot and options:
                    chains[symbol] = {"current_price": spot, "options": options, "provider": "Polygon"}
                break
            # Keep credentials off URLs. Only reuse the cursor for this exact chain.
            parts = urllib.parse.urlsplit(doc["next_url"])
            cursor = urllib.parse.parse_qs(parts.query).get("cursor")
            if parts.path != path or not cursor or len(cursor) != 1:
                break
            url = host + path + "?" + urllib.parse.urlencode({"cursor": cursor[0]})
    return chains


def _norm(sym: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(sym).upper())


def _calendar_attempt(url: str, timeout: float) -> tuple[dict | None, str, float | None]:
    """One Nasdaq request: (data, outcome, Retry-After seconds). data is set only for a usable day,
    which includes a day with no reports (Nasdaq answers rows: null)."""
    try:
        req = urllib.request.Request(url, headers=NASDAQ_HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        retry_after = None
        try:
            retry_after = float(exc.headers.get("Retry-After") or 0) or None
        except (TypeError, ValueError, AttributeError):
            pass
        return None, f"http_{exc.code}", retry_after
    except TimeoutError:
        return None, "timeout", None
    except urllib.error.URLError as exc:
        return None, "timeout" if isinstance(exc.reason, TimeoutError) else "network", None
    except Exception:  # connection reset mid-body and similar
        return None, "network", None
    if not body or not body.strip():
        return None, "empty_body", None
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "bad_json", None
    data = payload.get("data") if isinstance(payload, dict) else None
    r_code = ((payload.get("status") or {}).get("rCode") if isinstance(payload, dict) else None)
    if not isinstance(data, dict) or (r_code is not None and r_code != 200):
        return None, "no_data", None
    return data, "ok", None


def _backoff(attempt: int, retry_after: float | None = None) -> float:
    delay = min(EARNINGS_BACKOFF_CAP, EARNINGS_BACKOFF_BASE * 2 ** attempt)
    delay += random.uniform(0, delay)
    if retry_after:
        delay = max(delay, retry_after)
    return min(delay, EARNINGS_BACKOFF_CAP)


SYMBOL_CALENDAR = "yahoo_earnings_windows"
DENIED = {"http_401", "http_403", "http_429"}


def earnings_window(row, today, observed):
    """Conservative window start. A prior actual report is not the next event."""
    from market_sessions import NEW_YORK
    if (row.get("quoteType") != "EQUITY" or row.get("exchangeTimezoneName") != "America/New_York"
            or type(row.get("isEarningsDateEstimate")) is not bool):
        return None
    def ts(key):
        value = row.get(key)
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError(key)
        return datetime.fromtimestamp(value, NEW_YORK)
    try:
        checked = ts("regularMarketTime")
        if (checked > observed + timedelta(minutes=1)
                or checked.date().isoformat() not in {str(today), completed_session(observed)}):
            return None
        start, end = ts("earningsTimestampStart").date(), ts("earningsTimestampEnd").date()
        if not today <= start <= end <= today + timedelta(days=150) or (end-start).days > 14:
            return None
        if row.get("earningsTimestamp") is not None:
            event = ts("earningsTimestamp").date()
            if event >= today and not start <= event <= end:
                return None
        return start.isoformat(), row["isEarningsDateEstimate"] or start != end
    except (OSError, ValueError, OverflowError, TypeError):
        return None


def fetch_earnings_windows(symbols, today, *, fetch=None, clock=lambda: datetime.now(timezone.utc), sleep=time.sleep):
    """Batch dated symbol windows separately from the daily Nasdaq calendar."""
    if fetch is None:
        from fetch_float_adv import _get_json
        def fetch(batch):
            url = "https://query1.finance.yahoo.com/v7/finance/quote?" + urllib.parse.urlencode(
                {"symbols": ",".join(batch)})
            return _get_json(url, auth_yahoo=True, timeout=12)
    expected = [s.replace(".", "-") for s in symbols]
    started, deadline = clock(), time.monotonic() + 90
    dates, estimates = {}, []
    for i in range(0, len(expected), 40):
        if time.monotonic() >= deadline:
            break
        batch = expected[i:i+40]
        try:
            data = fetch(batch)
            block = data["quoteResponse"]
            rows = block["result"]
            if block.get("error") or not isinstance(rows, list) or not rows:
                break
            counts = Counter(row.get("symbol") for row in rows)
        except (KeyError, AttributeError, TypeError, ValueError, OSError):
            break
        observed = clock()
        for row in rows:
            sym = row.get("symbol")
            if sym not in batch or counts[sym] != 1:
                continue
            window = earnings_window(row, today, observed)
            if not window:
                continue
            key = _norm(sym)
            dates[key] = window[0]
            if window[1]:
                estimates.append(key)
        sleep(0.80)
    return dates, {"source": SYMBOL_CALENDAR, "universe": len(expected), "symbols": len(dates),
                   "estimated": sorted(estimates), "fetched_at": started.strftime("%Y-%m-%dT%H:%M:%SZ")}


def fetch_calendar_day(url: str, *, attempts: int = EARNINGS_ATTEMPTS, timeout: float = 30.0,
                       sleep=time.sleep, deadline: float | None = None) -> tuple[dict | None, list[str]]:
    """One calendar day with retries (exponential backoff plus jitter). Returns the data block
    and the outcome of every attempt, so a failing run says what Nasdaq actually answered."""
    outcomes: list[str] = []
    for attempt in range(attempts):
        remaining = deadline-time.monotonic() if deadline is not None else timeout
        if remaining <= 0:
            return None, outcomes+["deadline"]
        data, outcome, retry_after = _calendar_attempt(url, min(timeout,remaining))
        outcomes.append(outcome)
        if data is not None:
            return data, outcomes
        if outcome in DENIED or outcome == "http_404" or attempt == attempts - 1:
            break
        wait = _backoff(attempt, retry_after)
        if deadline is not None and time.monotonic()+wait >= deadline:
            return None, outcomes+["deadline"]
        sleep(wait)
    return None, outcomes


def fetch_earnings(start: date, days: int = 50, *, sleep=time.sleep,
                   now: datetime | None = None) -> tuple[dict[str, str], dict]:
    """Next report date per symbol from the Nasdaq calendar (business days only).

    ``failed_days`` in the second value lists the days that did not load. A company may report on one
    of them, so a missing date is not proof of no report (see build_payload)."""
    business_days = [start + timedelta(days=i) for i in range(days) if (start + timedelta(days=i)).weekday() < 5]
    requested = len(business_days)
    # Past this many failed days the publish guard cannot pass, so stop instead of spending the
    # step's time budget on a calendar that is blocked.
    max_failed = requested - math.ceil(MIN_EARNINGS_DAYS * requested)
    found: dict[str, str] = {}
    loaded: set[date] = set()
    failed = 0
    outcomes: Counter = Counter()
    # Preserve the alternative provider's time budget after a slow quote run.
    deadline = time.monotonic()+120
    for day in business_days:
        data, tried = fetch_calendar_day(NASDAQ_URL.format(day=day.isoformat()), sleep=sleep, deadline=deadline)
        outcomes.update(tried)
        if data is None:
            failed += 1
            print(f"  nasdaq earnings {day}: no data after {len(tried)} attempts ({', '.join(tried)})",
                  file=sys.stderr, flush=True)
            if tried[-1] in DENIED or tried[-1] == "deadline":
                print("  Nasdaq calendar access deferred. Stopping daily requests.", file=sys.stderr)
                break
            if failed > max_failed:
                print(f"  nasdaq earnings: {failed} days failed, the calendar cannot pass the publish guard; "
                      "stopping early", file=sys.stderr, flush=True)
                break
        else:
            loaded.add(day)
            for row in data.get("rows") or []:
                key = _norm((row or {}).get("symbol", ""))
                if key and key not in found:
                    found[key] = day.isoformat()
        sleep(min(0.2, max(0, deadline-time.monotonic())))
    fetched_at = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return found, {"source": "nasdaq_earnings_calendar", "days_requested": requested, "days_ok": len(loaded),
                   "failed_days": [d.isoformat() for d in business_days if d not in loaded],
                   "symbols": len(found), "fetched_at": fetched_at, "attempts": dict(sorted(outcomes.items()))}


def calendar_loaded(meta: dict) -> bool:
    """Require broad coverage, measured by requested days or verified symbols."""
    if meta.get("source") == SYMBOL_CALENDAR:
        return 0 < meta.get("universe", 0) and MIN_EARNINGS_DAYS * meta["universe"] <= meta.get("symbols",0) <= meta["universe"]
    return meta.get("days_ok", 0) >= MIN_EARNINGS_DAYS * max(meta.get("days_requested", 1), 1)


def _parse_utc(stamp) -> datetime | None:
    try:
        return datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def previous_calendar(previous: dict | None, universe: list[str],
                      now: datetime) -> tuple[dict[str, str], dict] | None:
    """The calendar inside the last published signal, if it was a full load fetched under 24 hours
    ago and covers every symbol in today's universe.

    Age runs from the original Nasdaq fetch (earnings.fetched_at), which a fallback run carries
    forward unchanged, so falling back twice can never stretch a calendar past 24 hours. A symbol
    the previous signal never listed has no known date, so its veto would be blind: refuse."""
    meta = (previous or {}).get("earnings") or {}
    fetched = _parse_utc(meta.get("fetched_at"))
    if fetched is None or meta.get("source") == SYMBOL_CALENDAR or not calendar_loaded(meta):
        return None
    age = now - fetched
    if age < timedelta(0) or age >= FALLBACK_MAX_AGE:
        return None
    if meta.get("days_ok") != meta.get("days_requested") and "failed_days" not in meta:
        return None  # days are missing and nothing says which
    names = [n for n in previous.get("names") or [] if n.get("symbol")]
    if {_norm(s) for s in universe} - {_norm(n["symbol"]) for n in names}:
        return None
    dates = {_norm(n["symbol"]): n["next_earnings"] for n in names if n.get("next_earnings")}
    fallback_meta = {k: meta[k] for k in ("days_requested", "days_ok", "failed_days", "symbols", "fetched_at") if k in meta}
    fallback_meta.update(source=meta.get("source", "nasdaq_earnings_calendar"),
                         fallback="previous_publish", age_hours=round(age.total_seconds() / 3600, 1))
    return dates, fallback_meta


def choose_earnings(live: dict[str, str], live_meta: dict, previous: dict | None, universe: list[str],
                    now: datetime) -> tuple[dict[str, str], dict] | None:
    """Live calendar if it loaded, else a fresh previous one, else None (refuse to publish)."""
    if calendar_loaded(live_meta):
        return live, live_meta
    cached = previous_calendar(previous, universe, now)
    if cached is None:
        return None
    dates, meta = cached
    meta["live_attempt"] = {k: live_meta.get(k) for k in ("days_requested", "days_ok", "attempts")}
    return dates, meta


# --------------------------------------------------------------------------- #
# pure computation (tested without the network)
# --------------------------------------------------------------------------- #

def parse_chain(chain: dict, today: date) -> tuple[float | None, list[dict]]:
    """Spot and the usable options (dte 1..50, positive IV and bid, sane spread)."""
    spot = chain.get("current_price") or chain.get("close")
    rows = []
    for o in chain.get("options") or []:
        m = OCC.match(str(o.get("option", "")))
        if not m:
            continue
        exp = date(2000 + int(m["yy"]), int(m["mm"]), int(m["dd"]))
        dte = (exp - today).days
        bid, ask, iv, delta = o.get("bid"), o.get("ask"), o.get("iv"), o.get("delta")
        if dte < 1 or dte > 50 or not bid or not ask or bid <= 0 or ask < bid or not iv or iv <= 0.01 or delta is None:
            continue
        mid = (bid + ask) / 2
        rows.append({"expiry": exp, "dte": dte, "right": m["cp"], "strike": int(m["strike"]) / 1000.0,
                     "bid": float(bid), "ask": float(ask), "mid": mid, "rel_spread": (ask - bid) / mid,
                     "iv": float(iv), "delta": float(delta), "oi": float(o.get("open_interest") or 0)})
    return (float(spot) if spot else None), (drop_impossible(rows, float(spot)) if spot else rows)


def drop_impossible(rows: list[dict], spot: float) -> list[dict]:
    """Remove quotes that contradict another strike in the same expiry.

    A call can never be worth more than the same call at a lower strike (for puts, at a higher one).
    A bid above that strike's ask is therefore stale or belongs to an adjusted contract. On
    2026-12-23 CoStar traded at $31 with a $115 call quoted at 9.65% of the price beside a $33 call
    at 2.35%, and the $115 call was published as its best one. The quote contradicting the most
    others goes first; on a tie, the strike farthest from the price.
    """
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for row in rows:
        groups[(row["expiry"], row["right"])].append(row)
    kept = []
    for (_, right), group in groups.items():
        group.sort(key=lambda r: r["strike"], reverse=right == "P")  # dearest option first
        while True:
            clashes = [0] * len(group)
            cheapest_ask = math.inf
            for j, row in enumerate(group):
                if row["bid"] > cheapest_ask:
                    for i in range(j):
                        if row["bid"] > group[i]["ask"]:
                            clashes[i] += 1
                            clashes[j] += 1
                cheapest_ask = min(cheapest_ask, row["ask"])
            if not any(clashes):
                break
            group.pop(max(range(len(group)), key=lambda i: (clashes[i], abs(group[i]["strike"] - spot))))
        kept.extend(group)
    return kept


def name_skew(rows: list[dict], spot: float) -> tuple[float | None, float | None]:
    """ATM IV and 25-delta call skew on the expiry nearest 30 days (the backtest's definition)."""
    exps = sorted({r["dte"] for r in rows})
    if not exps or not spot:
        return None, None
    m1 = min(exps, key=lambda d: abs(d - 30))
    q = [r for r in rows if r["dte"] == m1]
    strikes = sorted({r["strike"] for r in q}, key=lambda k: abs(k - spot))
    if not strikes:
        return None, None
    atm = [r["iv"] for r in q if r["strike"] == strikes[0]]
    atm_iv = sum(atm) / len(atm)
    calls = [r for r in q if r["right"] == "C"]
    if not calls:
        return atm_iv, None
    c25 = min(calls, key=lambda r: abs(r["delta"] - 0.25))
    skew = c25["iv"] - atm_iv if abs(c25["delta"] - 0.25) < 0.08 else None
    return atm_iv, skew


def tenor_for_dte(dte: int) -> str | None:
    """Tenor bucket for this many days to expiry.

    Days inside a research window stay on that window. The windows are contiguous except
    for 25 through 29 days, between the 21-day bucket (through 24) and the 35-day bucket
    (from 30). A standard monthly expiry, the third Friday, spends several sessions in
    that hole. Names that list only the monthly then matched no bucket, candidate
    selection returned nothing, and the name was dropped as ``no_liquid_calls`` even
    though the chain, the quotes, and the deltas were usable. That hole is why coverage
    fell from a normal print to about half the S&P 500 on 22 Oct 2026, the first session
    November's monthly (the 20th) was 29 days out, and it is still open while that
    expiry stays inside 25-29 days.

    A day in the hole takes the nearer window centre (the same centres candidate
    selection uses). 25-27 are closer to the 21-day centre, 28-29 to the 35-day centre.
    Every hole day is farther from that centre than every day already inside the window,
    so filling the hole cannot displace an expiry the research window would have chosen.
    Days outside the outer windows (under 4, over 46) stay excluded.
    """
    for tenor, (lo, hi) in TENORS.items():
        if lo <= dte <= hi:
            return tenor
    spans = sorted(TENORS.items(), key=lambda item: item[1][0])
    for (t1, (lo1, hi1)), (t2, (lo2, hi2)) in zip(spans, spans[1:]):
        if hi1 < dte < lo2:
            c1 = (lo1 + hi1) / 2
            c2 = (lo2 + hi2) / 2
            return t1 if abs(dte - c1) <= abs(dte - c2) else t2
    return None


def candidate_calls(rows: list[dict], spot: float) -> list[dict]:
    """One expiry per tenor bucket (nearest the bucket's centre), one call per delta target.

    When strikes are far apart, one contract can be the nearest to two targets. It keeps the closer
    one (the lower delta on a tie), so a contract is never shown with two different values.
    """
    calls = [r for r in rows if r["right"] == "C" and r["rel_spread"] <= MAX_REL_SPREAD]
    grouped: dict[str, list[dict]] = {tenor: [] for tenor in TENORS}
    for row in calls:
        tenor = tenor_for_dte(row["dte"])
        if tenor:
            grouped[tenor].append(row)
    out = []
    for tenor, (lo, hi) in TENORS.items():
        group = grouped[tenor]
        if not group:
            continue
        centre = (lo + hi) / 2
        # On a distance tie, keep the shorter expiry. That matches min() over a sorted
        # list of days, which is what the in-window picker did before the hole was filled.
        dte = min({r["dte"] for r in group}, key=lambda d: (abs(d - centre), d))
        q = [r for r in group if r["dte"] == dte]
        chosen: dict[float, tuple[float, float, dict]] = {}
        for target in DELTAS:
            r = min(q, key=lambda x: abs(x["delta"] - target))
            gap = abs(r["delta"] - target)
            if gap > DELTA_TOLERANCE:
                continue
            if r["strike"] not in chosen or gap < chosen[r["strike"]][0] - 1e-9:
                chosen[r["strike"]] = (gap, target, r)
        for _, target, r in sorted(chosen.values(), key=lambda item: item[1]):
            premium = r["mid"] - 0.25 * (r["ask"] - r["bid"])
            out.append({"tenor": tenor, "delta_target": target, "expiry": r["expiry"].isoformat(), "dte": r["dte"],
                        "strike": r["strike"], "otm_pct": (r["strike"] / spot - 1) * 100,
                        "premium_pct": premium / spot * 100, "iv": r["iv"], "bid": r["bid"], "mid": r["mid"],
                        "liquid": r["oi"] >= LIQUID_OPEN_INTEREST and r["rel_spread"] <= LIQUID_REL_SPREAD})
    return out


def own_value(call: dict, cell: dict, spot: float) -> tuple[float, float, float]:
    """What selling this call is worth: (at its bid, at its midpoint) in basis points of the stock
    price, and the lowest price a share worth accepting.

    The cell says what share of the midpoint such calls went on to owe. A call's own price carries
    information the cell average misses: walk-forward 2019-2026, calls in the top third by this
    value beat the bottom third by 9, 15 and 32 bp at 7, 14 and 21 days.
    """
    owed = cell["owed_share"] * call["mid"] + COMMISSION
    return (call["bid"] - owed) / spot * 1e4, (call["mid"] - owed) / spot * 1e4, owed


def cover_pct(value_bp: float, dte: int) -> int:
    """How much of a position to cover, 0 to 100 in tens, rising with value at the bid per 30 days."""
    share = value_bp * 30 / dte / FULL_COVER_BP
    return int(min(max(share, 0.0), 1.0) * 10 + 0.5) * 10


def _round_to(x: float, step: float) -> float:
    return round(round(x / step) * step, 4)


def build_payload(universe: list[str], technicals: dict, chains: dict[str, dict], earnings: dict[str, str],
                  lookup: dict, *, today: date, now: datetime, earnings_meta: dict | None = None,
                  extra: list[str] | tuple = (), reference: list | None = None) -> dict:
    """Score index members and, against the same medians, the followed names outside the index.

    ``reference`` collects every 35-day call as the rule judged it, for the paper record
    (covered_call_paper.py). It holds raw bids, so it is never written into the repository.
    """
    cells = {(c["tenor"], round(c["delta"], 2), c["score"]): c for c in lookup["cells"]}
    # A name with no date may report on a day the calendar could not load, so its calls must end before the first such day.
    unread = min((d for d in (earnings_meta or {}).get("failed_days") or [] if d >= today.isoformat()), default=None)
    names = []
    outside = [s for s in extra if s not in set(universe)]
    for sym in [*universe, *outside]:
        tech = technicals.get(sym) or technicals.get(sym.replace(".", "-")) or {}
        chain = chains.get(sym)
        rec = {"symbol": sym, "status": "ok", "_outside": sym in outside}
        beta = ((tech.get("context") or {}).get("beta_252d"))
        dd = ((tech.get("measures") or {}).get("drawdown_1y_pct"))
        vol = (((tech.get("outlook") or {}).get("risk") or {}).get("expected_vol_21d_pct"))
        if chain is None:
            rec["status"] = "no_chain"
        elif beta is None or dd is None or not vol:
            rec["status"] = "no_technicals"
        spot, rows = parse_chain(chain, today) if chain else (None, [])
        if rec["status"] == "ok" and (not spot or not rows):
            rec["status"] = "no_chain"
        rec["_beta"], rec["_dd"] = beta, (dd / 100 if dd is not None else None)
        rec["_vol"] = vol / 100 if vol else None
        rec["next_earnings"] = earnings.get(_norm(sym))
        if (earnings_meta or {}).get("source") == SYMBOL_CALENDAR:
            if rec["status"] == "ok" and (not rec["next_earnings"] or rec["next_earnings"] < today.isoformat()):
                rec["status"] = "no_earnings_window"
            rec["earnings_estimate"] = _norm(sym) in earnings_meta["estimated"]
        if rec["status"] == "ok":
            listed = len(rows)
            # Before the skew is read: a bad strike can also fake a rich call skew.
            rows = [r for r in rows if r["iv"] <= MAX_IV_TO_FORECAST * rec["_vol"]]
            rec["_spot"], rec["_rejected"] = spot, listed - len(rows)
            rec["_atm_iv"], rec["_skew"] = name_skew(rows, spot)
            rec["_calls"] = candidate_calls(rows, spot)
            for c in rec["_calls"]:
                c["iv_fc"] = c["iv"] / rec["_vol"]
            if not rec["_calls"]:
                rec["status"] = "no_liquid_calls"
        names.append(rec)

    live = [n for n in names if n["status"] == "ok"]
    members = [n for n in live if not n["_outside"]]
    contracts = [c for n in members for c in n["_calls"]]
    if not contracts:
        live = []  # no index medians to compare anything with

    def median(values):
        values = [v for v in values if v is not None]
        return statistics.median(values) if values else None
    # Medians over every candidate contract, as in the backtest (a name counts once per contract).
    med = {"beta": median(n["_beta"] for n in members for _ in n["_calls"]),
           "skew": median(n["_skew"] for n in members for _ in n["_calls"]),
           "iv_fc": median(c["iv_fc"] for c in contracts),
           "dd": median(n["_dd"] for n in members for _ in n["_calls"])}

    top = []
    for n in live:
        flags = {"low_beta": n["_beta"] < med["beta"],
                 "rich_call_skew": n["_skew"] is not None and med["skew"] is not None and n["_skew"] > med["skew"],
                 "near_52w_high": n["_dd"] > med["dd"]}
        best = []
        for c in n["_calls"]:
            c_flags = dict(flags, iv_above_forecast=c["iv_fc"] > med["iv_fc"])
            score = sum(bool(c_flags[k]) for k in CONDITIONS)
            # Today counts: a call written before tonight's after-close report carries it.
            veto = (today.isoformat() <= n["next_earnings"] <= c["expiry"] if n["next_earnings"]
                    else unread is not None and unread <= c["expiry"])
            cell = cells.get((c["tenor"], round(c["delta_target"], 2), score))
            at_bid, at_mid, floor = own_value(c, cell, n["_spot"]) if cell else (None, None, None)
            priced = cell is not None and c["liquid"]  # a thin quote has no price to value
            shown = _round_to(at_bid, 5) if priced else None
            cover = cover_pct(at_bid, c["dte"]) if priced and shown > 0 else 0
            proven = bool(cell and cell["months"] >= MIN_CELL_MONTHS and cell["bid_t"] >= MIN_TOP_CELL_T)
            passed = {"score": score >= MIN_TOP_SCORE, "earnings": not veto, "evidence": proven,
                      "thin": c["liquid"], "value": cover > 0}
            blocked = next((gate for gate in GATES if not passed[gate]), None)
            row = {"tenor": c["tenor"], "delta": c["delta_target"], "expiry": c["expiry"], "dte": c["dte"],
                   "strike": c["strike"], "otm_pct": round(c["otm_pct"], 1),
                   "premium_pct": _round_to(c["premium_pct"], 0.05), "score": score,
                   "conditions": [k for k in CONDITIONS if c_flags[k]], "earnings_veto": veto,
                   "liquid": c["liquid"], "value_bp": shown,
                   "value_mid_bp": _round_to(at_mid, 5) if priced else None,
                   "floor_price": round(math.ceil(floor / 0.05 - 1e-9) * 0.05, 2) if priced else None,
                   "cover_pct": cover if blocked is None else 0, "blocked": blocked,
                   "cell_bp": cell["bid_bp"] if cell else None,
                   "cell_t": cell["bid_t"] if cell else None, "cell_months": cell["months"] if cell else 0}
            best.append(row)
            if reference is not None and c["tenor"] == "35d":
                reference.append({**{k: row[k] for k in ("expiry", "delta", "strike", "score", "liquid", "earnings_veto", "value_bp", "cover_pct", "blocked")},
                                  "symbol": n["symbol"], "outside": n["_outside"], "stock": n["_spot"], "bid": c["bid"]})
        # A call worth selling first, then the highest value at its bid.
        ranked = sorted((r for r in best if not r["earnings_veto"]), reverse=True,
                        key=lambda r: (r["blocked"] is None, r["value_bp"] if r["value_bp"] is not None else -1e9,
                                       r["score"]))
        # Every positive call (the screener filters by tenor and delta) plus the two best others,
        # so a stock with nothing worth selling still shows its least-bad option.
        positive = [r for r in ranked if (r["value_bp"] or 0) > 0]
        n["calls"] = positive + [r for r in ranked if (r["value_bp"] or 0) <= 0][:2]
        n["score"] = max((r["score"] for r in best), default=0)
        n["conditions"] = {k: bool(v) for k, v in flags.items()}
        n["vetoed_calls"] = sum(r["earnings_veto"] for r in best)
        n["blocked"] = (None if any(r["blocked"] is None for r in best)
                        else max((r["blocked"] for r in best), key=GATES.index))
        if ranked and ranked[0]["blocked"] is None and not n["_outside"]:
            top.append(dict(ranked[0], symbol=n["symbol"], quote_provider=chains[n["symbol"]].get("provider")))

    top.sort(key=lambda r: (r["value_bp"], r["cover_pct"]), reverse=True)
    out_names = []
    for n in names:
        row = {"symbol": n["symbol"], "status": n["status"], "next_earnings": n.get("next_earnings")}
        if (chains.get(n["symbol"]) or {}).get("provider"):
            row["quote_provider"] = chains[n["symbol"]]["provider"]
        if "earnings_estimate" in n:
            row["earnings_estimate"] = n["earnings_estimate"]
        if n["_outside"]:
            row["outside_index"] = True
        if unread and not n["next_earnings"] and n.get("vetoed_calls"):
            row["earnings_unknown"] = True
        if n.get("_rejected"):
            row["rejected_quotes"] = n["_rejected"]
        if "calls" in n:
            row.update(score=n["score"], conditions=n["conditions"], calls=n["calls"],
                       vetoed_calls=n["vetoed_calls"], blocked=n["blocked"])
        out_names.append(row)
    hist = {str(s): sum(1 for n in members if n.get("score") == s) for s in range(5)}
    coverage = len(members) / max(len(universe), 1)
    modeled = [chain for chain in chains.values() if chain.get("provider") in ("Nasdaq",MONTHLY)]
    method = {}
    if modeled:
        label = ("Nasdaq delayed composite chains. Modeled IV and delta use a European approximation "
                 "and a forward inferred from call and put midpoints. Early exercise is excluded.")
        providers = dict(Counter(c["provider"] for c in modeled))
        if MONTHLY in providers:
            base = ("Nasdaq composite uses call and put midpoints. " if "Nasdaq" in providers else "")
            label = base + ("Yahoo Finance monthly options use trailing dividend yield. "
                            "Modeled IV and delta use delayed quotes and exclude early exercise.")
        method = {"method":"Forward Black model", "providers":providers, "rate_source":"US Treasury one-month par yield",
                  "rate_date":modeled[0]["rate_date"],"rate":modeled[0]["treasury_1m"],
                  "first_observed":min(c["observed_at"] for c in modeled),
                  "last_observed":max(c["observed_at"] for c in modeled),
                  "precision":"Chain session date and receipt time. Individual quote timestamps unavailable."}
    elif any(c.get("provider")=="Polygon" for c in chains.values()):
        label = "Polygon snapshots with dated quotes and reported Greeks"
    else:
        label = "Local research sample"
    return {
        "schema": "darwin_cc.v2",
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "trading_date": today.isoformat(),
        "quote_source": label, "quote_method": method,
        "universe": {"count": len(universe), "scored": len(members), "coverage": round(coverage, 3),
                     "missing": sorted(n["symbol"] for n in names if n["status"] != "ok" and not n["_outside"])},
        "outside_index": {"count": len(outside), "scored": len(live) - len(members),
                          "missing": sorted(n["symbol"] for n in names if n["status"] != "ok" and n["_outside"])},
        "rule": {"min_score": MIN_TOP_SCORE, "min_cell_t": MIN_TOP_CELL_T, "max_spread_pct": LIQUID_REL_SPREAD * 100,
                 "min_contracts_open": LIQUID_OPEN_INTEREST, "full_cover_bp_per_30d": FULL_COVER_BP,
                 "commission_per_share": COMMISSION},
        "earnings": earnings_meta or {},
        "medians": {k: (round(v, 4) if v is not None else None) for k, v in med.items()},
        "score_histogram": hist,
        "top": top[:40],
        "names": out_names,
        "method": {**{k: lookup[k] for k in ("what", "sample", "conditions", "tenor_buckets_days", "validation")},
                   "at_bid_35d_20d": [{"score": c["score"], "bp": c["bid_bp"], "t": c["bid_t"]}
                                      for c in sorted(lookup["cells"], key=lambda c: c["score"])
                                      if c["tenor"] == "35d" and c["delta"] == 0.2]},
    }


# --------------------------------------------------------------------------- #

def load_universe() -> list[str]:
    doc = json.loads(UNIVERSE.read_text(encoding="utf-8"))
    return sorted({str(t).strip().upper() for t in doc.get("tickers") or [] if t})


def load_extra() -> list[str]:
    """Followed names outside the index with US-listed options. Reviewed by hand: a ticker such as
    CSU means a different company on a US exchange than on the one we follow."""
    doc = json.loads(EXTRA_NAMES.read_text(encoding="utf-8"))
    return sorted({str(t).strip().upper() for t in doc["tickers"]})


def session_catchup_due(now, path=OUTPUT):
    """Use a completed supervisor run only to catch a missed live session."""
    from market_sessions import NEW_YORK, session_close
    if not quote_window(now):
        return False
    day = now.astimezone(NEW_YORK).date()
    # Leave the post-close quote grace period to finish an in-flight scan.
    if now >= session_close(day):
        return False
    try:
        prior = json.loads(Path(path).read_text(encoding="utf-8"))
        u = prior["universe"]
        at = datetime.fromisoformat(prior["generated_at"].replace("Z", "+00:00"))
        return not (prior["trading_date"] == str(day) and at.tzinfo is not None
                    and at <= now and at.astimezone(NEW_YORK).date() == day
                    and u["count"] > 0 and MIN_COVERAGE * u["count"] <= u["scored"] <= u["count"])
    except (FileNotFoundError, KeyError, AttributeError, ValueError, TypeError):
        return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--output", default=str(OUTPUT))
    ap.add_argument("--limit", type=int, default=0, help="score only the first N symbols (smoke test)")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--chains-cache", help="local development only: reuse/save raw chains at this path "
                                           "(never commit it -- raw vendor quotes)")
    ap.add_argument("--reference", help="also write every 35-day call as judged, for the paper record (never commit it)")
    args = ap.parse_args(argv)

    now = datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        today = now.astimezone(ZoneInfo("America/New_York")).date()
    except Exception:  # no tz database (bare Windows Python): EDT offset is close enough for a date
        today = (now - timedelta(hours=4)).date()
    universe = load_universe()
    if args.limit:
        universe = universe[: args.limit]
    # Outside names come last, so a source that stops answering costs the index nothing.
    extra = [] if args.limit else [s for s in load_extra() if s not in set(universe)]
    symbols = [*universe, *extra]
    lookup = json.loads(LOOKUP.read_text(encoding="utf-8"))
    from darwin_technicals import prepare
    technicals, model_source = prepare(symbols, json.loads(TECHNICALS.read_text(encoding="utf-8")), now)
    print(f"  aligned technical inputs: {len(technicals)}/{len(symbols)} at {model_source['as_of']}", flush=True)
    print(f"universe {len(universe)} plus {len(extra)} outside it; fetching dated option chains ...", flush=True)
    t0 = time.time()
    cache = Path(args.chains_cache) if args.chains_cache else None
    if cache and cache.exists():
        chains = json.loads(cache.read_text(encoding="utf-8"))
    else:
        chains = fetch_chains(symbols, workers=args.workers)
        if len(chains) < MIN_COVERAGE*len(universe) and os.getenv("POLYGON_API_KEY") and not cache:
            # Do not blend reported deltas and modeled deltas in one cross-section.
            alternate = fetch_snapshot_chains(symbols, today, os.environ["POLYGON_API_KEY"])
            if len(alternate)>len(chains):
                chains = alternate
        if cache:
            cache.write_text(json.dumps(chains), encoding="utf-8")
    print(f"  {len(chains)} chains in {time.time() - t0:.0f}s", flush=True)
    index_chains = sum(s in chains for s in universe)
    if not args.limit and index_chains < MIN_COVERAGE * len(universe):
        if not cache and not quote_window(now) and Path(args.output).exists():
            prior = json.loads(Path(args.output).read_text(encoding="utf-8"))
            if (prior.get("trading_date")==completed_session(now) and
                    (prior.get("universe") or {}).get("coverage",0)>=MIN_COVERAGE):
                print("Outside the quote window. Keeping the completed session with its original clock.")
                return 0
        print(f"refusing to publish: {index_chains}/{len(universe)} chains available", file=sys.stderr)
        return 1
    earnings, meta = fetch_earnings(today, now=datetime.now(timezone.utc))
    print(f"  earnings calendar: {meta}", flush=True)
    if not calendar_loaded(meta):
        backup, alternative = fetch_earnings_windows(symbols, today)
        print(f"  alternative earnings windows: {len(backup)}/{len(symbols)}", flush=True)
        if calendar_loaded(alternative):
            # A positive Nasdaq observation can tighten the window, never remove a veto.
            for symbol in backup.keys() & earnings.keys():
                backup[symbol] = min(earnings[symbol], backup[symbol])
            earnings, meta = backup, alternative
    now = datetime.now(timezone.utc)
    previous = None
    if Path(args.output).exists():
        try:
            previous = json.loads(Path(args.output).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"  previous signal unreadable, no calendar fallback: {exc}", file=sys.stderr)
    chosen = choose_earnings(earnings, meta, previous, universe, now)
    if chosen is not None and chosen[1].get("fallback"):
        earnings, meta = chosen
        # An outside name the previous signal never listed has no known report date, so its veto
        # would be blind. Leave it out of this run instead of refusing the whole index.
        dated = {_norm(n.get("symbol", "")) for n in previous["names"]}
        extra = [s for s in extra if _norm(s) in dated]
        print(f"::warning title=Darwin CC earnings fallback::Nasdaq calendar loaded "
              f"{meta['live_attempt']['days_ok']}/{meta['live_attempt']['days_requested']} days "
              f"(attempts {meta['live_attempt']['attempts']}); using the calendar published with the previous "
              f"signal, fetched {meta['fetched_at']} ({meta['age_hours']}h old, limit "
              f"{FALLBACK_MAX_AGE.total_seconds() / 3600:.0f}h)", flush=True)
    reference: list[dict] = []
    payload = build_payload(universe, technicals, chains, earnings, lookup, today=today, now=now,
                            earnings_meta=meta, extra=extra, reference=reference)
    payload["technical_inputs"] = model_source
    listing = json.loads(UNIVERSE.read_text(encoding="utf-8"))
    if listing.get("verification") and set(listing["tickers"]) == set(universe):
        payload["universe"]["as_of"] = listing.get("as_of")
    cov = payload["universe"]["coverage"]
    if payload["universe"]["scored"] < MIN_COVERAGE*len(universe) and not args.limit:
        print(f"refusing to publish: only {cov:.0%} of the universe scored (need {MIN_COVERAGE:.0%})", file=sys.stderr)
        return 1
    if chosen is None:
        prev_at = ((previous or {}).get("earnings") or {}).get("fetched_at")
        print("refusing to publish: insufficient dated earnings coverage for the veto",
              file=sys.stderr)
        print(f"  no fallback: the previous signal's calendar (fetched_at {prev_at}) is missing, older than "
              f"{FALLBACK_MAX_AGE.total_seconds() / 3600:.0f}h, incomplete, or does not cover today's universe",
              file=sys.stderr)
        return 1
    Path(args.output).write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    if args.reference:
        Path(args.reference).write_text(json.dumps({"trading_date": payload["trading_date"], "generated_at": payload["generated_at"],
                                                    "coverage": cov, "failed_days": meta.get("failed_days") or [], "rows": reference}), encoding="utf-8")
    print(f"wrote {args.output}: scored {payload['universe']['scored']}, top {len(payload['top'])}, "
          f"scores {payload['score_histogram']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
