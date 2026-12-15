#!/usr/bin/env python3
"""ClinicalTrials.gov profiles + peer-momentum for biotech quant universe.

Only verified sponsors contribute clinical descriptors. Require a closed year of
monthly observations and use the strategy's point-in-time peer calculation.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from biotech_strategy import BASELINE, clinical_peer_momentum
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "_system" / "scripts"))

from ownership_common import (  # noqa: E402
    CLINICAL_PATH,
    SIGNALS_PATH,
    load_json,
    now_iso,
    save_json,
    yahoo_symbol,
)

RETURNS_DIR = ROOT / "_system" / "reference" / "market-data" / "returns"
CT_API = "https://clinicaltrials.gov/api/v2/studies"
UA = "MarvinResearch/1.0 (marvin@oakcliff-capital.com)"

INDICATION_STOP = {
    "study", "trial", "phase", "patients", "treatment", "disease", "disorder",
    "syndrome", "cancer", "advanced", "metastatic", "adults", "subjects",
}


def tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) > 3 and w not in INDICATION_STOP}


def sponsor_name(name):
    return re.sub(r"[^a-z0-9]", "", str(name or "").casefold())


def fetch_trials_for_sponsor(company: str, *, max_studies: int = 8) -> list[dict] | None:
    if not company or len(company) < 3:
        return []
    params = urllib.parse.urlencode(
        {
            "query.spons": company,
            "pageSize": max_studies,
            "format": "json",
            "fields": "NCTId,LeadSponsorName,Condition,Phase,InterventionName",
        }
    )
    url = f"{CT_API}?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.load(resp)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("studies"), list):
        return None
    out: list[dict] = []
    for study in data.get("studies") or []:
        proto = (study.get("protocolSection") or {})
        ident = proto.get("identificationModule") or {}
        sponsor = (proto.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}
        if (sponsor_name(company) != sponsor_name(sponsor.get("name"))
                or not re.fullmatch(r"NCT[0-9]{8}", str(ident.get("nctId")))):
            continue
        cond = proto.get("conditionsModule") or {}
        design = proto.get("designModule") or {}
        arms = proto.get("armsInterventionsModule") or {}
        conditions = cond.get("conditions") or []
        phases = design.get("phases") or []
        interventions = [i.get("name") for i in (arms.get("interventions") or []) if i.get("name")]
        out.append(
            {
                "nct_id": ident.get("nctId"),
                "sponsor": sponsor["name"],
                "conditions": conditions,
                "phases": phases,
                "interventions": interventions[:8],
            }
        )
    return out


def profile_from_trials(ticker: str, company: str, trials: list[dict]) -> dict:
    tags: set[str] = set()
    phases: set[str] = set()
    modalities: set[str] = set()
    for t in trials:
        for c in t.get("conditions") or []:
            tags |= tokenize(c)
        for p in t.get("phases") or []:
            phases.add(str(p))
        for iv in t.get("interventions") or []:
            low = (iv or "").lower()
            if "mrna" in low or "rna" in low:
                modalities.add("mrna")
            if "antibody" in low or "adc" in low or "conjugate" in low:
                modalities.add("adc")
            if "car-t" in low or "cell" in low:
                modalities.add("cell")
            if "small molecule" in low or "inhibitor" in low:
                modalities.add("small_molecule")
            tags |= tokenize(iv)
    # Theme keywords for Insights join
    theme_hits = []
    blob = " ".join(sorted(tags | modalities)).lower()
    if any(x in blob for x in ("obesity", "glp", "semaglutide", "tirzepatide", "incretin")):
        theme_hits.append("Obesity/GLP-1")
    if "adc" in modalities or "conjugate" in blob:
        theme_hits.append("ADC")
    if "mrna" in modalities or "mrna" in blob:
        theme_hits.append("mRNA")
    return {
        "ticker": ticker,
        "company": company,
        "trial_count": len(trials),
        "study_ids": sorted({t["nct_id"] for t in trials}),
        "indication_tags": sorted(tags)[:40],
        "phases": sorted(phases),
        "modalities": sorted(modalities),
        "theme_tags": theme_hits,
        "peer_cluster_id": None,
        "peer_tickers": [],
        "peer_momentum_12m": None,
    }


def dated_return(ticker, today):
    """Both monthly CSV writers use fractional returns. Ignore incomplete months."""
    path = RETURNS_DIR / f"{ticker.upper()}.csv"
    if not path.exists():
        path = RETURNS_DIR / f"{yahoo_symbol(ticker)}.csv"
    if not path.is_file():
        return None
    monthly = {}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            try:
                month = date.fromisoformat((row.get("date") or row.get("Date") or "")[:10]).replace(day=1)
                value = float(row.get("monthly_return") or row.get("return") or row.get("ret"))
            except (TypeError, ValueError):
                continue
            if month >= today.replace(day=1) or not math.isfinite(value) or value < -1:
                continue
            if month in monthly:
                return None
            monthly[month] = value
    if not monthly:
        return None
    end = (max(monthly) + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    if (today - end).days > BASELINE["max_age_days"]["peer_momentum"]:
        return None
    month, total = max(monthly), 1.0
    for _ in range(12):
        if month not in monthly:
            return None
        total *= 1 + monthly[month]
        month = (month - timedelta(days=1)).replace(day=1)
    if not math.isfinite(total):
        return None
    return {"ticker": ticker, "end_date": end.isoformat(), "return_12m": round((total-1)*100, 4)}


def fetch_yahoo_monthly_returns(ticker, today):
    """Keep this small research input separate from shared market history."""
    sym = yahoo_symbol(ticker)
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,24}", sym):
        return None
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1mo&range=2y"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        result = json.load(resp)["chart"]["result"][0]
    if result["meta"]["symbol"].upper() != sym.upper():
        return None
    closes = result["indicators"]["adjclose"][0]["adjclose"]
    monthly = {}
    for ts, value in zip(result["timestamp"], closes, strict=True):
        month = datetime.fromtimestamp(ts, tz=timezone.utc).date().replace(day=1)
        if month >= today.replace(day=1):
            continue
        if month in monthly or not value or value <= 0 or not math.isfinite(value):
            return None
        monthly[month] = value
    end = today.replace(day=1) - timedelta(days=1)
    month = end.replace(day=1)
    for _ in range(12):
        if month not in monthly:
            return None
        month = (month - timedelta(days=1)).replace(day=1)
    if month not in monthly:
        return None
    change = (monthly[end.replace(day=1)] / monthly[month] - 1) * 100
    if math.isfinite(change):
        return {"ticker": ticker, "end_date": end.isoformat(), "return_12m": round(change, 4),
                "source_ref": url, "checked_at": today.isoformat()}
    return None


def update_returns(profiles, today, limit):
    due = sorted((k for k, v in profiles.items() if v.get("sponsor_match") and v.get("study_ids")),
                 key=lambda k: (profiles[k].get("returns_checked") or "", k))
    end = (today.replace(day=1) - timedelta(days=1)).isoformat()
    deadline = time.monotonic() + 45
    for ticker in due:
        if limit <= 0 or time.monotonic() >= deadline:
            break
        profile = profiles[ticker]
        if (profile.get("monthly_return") or {}).get("end_date") == end:
            continue
        if (dated_return(ticker, today) or {}).get("end_date") == end:
            continue
        profile["returns_checked"] = today.isoformat()
        limit -= 1
        try:
            sample = fetch_yahoo_monthly_returns(ticker, today)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                print(f"Monthly return source deferred after HTTP {exc.code}.")
                break
            sample = None
        except (OSError, ValueError, IndexError, KeyError, TypeError, OverflowError):
            print("Monthly return source unavailable or invalid. Retaining prior observations.")
            break
        if sample:
            profile["monthly_return"] = sample
        time.sleep(0.25)


def refresh_profiles(universe, profiles, today, limit):
    """Rotate the oldest checks first, keeping previous evidence on a failed poll."""
    selected = {}
    for ticker, row in universe.items():
        company = row.get("company") or row.get("issuer") or ""
        saved = profiles.get(ticker, {})
        if not company or sponsor_name(saved.get("company")) != sponsor_name(company):
            saved = {}
        selected[ticker] = dict(saved) if saved else profile_from_trials(ticker, company, [])
    cutoff = (today - timedelta(days=7)).isoformat()
    due = sorted((k for k, v in selected.items() if (v.get("checked_at") or "") < cutoff
                  and len(sponsor_name(v.get("company"))) >= 3),
                 key=lambda k: (selected[k].get("checked_at") or "", k))
    deadline = time.monotonic() + 60
    for ticker in due[:max(0, limit)]:
        if time.monotonic() >= deadline:
            break
        saved = selected[ticker]
        company = saved["company"]
        try:
            trials = fetch_trials_for_sponsor(company)
        except (ValueError, KeyError, TypeError, AttributeError):
            trials = None
        if trials is None:
            print("ClinicalTrials response unavailable. Retaining last sponsor evidence.")
            break
        if trials:
            current = profile_from_trials(ticker, company, trials)
            unchanged = all(current[k] == saved.get(k) for k in ("study_ids", "indication_tags", "modalities"))
            current.update(source_ref=CT_API, known_at=(saved.get("known_at") if unchanged else None) or today.isoformat())
            for field in ("returns_checked", "monthly_return"):
                if field in saved:
                    current[field] = saved[field]
            selected[ticker] = current
        selected[ticker].update(checked_at=today.isoformat(), sponsor_match=bool(trials))
        time.sleep(0.25)
    return selected


def add_peer_returns(profiles, today):
    dated, returns = [], []
    for ticker, row in profiles.items():
        row.update(peer_momentum_12m=None, peer_tickers=[], peer_cluster_id=None,
                   observed_at=None, peer_count=0, status="missing_verified_profile")
        if not (row.get("checked_at") and row.get("study_ids") and row.get("sponsor_match") and row.get("known_at")
                and (today - timedelta(days=45)).isoformat() <= row["checked_at"] <= today.isoformat()):
            continue
        dated.append({"ticker": ticker, "known_at": row["known_at"],
                      "clinical_tags": row["indication_tags"] + row["modalities"]})
        prices = dated_return(ticker, today)
        last = row.get("monthly_return") or {}
        if (last.get("ticker") == ticker and last.get("source_ref")
                and (today - timedelta(days=BASELINE["max_age_days"]["peer_momentum"])).isoformat()
                <= last["end_date"] < today.isoformat()
                and (not prices or last["end_date"] > prices["end_date"])):
            prices = last
        if prices:
            returns.append(prices)
    dates = {r["ticker"]: r["end_date"] for r in returns}
    for ticker, result in clinical_peer_momentum(dated, returns, today.isoformat()).items():
        row = profiles[ticker]
        row.update(peer_count=result["peer_count"], peer_tickers=result["peer_tickers"],
                   status=result["status"], peer_momentum_12m=result["peer_momentum_12m"])
        if result["peer_momentum_12m"] is not None:
            row["observed_at"] = min(dates[t] for t in result["peer_tickers"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--max-fetch", type=int, default=40, help="Max ClinicalTrials sponsor lookups")
    ap.add_argument("--fetch-returns", action="store_true", help="Harvest Yahoo monthly returns online")
    args = ap.parse_args()

    signals = load_json(SIGNALS_PATH, {"by_ticker": {}})
    existing = load_json(CLINICAL_PATH, {"by_ticker": {}})
    profiles: dict[str, dict] = dict(existing.get("by_ticker") or {})

    universe = {
        t: row
        for t, row in (signals.get("by_ticker") or {}).items()
        if row.get("in_biotech_quant_universe") and ":" not in t
    }

    today = datetime.now(timezone.utc).date()
    profiles = refresh_profiles(universe, profiles, today, 0 if args.offline else args.max_fetch)
    if args.fetch_returns and not args.offline:
        update_returns(profiles, today, args.max_fetch)
    add_peer_returns(profiles, today)

    payload = {
        "generated_at": now_iso(),
        "schema_version": 2,
        "status": "live" if any((p.get("trial_count") or 0) > 0 for p in profiles.values()) else "partial",
        "ticker_count": len(profiles),
        "by_ticker": profiles,
        "notes": "Peer momentum uses similarity-weighted, dated returns from at least three other verified sponsors.",
    }
    save_json(CLINICAL_PATH, payload)

    for ticker, prof in profiles.items():
        if ticker in signals.get("by_ticker", {}):
            sig = signals["by_ticker"][ticker]
            sig["peer_momentum_12m"] = prof.get("peer_momentum_12m")
            sig["peer_cluster_id"] = prof.get("peer_cluster_id")
            sig["clinical_theme_tags"] = prof.get("theme_tags")
    save_json(SIGNALS_PATH, signals)
    with_momo = sum(1 for p in profiles.values() if p.get("peer_momentum_12m") is not None)
    print(f"Wrote clinical profiles for {len(profiles)} tickers ({with_momo} with peer momentum)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
