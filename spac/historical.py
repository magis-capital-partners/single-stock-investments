"""Historical quote vintages and filing-only simulations' daily input rows."""

from __future__ import annotations

import csv
import random
from bisect import bisect_right
from collections import defaultdict, deque
from datetime import date, datetime, time
from urllib.parse import urlsplit

from .common import ET, calendar, number, parse_timestamp, read_json, session_close
from .model import build_row
from .refresh import snapshot_paths
from .timeline import TICKER_ROLES, issuer_state, sponsor_key

SECURITY_ROLES = {"common", "unit", "right", "warrant", "despac", "despac_warrant"}


class HistoricalTape:
    """Prices keyed by stable issuer, class and observation date."""

    def __init__(self, output, csv_path=None):
        self.series = defaultdict(dict)
        self.observed = {}
        self.sources = set()
        for path in snapshot_paths(output):
            snapshot = read_json(path)
            day = snapshot["date"]
            for row in snapshot["research_rows"]:
                cik = row["spac_id"]
                self.observed[cik, day] = (row["borrow"], row["options"])
                for role in TICKER_ROLES:
                    quote = (row[role] or {}).get("quote")
                    if (
                        quote
                        and quote.get("last_trade_date") == day
                        and quote.get("price") is not None
                    ):
                        kind = (
                            {"common": "despac", "warrant": "despac_warrant"}.get(
                                role, role
                            )
                            if row["status"] == "closed"
                            else role
                        )
                        self._put(cik, kind, day, quote)
        if csv_path:
            self._read_csv(csv_path)
        self.days = {key: sorted(bars) for key, bars in self.series.items()}

    def _put(self, cik, role, day, quote):
        if quote.get("currency", "USD") != "USD" or not quote.get("available_at"):
            return
        available = parse_timestamp(quote["available_at"])
        if available < session_close(day) or available > datetime.combine(
            date.fromisoformat(day), time.max, ET
        ):
            return
        self.series[cik, role][day] = quote
        self.sources.add(urlsplit(quote["source"]).netloc)

    def _read_csv(self, path):
        required = {
            "spac_id",
            "role",
            "ticker",
            "date",
            "price",
            "available_at",
            "source_url",
        }
        with path.open(encoding="utf-8-sig", newline="") as handle:
            rows = csv.DictReader(handle)
            if not required <= set(rows.fieldnames or []):
                raise ValueError(
                    f"{path}: price CSV requires {', '.join(sorted(required))}"
                )
            seen = set()
            for line, row in enumerate(rows, 2):
                cik, role, day = (
                    row["spac_id"].strip().zfill(10),
                    row["role"],
                    row["date"],
                )
                key = (cik, role, day)
                source = urlsplit(row["source_url"])
                price = number(row["price"])
                if (
                    not cik.isdigit()
                    or len(cik) != 10
                    or not row["ticker"]
                    or role not in SECURITY_ROLES
                    or not calendar().is_session(day)
                    or key in seen
                    or source.scheme != "https"
                    or not source.hostname
                    or price is None
                    or price <= 0
                ):
                    raise ValueError(
                        f"{path}:{line}: invalid or duplicate historical price"
                    )
                seen.add(key)
                self._put(
                    cik,
                    role,
                    day,
                    {
                        "sym": row["ticker"],
                        "price": price,
                        "last_trade_date": day,
                        "available_at": row["available_at"],
                        "fetched_at": row["available_at"],
                        "last_volume": number(row.get("volume")),
                        "bid": number(row.get("bid")),
                        "ask": number(row.get("ask")),
                        "currency": "USD",
                        "source": row["source_url"],
                    },
                )

    def quote(self, cik, role, day):
        key = (cik, role)
        dates = self.days.get(key, [])
        i = bisect_right(dates, day)
        if i == 0:
            return None
        bars = self.series[key]
        q = bars[dates[i - 1]]
        last = dates[max(0, i - 90) : i]
        volumes = [
            bars[d]["last_volume"]
            for d in last[-20:]
            if bars[d].get("last_volume") is not None
        ]
        return {
            **q,
            "prev_close": bars[last[-2]]["price"] if len(last) >= 2 else None,
            "avg_vol_20d": sum(volumes) / len(volumes) if volumes else None,
            "bars": [
                {
                    "date": mark,
                    "price": bars[mark]["price"],
                    "volume": bars[mark].get("last_volume"),
                }
                for mark in last
            ],
        }


def first_date(issuer):
    return (
        parse_timestamp(issuer["ipo_filing"]["accepted_at"])
        .astimezone(ET)
        .date()
        .isoformat()
    )


