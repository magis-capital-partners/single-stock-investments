#!/usr/bin/env python3
"""FINRA Equity Short Interest (biweekly) → biotech quant short factors.

Downloads free CDN CSVs: https://cdn.finra.org/equity/otcmarket/biweekly/shrtYYYYMMDD.csv
Offline: rebuild scores from cached CSV under ownership/short_interest/.
"""
from __future__ import annotations

import argparse
import csv
import io
import calendar
import html
import math
import re
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "_system" / "scripts"))

from ownership_common import (  # noqa: E402
    SHORT_INTEREST_DIR,
    SHORT_INTEREST_PATH,
    SIGNALS_PATH,
    assign_quintiles,
    load_json,
    now_iso,
    save_json,
)

FINRA_DATES = "https://www.finra.org/filing-reporting/regulatory-filing-systems/short-interest"
FINRA_CDN = "https://cdn.finra.org/equity/otcmarket/biweekly/shrt{ymd}.csv"
UA = "MarvinResearch/1.0 (marvin@oakcliff-capital.com)"


def published_settlements(page: str, today: date) -> list[str]:
    """Read the settlement, due and publication columns, including January rollovers."""
    text = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", page)).split())
    sections = re.split(r"(20\d\d)\s*Short Interest Reporting Dates", text)
    months = {month: i for i, month in enumerate(calendar.month_name) if month}
    cell = r"(" + "|".join(months) + r")\s+(\d{1,2})"
    # A row contains three dates. Group only rows with the middle deadline.
    pattern = cell + r"\s*\([A-Za-z]+\)\s*" + cell + r"[^()]{1,55}\([A-Za-z]+\)\s*" + cell
    result = set()
    for year, body in zip(sections[1::2], sections[2::2]):
        for month, d, _, _, pub_month, pub_d in re.findall(pattern, body):
            try:
                settlement = date(int(year), months[month], int(d))
                published = date(int(year) + (month == "December" and pub_month == "January"),
                                 months[pub_month], int(pub_d))
            except ValueError:
                continue
            if today - timedelta(days=120) <= settlement < published <= today:
                result.add(settlement.strftime("%Y%m%d"))
    return sorted(result, reverse=True)


def settlement_candidates(n: int = 3) -> list[str]:
    req = urllib.request.Request(FINRA_DATES, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            page = resp.read().decode("utf-8")
        return published_settlements(page, datetime.now(ZoneInfo("America/New_York")).date())[:n]
    except (OSError, ValueError):
        return []


def short_observation(hit: dict, ymd: str | None, cached: dict, today: date) -> dict:
    """Keep observed float percentage separate from the volume burden proxy."""
    shares, adv = hit.get("short_interest_shares"), hit.get("avg_daily_volume")
    result = {**hit, "settlement_ymd": ymd, "short_interest_pct": None,
              "source": "finra_biweekly", "volume_burden_pct": 100*shares/(20*adv) if shares is not None and adv and adv > 0 else None}
    try:
        observed = date.fromisoformat(cached["short_interest_date"])
        previous = date.fromisoformat(ymd) if ymd and "-" in ymd else date.fromisoformat(f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}") if ymd else date.min
        pct = cached.get("short_percent_float")
        if (previous <= observed <= today and type(pct) in (int, float) and 0 <= pct <= 10
                and (observed != previous or shares is None or cached.get("short_interest_shares") == shares)):
            result.update(short_interest_pct=100*pct, settlement_ymd=observed.isoformat(),
                          short_interest_shares=cached.get("short_interest_shares"),
                          days_to_cover=cached.get("days_to_cover"), source=cached.get("source") or "dated_index_cache",
                          source_ref="_system/reference/market-data/fundamentals/index_float_adv.json", volume_burden_pct=None)
    except (ValueError, KeyError, TypeError):
        pass
    return result


def valid_release(raw, ymd):
    """Check the actual settlement and positions before promoting a candidate."""
    try:
        stamp = date.fromisoformat(f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}").isoformat()
        if stamp > date.today().isoformat():
            return False
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter="|")
        symbols = set()
        for row in reader:
            qty = float(row["currentShortPositionQuantity"])
            if row["settlementDate"] != stamp or not math.isfinite(qty) or qty < 0:
                return False
            symbols.add(row["symbolCode"].strip())
        # Reject incomplete downloads and HTTP error pages.
        return len(symbols) >= 1000
    except (ValueError, KeyError, TypeError, AttributeError, csv.Error):
        return False


