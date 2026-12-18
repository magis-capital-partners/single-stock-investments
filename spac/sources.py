"""Public EDGAR, exchange directory and delayed-price inputs."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit

from _system.scripts.sec_client import SecClient

from .common import ET, SEC_AGENT, UTC, atomic_bytes, iso_time, number, session_close

SEC_DATA = "https://data.sec.gov"
SEC_ARCHIVES = "https://www.sec.gov/Archives/edgar"
SEC_TICKERS = "https://www.sec.gov/files/company_tickers_exchange.json"
SYMBOL_DIRECTORY = "https://www.nasdaqtrader.com/dynamic/SymDir"
DIRECTORIES = [f"{SYMBOL_DIRECTORY}/{venue}listed.txt" for venue in ("nasdaq", "other")]
MARKET_BASE = "https://query1.finance.yahoo.com/v8/finance/chart"
OPTIONS_BASE = "https://api.nasdaq.com/api/quote"
SEC_HOSTS = {"www.sec.gov", "data.sec.gov"}
PUBLIC_HOSTS = SEC_HOSTS | {
    "www.nasdaqtrader.com",
    "query1.finance.yahoo.com",
    "api.nasdaq.com",
}
MARKET_AGENT = "Mozilla/5.0 (compatible; Magis research)"
SPAC_NAME = re.compile(
    r"\b(?:acquisition|blank check|spac|merger|capital growth)\b", re.IGNORECASE
)


class PublicDataError(ValueError):
    pass


class PublicCache:
    def __init__(self, directory: Path, *, offline=False, refresh=False):
        self.directory = directory
        self.offline = offline
        self.refresh = refresh
        self.sec = SecClient(min_interval=0.125, max_attempts=3, user_agent=SEC_AGENT)
        self.market = SecClient(
            min_interval=0.25, max_attempts=2, user_agent=MARKET_AGENT
        )
        self.denied = {}
        self.lock = Lock()

    def get(
        self, url: str, ttl: int | None = None, *, not_before=None
    ) -> tuple[bytes, str]:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in PUBLIC_HOSTS
            or parsed.username
            or parsed.port
        ):
            raise PublicDataError(f"Unsupported public source: {url}")
        path = (
            self.directory / parsed.hostname / hashlib.sha256(url.encode()).hexdigest()
        )
        try:
            stamp = path.stat().st_mtime
            fresh = not_before is None or stamp >= not_before.timestamp()
            if (
                self.offline
                or ttl is None
                or (fresh and not self.refresh and time.time() - stamp < ttl)
            ):
                return path.read_bytes(), iso_time(datetime.fromtimestamp(stamp, UTC))
        except FileNotFoundError:
            pass
        if self.offline:
            raise PublicDataError(f"No cached response for {url}")
        key = "SEC" if parsed.hostname in SEC_HOSTS else parsed.hostname
        with self.lock:
            denial = self.denied.get(key)
        if denial and time.monotonic() < denial[0]:
            raise PublicDataError(f"{key} is cooling down after HTTP {denial[1]}")
        client = self.sec if key == "SEC" else self.market
        try:
            payload = client.get_bytes(url, timeout=20)
        except HTTPError as exc:
            if exc.code in {403, 429}:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                wait = (
                    int(retry_after) if retry_after and retry_after.isdigit() else 120
                )
                with self.lock:
                    self.denied[key] = (time.monotonic() + max(120, wait), exc.code)
            raise PublicDataError(f"HTTP {exc.code} for {url}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise PublicDataError(f"{url}: {exc}") from exc
        atomic_bytes(path, payload)
        return payload, iso_time(datetime.fromtimestamp(path.stat().st_mtime, UTC))

    def data(self, url, *, ttl=None, not_before=None) -> tuple[dict, str]:
        raw, fetched = self.get(url, ttl, not_before=not_before)
        try:
            return json.loads(raw), fetched
        except (ValueError, UnicodeError) as exc:
            raise PublicDataError(f"Invalid JSON from {url}") from exc


def security_kind(name: str) -> str:
    label = name.rsplit(" - ", 1)[-1].lower()
    if re.match(r"(?:[a-z]+ )?rights?(?:$|[\s,(])", label):
        return "right"
    if (
        re.search(r"\bunits?(?:$|[\s,(])", label)
        and "warrant" not in label.split("unit", 1)[0]
    ):
        return "unit"
    if re.search(r"\bwarrants?\b", label):
        return "warrant"
    return "common"


def issuer_name(name: str) -> str:
    if " - " in name:
        return name.split(" - ", 1)[0].strip()
    return re.split(
        r"\s+(?:units?|warrants?|rights?|ordinary shares?|common stock)\b",
        name,
        flags=re.IGNORECASE,
    )[0]


def symbol_key(symbol: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", symbol.upper())


def directory_records(body: str, nasdaq: bool):
    rows = csv.DictReader(body.splitlines(), delimiter="|")
    key = "Symbol" if nasdaq else "ACT Symbol"
    if not rows.fieldnames or not {key, "Security Name", "ETF", "Test Issue"} <= set(
        rows.fieldnames
    ):
        raise PublicDataError("Unexpected exchange directory format")
    for row in rows:
        ticker = (row.get(key) or "").strip()
        if not ticker or row.get("Test Issue") != "N" or row.get("ETF") != "N":
            continue
        yield {
            "ticker": ticker,
            "name": row["Security Name"],
            "venue": "Nasdaq"
            if nasdaq
            else {
                "A": "NYSE American",
                "N": "NYSE",
                "P": "NYSE Arca",
                "Z": "Cboe BZX",
                "V": "IEX",
            }.get(row.get("Exchange"), row.get("Exchange")),
            "fin_status": row.get("Financial Status"),
        }


def build_universe(listings: list[dict], sec_tickers: dict) -> list[dict]:
    """Anchor on listed components, using CIK before considering name or root matches."""
    fields = sec_tickers["fields"]
    companies = [dict(zip(fields, values)) for values in sec_tickers["data"]]
    by_symbol = {symbol_key(row["ticker"]): row for row in companies}
    by_name = defaultdict(set)
    groups = defaultdict(dict)

    def name_key(value):
        return re.sub(
            r"(?:INCORPORATED|INC|CORPORATION|CORP|LTD|LIMITED)$", "", symbol_key(value)
        )

    for company in companies:
        by_name[name_key(company["name"])].add(str(company["cik"]).zfill(10))

    common_by_symbol = {
        symbol_key(row["ticker"]): row
        for row in listings
        # ACT preferred suffixes contain "$". Removing punctuation from CTA$A
        # otherwise lets a NYSE preferred replace the unrelated Nasdaq CTAA.
        if "$" not in row["ticker"] and security_kind(row["name"]) == "common"
        and not re.search(r"\bpreferred\b", row["name"], re.IGNORECASE)
    }
    common_by_cik = defaultdict(list)
    for symbol, row in common_by_symbol.items():
        company = by_symbol.get(symbol)
        if company:
            common_by_cik[str(company["cik"]).zfill(10)].append(row)

    for row in listings:
        kind = security_kind(row["name"])
        if kind == "common":
            continue
        ticker = row["ticker"]
        name = issuer_name(row["name"])
        company = by_symbol.get(symbol_key(ticker))
        root = re.sub(
            {
                "right": r"[.\- ]?(?:RT|R)$",
                "warrant": r"[.\- ]?(?:WS|WT|W)$",
                "unit": r"[.\- ]?U$",
            }[kind],
            "",
            ticker,
        )
        common = common_by_symbol.get(symbol_key(root))
        if (
            not company
            and common
            and name_key(issuer_name(common["name"])) == name_key(name)
        ):
            company = by_symbol.get(symbol_key(common["ticker"]))
        ids = by_name.get(name_key(name), set())
        cik = (
            str(company["cik"]).zfill(10)
            if company
            else (next(iter(ids)) if len(ids) == 1 else None)
        )
        if not cik and not SPAC_NAME.search(name) and kind == "unit":
            continue
        key = cik or f"unmapped:{row['venue']}:{name_key(name)}:{root}"
        group = groups[key]
        group.setdefault("cik", cik)
        group.setdefault("base", root or ticker)
        group.setdefault("name", name)
        group.setdefault("venue", row["venue"])
        group.setdefault("fin_status", row["fin_status"])
        group.setdefault("entity_type", "despac_or_other")
        group.setdefault(kind, ticker)
        group.setdefault(kind + "_name", row["name"])

    output = []
    for group in groups.values():
        matches = common_by_cik.get(group["cik"], [])
        preferred = next(
            (row for row in matches if row["ticker"] == group["base"]), None
        )
        common = preferred or (matches[0] if len(matches) == 1 else None)
        if common:
            group["base"] = common["ticker"]
            group["common"] = common["ticker"]
            group["common_name"] = common["name"]
            group["fin_status"] = common["fin_status"]
        for kind in ("common", "unit", "right", "warrant"):
            group.setdefault(kind, None)
            group.setdefault(kind + "_name", None)
        output.append(group)
    return sorted(output, key=lambda row: (row["base"], row["cik"] or ""))


def live_universe(cache: PublicCache) -> tuple[list[dict], dict, dict]:
    issuers, _ = cache.data(SEC_TICKERS, ttl=3600)
    records = []
    for url, nasdaq in zip(DIRECTORIES, (True, False)):
        body, _ = cache.get(url, 1800)
        rows = list(directory_records(body.decode("utf-8-sig"), nasdaq))
        if not rows:
            raise PublicDataError(
                f"Exchange directory returned no listed securities: {url}"
            )
        records.extend(rows)
    listed = {row["ticker"]: row for row in records}
    return build_universe(records, issuers), issuers, listed


def chart_symbol(symbol: str, role: str | None = None) -> str:
    # ACT and chart feeds use different NYSE component suffixes. A share
    # class with the same letter must keep its own listing identity.
    if role == "unit" and symbol.endswith(".U"):
        return symbol[:-2] + "-UN"
    if role == "warrant" and symbol.endswith(".W"):
        return symbol[:-2] + "-WT"
    return re.sub(r"[. ]", "-", symbol).replace("-WS", "-WT")


def chart(cache: PublicCache, symbol: str, as_of: str, observed_at: str, *, role=None) -> dict:
    query = urlencode({"range": "1y", "interval": "1d", "events": "splits"})
    if role == "ambiguous":
        raise PublicDataError(f"Conflicting listing types for {symbol}")
    provider_symbol = chart_symbol(symbol, role)
    url = f"{MARKET_BASE}/{quote(provider_symbol, safe='')}?{query}"
    data, fetched = cache.data(
        url, ttl=900, not_before=session_close(as_of) + timedelta(minutes=15)
    )
    detail = ((data.get("chart") or {}).get("result") or [{}])[0] or {}
    meta = detail.get("meta") or {}
    if (meta.get("symbol") or "").upper() != provider_symbol.upper():
        raise PublicDataError(f"Chart symbol mismatch for {symbol}")
    if meta.get("currency") not in (None, "USD"):
        raise PublicDataError(f"Unexpected quote currency for {symbol}")
    table = ((detail.get("indicators") or {}).get("quote") or [{}])[0] or {}
    bars = []
    for timestamp, price, volume in zip(
        detail.get("timestamp") or [],
        table.get("close") or [],
        table.get("volume") or [],
    ):
        day = datetime.fromtimestamp(timestamp, ET).date().isoformat()
        if day <= as_of:
            bars.append({"date": day, "price": number(price), "volume": number(volume)})
    traded = [bar for bar in bars if bar["price"] is not None and bar["price"] > 0]
    if not traded:
        return {
            "sym": symbol,
            "price": None,
            "source": url,
            "fetched_at": fetched,
            "last_trade_date": None,
        }
    end = traded[-1]
    recent = [bar["volume"] for bar in bars[-20:] if bar["volume"] is not None]
    return {
        "sym": symbol,
        "price": end["price"],
        "prev_close": traded[-2]["price"] if len(traded) > 1 else None,
        "mkt_time": end["date"],
        "last_trade_date": end["date"],
        "prev_close_date": traded[-2]["date"] if len(traded) > 1 else None,
        "avg_vol_20d": sum(recent) / len(recent) if recent else None,
        "last_volume": end["volume"],
        "high_52w": max(bar["price"] for bar in traded),
        "low_52w": min(bar["price"] for bar in traded),
        "exchange": meta.get("exchangeName"),
        "currency": meta.get("currency"),
        "bid": None,
        "ask": None,
        "source": url,
        "fetched_at": fetched,
        "available_at": observed_at,
        "bars": bars[-90:],
    }


def listed_options(cache: PublicCache, symbol: str) -> dict:
    query = urlencode({"assetclass": "stocks", "limit": 60})
    url = f"{OPTIONS_BASE}/{quote(symbol, safe='')}/option-chain?{query}"
    data, stamp = cache.data(url, ttl=1800)
    payload = data.get("data")
    if not isinstance(payload, dict):
        return {
            "listed": None,
            "source": url,
            "fetched_at": stamp,
            "iv_note": "Chain unavailable",
        }
    rows = (payload.get("table") or {}).get("rows")
    if not isinstance(rows, list):
        return {
            "listed": None,
            "source": url,
            "fetched_at": stamp,
            "iv_note": "Chain unavailable",
        }
    expiry = None
    chain = []
    for row in rows:
        expiry = row.get("expirygroup") or row.get("expiryDate") or expiry
        strike = number(row.get("strike"))
        if strike is None or expiry is None:
            continue
        try:
            parsed = datetime.fromisoformat(expiry).date().isoformat()
        except ValueError:
            parsed = None
            for fmt in ("%b %d, %Y", "%B %d, %Y"):
                try:
                    parsed = datetime.strptime(expiry, fmt).date().isoformat()  # noqa: DTZ007
                    break
                except ValueError:
                    continue
        if not parsed:
            continue
        for side in ("c", "p"):
            chain.append(
                {
                    "side": "call" if side == "c" else "put",
                    "expiry": parsed,
                    "strike": strike,
                    "price": number(row.get(f"{side}_Last")),
                    "bid": number(row.get(f"{side}_Bid")),
                    "ask": number(row.get(f"{side}_Ask")),
                    "volume": number(row.get(f"{side}_Volume")),
                }
            )
    return {
        "listed": bool(chain),
        "chain": chain,
        "source": url,
        "fetched_at": stamp,
        "iv_note": "Delayed listed option chain",
    }


def collect_quotes(cache, symbols, date, observed_at, workers, *, roles=None):
    def get(symbol):
        try:
            return symbol, chart(cache, symbol, date, observed_at, role=(roles or {}).get(symbol)), None
        except PublicDataError as exc:
            return symbol, None, str(exc)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(get, sorted(set(symbols))))


def full_index(cache: PublicCache, year: int, quarter: int, today) -> list[dict]:
    end = date(year + (quarter == 4), 1 if quarter == 4 else quarter * 3 + 1, 1)
    url = f"{SEC_ARCHIVES}/full-index/{year}/QTR{quarter}/master.idx"
    body, _ = cache.get(url, 3600 if end > today else None)
    lines = body.decode("latin-1").splitlines()
    if not any(line.startswith("CIK|Company Name|Form Type") for line in lines[:30]):
        raise PublicDataError(f"Invalid EDGAR master index: {url}")
    return [
        {
            "cik": cik.zfill(10),
            "name": name,
            "form": form,
            "date": filed,
            "accession": filename.rsplit("/", 1)[-1].removesuffix(".txt"),
        }
        for line in lines
        if (parts := line.split("|")) and len(parts) == 5 and parts[0].isdigit()
        for cik, name, form, filed, filename in [parts]
    ]