def coverage(census, tape, first_year):
    result = {}
    for item in census["issuers"]:
        if item["vintage"] < first_year or not item["has_right"]:
            continue
        year = str(item["vintage"])
        row = result.setdefault(
            year,
            dict.fromkeys(
                (
                    "rights_spacs",
                    "with_right_prices",
                    "with_matched_prices",
                    "terminated_or_liquidated",
                    "delisted",
                    "failures_without_right_price",
                ),
                0,
            ),
        )
        cik = item["candidate"]["cik"]
        known = first_date(item)
        ended = item["outcome_seed"]["end_date"] if item["outcome_seed"] else None
        dates = {
            d
            for d in tape.days.get((cik, "right"), [])
            if d >= known and (ended is None or d <= ended)
        }
        row["rights_spacs"] += 1
        row["with_right_prices"] += bool(dates)
        row["with_matched_prices"] += any(
            d in dates for d in tape.days.get((cik, "common"), [])
        )
        failed = item["outcome"] in {"terminated", "liquidated"}
        row["terminated_or_liquidated"] += failed
        row["delisted"] += item["delisted"]
        row["failures_without_right_price"] += failed and not dates
    for row in result.values():
        row["price_coverage_pct"] = 100 * row["with_right_prices"] / row["rights_spacs"]
    return result


def daily_rows(census, tape, config):
    cut = parse_timestamp(census["cutoff"])
    end = cut.astimezone(ET).date().isoformat()
    events = defaultdict(list)
    random_dates = {}
    first_year = min(config["backtest_start"])
    sponsors = defaultdict(list)
    grouping = config["sponsor"]
    for outcome in census["outcome_seed"]:
        sponsors[
            sponsor_key(
                outcome["name"],
                outcome["sponsor"],
                grouping,
                spac_id=outcome["spac_id"],
            )
        ].append(outcome)
    for item in census["issuers"]:
        start = first_date(item)
        cik = item["candidate"]["cik"]
        events[start].append(item)
        # The draw uses only issuer identity and the IPO filing date.
        draw = random.Random(f"{cik}:{start}").randrange(1, 64)
        first_session = calendar().date_to_session(start, direction="next")
        random_dates[cik] = (
            calendar().session_offset(first_session, draw).date().isoformat()
        )
    active = {}
    pending = deque(sorted(events))
    first = f"{min(first_year, config['despac_start'])}-01-01"
    for session in calendar().sessions_in_range(first, end):
        day = session.date().isoformat()
        cutoff = calendar().session_close(session).to_pydatetime()
        if cutoff > cut:
            break
        while pending and pending[0] <= day:
            for item in events[pending.popleft()]:
                cik = item["candidate"]["cik"]
                records = sorted(
                    item["records"], key=lambda record: record["source"]["accepted_at"]
                )
                active[cik] = {
                    "item": item,
                    "records": records,
                    "stamps": [record["source"]["accepted_at"] for record in records],
                    "count": -1,
                    "state": None,
                }
        rows = []
        stamp = cutoff.isoformat().replace("+00:00", "Z")
        for cik, entry in active.items():
            item = entry["item"]
            count = bisect_right(entry["stamps"], stamp)
            if count == 0:
                continue
            if count != entry["count"]:
                entry["state"] = issuer_state(
                    item["candidate"], entry["records"][:count], cutoff, item["gaps"]
                )
                entry["count"] = count
            state = {**entry["state"], "day": day}
            state["tickers"] = state["tickers"].copy()
            closed = state["status"] == "closed"
            quotes = {}
            for role in TICKER_ROLES:
                kind = (
                    {"common": "despac", "warrant": "despac_warrant"}.get(role, role)
                    if closed
                    else role
                )
                quotes[role] = quote = tape.quote(cik, kind, day)
                if quote and quote["last_trade_date"] == day:
                    state["tickers"][kind] = quote["sym"]
            if (
                closed
                and quotes["common"]
                and not state["deal"].get("post_close_ticker")
            ):
                state["deal"] = {
                    **state["deal"],
                    "post_close_ticker": quotes["common"]["sym"],
                }
            borrow, options = tape.observed.get((cik, day), (None, None))
            sponsor = state["terms"].get("sponsor")
            group = sponsor_key(state["name"], sponsor, grouping, spac_id=cik)
            seen = sponsors[group] if group else []
            row = build_row(state, quotes, options, borrow, seen, config, stamp)
            row["vintage"] = item["vintage"]
            rows.append(row)
        yield day, stamp, rows, random_dates