def download_latest_csv(*, offline: bool = False) -> tuple[Path | None, str | None]:
    SHORT_INTEREST_DIR.mkdir(parents=True, exist_ok=True)
    prior, last = None, None
    for path in sorted(SHORT_INTEREST_DIR.glob("shrt????????.csv"), reverse=True):
        ymd = path.stem[4:]
        if valid_release(path.read_bytes(), ymd):
            prior, last = path, ymd
            break
    if offline:
        return prior, last
    deadline = time.monotonic() + 45
    candidates = settlement_candidates()
    if not candidates:
        print("No usable published settlement on the FINRA calendar. Retaining prior data.")
    for ymd in candidates:
        if (last and ymd <= last) or time.monotonic() >= deadline:
            break
        req = urllib.request.Request(FINRA_CDN.format(ymd=ymd), headers={"User-Agent": UA, "Accept": "text/csv,*/*"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                time.sleep(0.25)
                continue
            print(f"Short-interest refresh deferred after HTTP {exc.code}.")
            break
        except (OSError, TimeoutError):
            print("Short-interest source unavailable. Retaining the last settlement.")
            break
        if not valid_release(raw, ymd) or (prior and len(raw) < 0.8 * prior.stat().st_size):
            print(f"Invalid or incomplete settlement for {ymd}. Retaining the prior release.")
            break
        dest = SHORT_INTEREST_DIR / f"shrt{ymd}.csv"
        temp = dest.with_suffix(".tmp")
        temp.write_bytes(raw)
        temp.replace(dest)
        return dest, ymd
    return prior, last


def parse_finra_csv(path: Path) -> dict[str, dict]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    # FINRA biweekly files are pipe-delimited
    dialect_delim = "|" if "|" in text.splitlines()[0] else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=dialect_delim)
    by_sym: dict[str, dict] = {}
    for row in reader:
        # Column names vary slightly across FINRA releases
        sym = (
            row.get("symbolCode")
            or row.get("SymbolCode")
            or row.get("symbol")
            or row.get("Symbol")
            or ""
        ).upper().strip()
        if not sym:
            continue

        def _f(*keys: str) -> float | None:
            for k in keys:
                v = row.get(k)
                if v is None or v == "":
                    continue
                try:
                    return float(str(v).replace(",", ""))
                except ValueError:
                    continue
            return None

        si_shares = _f(
            "currentShortPositionQuantity",
            "shortInterest",
            "ShortInterestQuantity",
            "shortPosition",
        )
        adv = _f(
            "averageDailyVolumeQuantity",
            "avgDailyVolume",
            "AverageDailyShareVolume",
            "averageDailyVolume",
        )
        days = _f("daysToCoverQuantity", "daysToCover", "DaysToCover")
        if days is None and si_shares and adv and adv > 0:
            days = round(si_shares / adv, 2)
        by_sym[sym] = {
            "symbol": sym,
            "short_interest_shares": si_shares,
            "avg_daily_volume": adv,
            "days_to_cover": days,
        }
    return by_sym


QUOTE = ("https://query2.finance.yahoo.com/v10/finance/quoteSummary/{}"
         "?modules=defaultKeyStatistics,summaryDetail,price")
FLOAT_SOURCE = "finra_biweekly+yahoo_shortPercentOfFloat"


def published_float(data, ticker, company, hit, settlement):
    """Only attach the published percentage to a matching FINRA observation."""
    from biotech_spend_evidence import name_key
    from fetch_float_adv import _epoch_date
    try:
        result, = data["quoteSummary"]["result"]
        issuer, stats = result["price"], result["defaultKeyStatistics"]
        if (issuer.get("symbol") != ticker or issuer.get("quoteType") != "EQUITY"
                or not name_key(company) or name_key(company) == ticker
                or name_key(issuer.get("longName")) != name_key(company)):
            return None
        if _epoch_date(stats["dateShortInterest"]["raw"]) != settlement:
            return None
        shares, pct = stats["sharesShort"]["raw"], stats["shortPercentOfFloat"]["raw"]
        if (type(shares) is not int or shares < 0 or shares != hit.get("short_interest_shares")
                or type(pct) not in (int, float) or not 0 <= pct <= 10):
            return None
        return round(100*pct, 6)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None


def attach_float(by_ticker, universe, prior, today, *, online, fetch=None, budget=80):
    """Rotate missed lookups. Reuse a match only for that company and settlement."""
    from fetch_float_adv import _get_json
    deadline = time.monotonic() + 95
    due = []
    for t, row in by_ticker.items():
        if (row.get("source") != "finra_biweekly" or not re.fullmatch("[A-Z]{1,5}", t)
                or not row.get("settlement_ymd") or row.get("short_interest_shares") is None):
            continue
        company = universe[t].get("company")
        previous = prior.get(t, {})
        if (company and previous.get("float_issuer") == company and previous.get("source") == FLOAT_SOURCE
                and previous.get("source_ref") == QUOTE.format(t)
                and previous.get("settlement_ymd") == row["settlement_ymd"]
                and previous.get("short_interest_shares") == row["short_interest_shares"]
                and type(previous.get("short_interest_pct")) in (int, float)
                and 0 <= previous["short_interest_pct"] <= 1000):
            for key in ("float_issuer", "short_interest_pct", "source_ref", "source", "float_checked"):
                row[key] = previous.get(key)
            continue
        if previous.get("float_checked"):
            row["float_checked"] = previous["float_checked"]
        if online and company and row.get("float_checked") != str(today):
            due.append((row.get("float_checked", ""), t))
    for _, t in sorted(due)[:budget]:
        if time.monotonic() >= deadline:
            break
        url = QUOTE.format(t)
        by_ticker[t]["float_checked"] = str(today)
        data = fetch(t) if fetch else _get_json(url, timeout=10, auth_yahoo=True)
        if (not isinstance(data, dict) or not isinstance(data.get("quoteSummary"), dict)
                or not data["quoteSummary"].get("result")):
            print("Dated short percentages unavailable. Preserving matched observations.")
            break
        row, company = by_ticker[t], universe[t]["company"]
        pct = published_float(data, t, company, row, row["settlement_ymd"])
        if pct is not None:
            row.update(float_issuer=company, short_interest_pct=pct, source_ref=url, source=FLOAT_SOURCE)
        if not fetch:
            time.sleep(0.60)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()

    signals = load_json(SIGNALS_PATH, {"by_ticker": {}})
    universe = {
        t: row
        for t, row in (signals.get("by_ticker") or {}).items()
        if row.get("in_biotech_quant_universe")
    }
    path, ymd = download_latest_csv(offline=args.offline)
    finra = parse_finra_csv(path) if path else {}
    cache = load_json(ROOT / "_system/reference/market-data/fundamentals/index_float_adv.json", {}).get("by_ticker") or {}
    prior = load_json(SHORT_INTEREST_PATH, {}) or {}
    if not path and prior.get("by_ticker"):
        print("No verified FINRA file. Retaining previous short interest.")
        return 0
    by_ticker: dict[str, dict] = {}
    si_pct_inputs: dict[str, float] = {}

    from biotech_strategy import BASELINE
    today = date.today()
    for ticker in universe:
        if ":" in ticker:
            continue
        sym = ticker.upper().replace(".", "")
        hit = finra.get(ticker.upper()) or finra.get(sym)
        observation = short_observation(hit or {}, ymd if hit else None, cache.get(ticker) or {}, date.today())
        if not hit and observation.get("short_interest_pct") is None:
            continue
        observation["ticker"] = ticker
        if hit and path and observation["source"] == "finra_biweekly":
            observation["settlement_ymd"] = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"
            observation["source_file"] = str(path.relative_to(ROOT)).replace("\\", "/")
        by_ticker[ticker] = observation

    attach_float(by_ticker, universe, prior.get("by_ticker") or {}, today, online=not args.offline)
    for ticker, observation in by_ticker.items():
        if observation.get("short_interest_pct") is None:
            continue
        age = (today - date.fromisoformat(observation["settlement_ymd"])).days
        if age > BASELINE["max_age_days"]["short_interest"]:
            observation["expired_pct"] = observation.pop("short_interest_pct")
            observation.update(short_interest_pct=None, data_status="stale", missing_reason="Float percentage expired.")
            continue
        si_pct_inputs[ticker] = float(observation["short_interest_pct"])

    if not by_ticker and prior.get("by_ticker"):
        print("No matching symbols. Retaining previous short interest.")
        return 0
    quintiles = assign_quintiles(si_pct_inputs, higher_is_better=True)
    for ticker, row in by_ticker.items():
        q = quintiles.get(ticker)
        row["short_interest_quintile"] = q
        cons_q = (universe.get(ticker) or {}).get("consensus_quintile") or 3
        # High SI + weak consensus → diversified short candidate
        score = 0.0
        if q:
            score += q * 12
        if cons_q <= 2:
            score += 25
        elif cons_q <= 3:
            score += 10
        if (universe.get(ticker) or {}).get("convergence_flag"):
            score *= 0.5
        row["short_candidate_score"] = round(min(100, score), 1)

    payload = {
        "generated_at": now_iso(),
        "settlement_ymd": ymd,
        "source": "Dated FINRA shares and published float percentages; see per-row provenance",
        "ticker_count": len(by_ticker),
        "by_ticker": by_ticker,
        "notes": "Context-tier market data. Diversified short book input — not single-name conviction.",
    }
    save_json(SHORT_INTEREST_PATH, payload)

    for ticker in universe:
        row = by_ticker.get(ticker, {})
        if ticker in signals.get("by_ticker", {}):
            sig = signals["by_ticker"][ticker]
            sig["short_interest_pct"] = row.get("short_interest_pct")
            sig["short_interest_quintile"] = row.get("short_interest_quintile")
            sig["days_to_cover"] = row.get("days_to_cover")
            sig["short_candidate_score"] = row.get("short_candidate_score")
            sig["short_interest_observed_at"] = row.get("settlement_ymd")
            sig["short_interest_source"] = row.get("source")
    save_json(SIGNALS_PATH, signals)
    print(f"Wrote FINRA SI for {len(by_ticker)} quant tickers (settlement {ymd})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
