"""Paper position lifecycle and append-only journal projection."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta

from .common import atomic_bytes, session_offset
from .ledger import borrowed, close_mark, decide, digest_id, right_half_spread, slippage
from .model import relevant_price


def position_pnl(record, reason, common, right, put, exit_day, config):
    data = record["inputs"]
    positions = record["entry"]["legs"]
    days = max(
        0,
        (
            date.fromisoformat(exit_day) - date.fromisoformat(record["entry"]["date"])
        ).days,
    )
    commissions = config["costs"]["commission_per_share"]
    if record["strategy"] == "S1":
        shares = positions[1]["qty"]
        rights = positions[0]["qty"]
        gross = (data["S"] - (common or 0)) * shares + (
            (right or 0) - data["R"]
        ) * rights
        # Delivered shares cover the paper short after conversion.
        if reason == "closed":
            gross = data["S"] * shares - data["R"] * rights
        fees = borrowed(shares, data["S"], data["fee_pct"], days)
        friction = rights * (right_half_spread(data, config) + commissions)
        friction += shares * (
            slippage(data["common_avg_vol_20d"], config) + commissions
        )
        if reason != "closed":
            friction += shares * (
                slippage(data["common_avg_vol_20d"], config) + commissions
            )
        if reason == "recall":
            friction += rights * (right_half_spread(data, config) + commissions)
        delivery_risk = config["costs"]["delivery_recall_loss_per_share"] * shares
    elif record["strategy"] == "S2":
        rights = positions[0]["qty"]
        gross = (right - data["R"]) * rights
        fees = delivery_risk = 0
        friction = rights * (right_half_spread(data, config) + commissions)
        if reason == "time_stop":
            friction *= 2
    elif data.get("put"):
        gross = (put - record["entry"]["prices"]["put"]) * 100
        fees = delivery_risk = 0
        # Entry ask and exit bid already include the options spread.
        friction = 0
    else:
        gross = data["S"] - common
        fees = borrowed(1, data["S"], data["fee_pct"], days)
        delivery_risk = config["costs"]["delivery_recall_loss_per_share"]
        friction = 2 * (slippage(data["common_avg_vol_20d"], config) + commissions)
    total = fees + friction + delivery_risk
    return {
        "gross": gross,
        "costs": total,
        "net": gross - total,
        "borrow": fees,
        "friction": friction,
        "delivery_recall_scenario": delivery_risk,
        "days_held": days,
    }


def close_position(record, row, day, config, *, source_timestamp):
    strategy, data = record["strategy"], record["inputs"]
    current = row["deal"]
    deal = next(
        (deal for deal in row["deals"] if deal.get("deal_id") == data.get("deal_id")),
        current,
    )
    cq, rq = row["common"]["quote"], (row["right"] or {}).get("quote")
    reason = exit_day = common = right = put_price = None
    flags = []
    recalled = (row.get("borrow") or {}).get("recalled")
    if strategy in {"S1", "S2"}:
        closed_on = deal.get("closed_date")
        ended = deal.get("outcome")
        if closed_on and closed_on <= day:
            reason, exit_day = "closed", closed_on
            if strategy == "S2":
                first_post_close = session_offset(closed_on, 1)
                prices = [
                    bar
                    for bar in (cq or {}).get("bars", [])
                    if bar["date"] >= first_post_close and bar.get("price")
                ]
                if prices:
                    first = min(prices, key=lambda bar: bar["date"])
                    common, exit_day = first["price"], first["date"]
                else:
                    common, exit_day = close_mark(cq, first_post_close)
                if common is None:
                    return None
                right = common * data["right_fraction"]
        elif ended in {"terminated", "liquidated"}:
            recognized = deal.get("terminated_date") or deal.get("liquidation_date")
            if recognized and recognized <= day:
                reason, exit_day, right = ended, recognized, 0.0
                if strategy == "S1":
                    common = row.get("trust_per_share") or data["T"]
                    if common is None:
                        return None
                    flags.append("trust_cover_model")
        elif strategy == "S1" and recalled:
            common, exit_day = close_mark(cq, day)
            right, _ = close_mark(rq, day)
            if common is not None and right is not None:
                reason = "recall"
        elif strategy == "S2":
            deadline = row["deadline"]["date"] or data.get("deadline")
            if (
                deadline
                and day
                >= (
                    date.fromisoformat(deadline)
                    + timedelta(days=config["s2_time_stop_days"])
                ).isoformat()
            ):
                right = relevant_price(rq)
                if right is not None:
                    reason, exit_day = "time_stop", day
                    flags.append("unresolved")
    else:
        planned = data["planned_exit"]
        common, mark_day = close_mark(cq, day)
        if common is None:
            return None
        if common >= record["entry"]["prices"]["common"] * (1 + config["s5_stop_loss"]):
            reason = "stopped"
        elif recalled and not data.get("put"):
            reason = "recall"
        elif day >= planned:
            reason = (
                "lockup" if current.get("lockup_expiry") == planned else "time_stop"
            )
        if reason:
            exit_day = mark_day
            if contract := data.get("put"):
                chain = row.get("options", {}).get("chain", [])
                mark = next(
                    (
                        item
                        for item in chain
                        if item["side"] == "put"
                        and item["expiry"] == contract["expiry"]
                        and item["strike"] == contract["strike"]
                        and item.get("bid") is not None
                    ),
                    None,
                )
                if day >= contract["expiry"]:
                    # A later stock quote cannot be substituted for expiry settlement.
                    expiry_session = session_offset(contract["expiry"], 0)
                    settlement = next(
                        (
                            bar["price"]
                            for bar in (cq or {}).get("bars", [])
                            if bar["date"] == expiry_session
                            and bar.get("price") is not None
                        ),
                        None,
                    )
                    if settlement is None:
                        return None
                    put_price = max(0, contract["strike"] - settlement)
                    exit_day = expiry_session
                elif mark is not None:
                    put_price = mark["bid"]
                else:
                    return None
    if not reason:
        return None
    exit_day = max(exit_day, record["entry"]["date"])
    sources = {
        source["source_url"]: source
        for source in record["sources"] + row["filing_evidence"]
    }
    return {
        **record,
        "record_id": digest_id(record["signal_id"], "exit"),
        "as_of": day,
        "created_at": source_timestamp,
        "exit": {
            "date": exit_day,
            "reason": reason,
            "prices": {"right": right, "common": common, "put": put_price},
            "flags": flags,
        },
        "pnl": position_pnl(record, reason, common, right, put_price, exit_day, config),
        "status": "closed",
        "sources": list(sources.values()),
    }


class PaperBook:
    def __init__(self, records=(), *, collapse_passes=False):
        self.latest = {}
        self.seen = set()
        self.positions = {}
        self.collapse_passes = collapse_passes
        self.last_pass = {}
        self.entered = set()
        for record in records:
            self.add(record)

    def add(self, record):
        self.seen.add(record["record_id"])
        self.latest[record["signal_id"]] = record
        key = (
            record["spac_id"],
            record["strategy"],
            record["baseline"],
            record["position_key"],
        )
        if record["status"] == "open":
            self.positions[record["signal_id"]] = record
            self.entered.add(key)
        elif record["entry"]:
            self.positions.pop(record["signal_id"], None)
            self.entered.add(key)

    def day(
        self,
        rows,
        day,
        stamp,
        config,
        *,
        assumed_fee=None,
        baselines=(),
        random_dates=None,
        selectors=("S1", "S2", "S5"),
    ):
        emitted = []
        by_cik = {row["spac_id"]: row for row in rows}
        for record in list(self.positions.values()):
            row = by_cik.get(record["spac_id"])
            if row and (
                exit_record := close_position(
                    record, row, day, config, source_timestamp=stamp
                )
            ):
                emitted.append(exit_record)
                self.add(exit_record)
        exposure = defaultdict(float)
        for record in self.positions.values():
            exposure[(record["strategy"], record["baseline"])] += (
                record["inputs"]["notional"] or 0
            )
        for row in sorted(rows, key=lambda item: item["spac_id"]):
            eligible_baselines = [
                b
                for b in baselines
                if b != "random_entry"
                or (random_dates or {}).get(row["spac_id"]) == day
            ]
            per_row = [
                decide(row, day, config, strategy, assumed_fee=assumed_fee)
                for strategy in selectors
                if strategy in {"S1", "S2"}
            ]
            per_row.extend(
                decide(row, day, config, "S2", baseline=baseline)
                for baseline in eligible_baselines
            )
            if "S5" in selectors:
                per_row.extend(
                    decide(
                        row, day, config, "S5", horizon=horizon, assumed_fee=assumed_fee
                    )
                    for horizon in config["s5_horizons"]
                )
            for record in filter(None, per_row):
                key = (
                    record["spac_id"],
                    record["strategy"],
                    record["baseline"],
                    record["position_key"],
                )
                if record["record_id"] in self.seen or key in self.entered:
                    continue
                data = record["inputs"]
                if record["status"] == "open":
                    group = (record["strategy"], record["baseline"])
                    notional = data["notional"] or 0
                    open_same = any(
                        position["spac_id"] == record["spac_id"]
                        and (position["strategy"], position["baseline"]) == group
                        for position in self.positions.values()
                    )
                    if (
                        data["total_cap"] is not None
                        and exposure[group] + notional > data["total_cap"]
                    ):
                        record.update(
                            decision="pass",
                            entry=None,
                            status="closed",
                            pass_reasons=["total_cap"],
                        )
                    elif record["strategy"] in {"S1", "S2"} and open_same:
                        record.update(
                            decision="pass",
                            entry=None,
                            status="closed",
                            pass_reasons=["existing_paper_position"],
                        )
                    else:
                        exposure[group] += notional
                if self.collapse_passes and record["decision"] != "paper_enter":
                    signature = (record["decision"], tuple(record["pass_reasons"]))
                    if self.last_pass.get(key) == signature:
                        continue
                    self.last_pass[key] = signature
                record["created_at"] = stamp
                emitted.append(record)
                self.add(record)
        return emitted


def journal(path):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return b"", []
    if raw and not raw.endswith(b"\n"):
        raise ValueError(f"{path}: incomplete paper journal line")
    try:
        records = [json.loads(line) for line in raw.splitlines()]
    except ValueError as exc:
        raise ValueError(f"{path}: invalid paper journal") from exc
    return raw, records


def append_journal(path, raw, records):
    if records or not path.exists():
        # Keep previous bytes exactly. Replacing only the complete projection
        # makes a failed write retryable without a torn JSONL tail.
        new = b"".join(
            (
                json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False)
                + "\n"
            ).encode("utf-8")
            for row in records
        )
        atomic_bytes(path, raw + new)
