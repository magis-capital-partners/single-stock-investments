"""Prospective 2% borrow-budget comparison on the ordinary paper strategy's entries."""
from collections import Counter
from contextlib import closing
from datetime import date
from decimal import Decimal, ROUND_CEILING
import json
from pathlib import Path
import sqlite3

from .safety import SafetyError

VERSION = "rs_paper_projected_borrow_2pct.v1"
BUDGET = Decimal("0.02")


def _settlement(calendar, trade_day):
    """T+1 US equity settlement, using scheduled sessions and bank holidays."""
    for session in calendar.rows:
        if session["day"] <= trade_day:
            continue
        day = date.fromisoformat(session["day"])
        # US equities trade on these bank holidays. A Saturday Veterans Day
        # leaves Friday settlement open. A Sunday is observed on Monday.
        if day.month == 10 and day.weekday() == 0 and 8 <= day.day <= 14:
            continue
        if day.month == 11 and (day.day == 11 or (day.day == 12 and day.weekday() == 0)):
            continue
        return day
    return None


def project(calendar, now, planned_exit_at, shares, bid, apr, rate_at):
    price = Decimal(str(bid))
    collateral = (price * Decimal("1.02")).to_integral_value(rounding=ROUND_CEILING)
    proceeds = shares * price
    decision = {
        "version": VERSION, "at": now, "shares": shares, "bid": bid, "apr": apr,
        "borrow_quote_at": rate_at, "planned_exit_at": planned_exit_at,
        "collateral_per_share": int(collateral), "projected_proceeds": float(proceeds),
        "budget_fraction": float(BUDGET), "budget_dollars": float(BUDGET * proceeds),
    }
    entry_session = calendar.session(now)
    exit_session = calendar.session(planned_exit_at)
    start = _settlement(calendar, entry_session["day"]) if entry_session else None
    end = _settlement(calendar, exit_session["day"]) if exit_session else None
    decision.update(entry_settlement=start and start.isoformat(),
                    projected_loan_return=end and end.isoformat())
    if start is None or end is None:
        return {**decision, "decision": "unknown", "reason": "settlement_calendar_coverage"}
    days = max(1, (end - start).days)
    annual_cost_days = shares * collateral * Decimal(str(apr)) * days
    cost = annual_cost_days / 360
    return {**decision, "calendar_days": days, "projected_borrow": float(cost),
            "projected_fraction": float(cost / proceeds),
            "decision": "would_skip" if annual_cost_days > 360 * BUDGET * proceeds else "would_take"}


def report(path):
    """Compare identical paper opportunities using fills in a single journal snapshot."""
    if not Path(path).is_file():
        raise SafetyError("paper journal not found")
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        meta = {r["key"]: json.loads(r["value"]) for r in db.execute(
            "SELECT key,value FROM meta WHERE key IN ('endpoint','order_prefix')")}
        if meta.get("order_prefix") != "RSPAPER|" or not str(
                (meta.get("endpoint") or {}).get("account", "")).startswith("DU"):
            raise SafetyError("borrow-budget report requires an identified paper journal")
        fills = {r["signal_id"]: r for r in db.execute("""
            SELECT o.signal_id,
              SUM(CASE WHEN o.side='SELL' THEN f.shares ELSE 0 END) AS sold,
              SUM(CASE WHEN o.side='BUY' THEN f.shares ELSE 0 END) AS covered,
              SUM((CASE WHEN o.side='SELL' THEN 1 ELSE -1 END)*f.shares*f.price) AS cash,
              SUM(f.commission) AS fees
            FROM fills f JOIN orders o ON o.ref=f.ref GROUP BY o.signal_id""")}
        counts = Counter(dict.fromkeys(("would_take", "would_skip", "unknown", "unclassified",
                                        "synthetic_excluded"), 0))
        rows = []
        for order in db.execute("SELECT ref,signal_id,state,payload FROM orders WHERE side='SELL' ORDER BY rowid"):
            signal = json.loads(order["payload"])["signal"]
            if signal.get("synthetic_control") or any(str(signal.get(k, "")).startswith("synthetic-control:")
                                                      for k in ("id", "action_id")):
                counts["synthetic_excluded"] += 1
                continue
            decision = signal.get("borrow_budget_shadow") or {}
            if decision.get("version") != VERSION:
                counts["unclassified"] += 1
                continue
            state = decision["decision"]
            counts[state] += 1
            f = fills.get(order["signal_id"])
            sold, covered = (f["sold"], f["covered"]) if f else (0, 0)
            closed = sold > 0 and sold == covered and order["state"] in ("filled", "cancelled", "rejected")
            projected_on_fills = (sold * decision["projected_borrow"] / decision["shares"]
                                  if state != "unknown" else None)
            rows.append({"ref": order["ref"], "signal_id": order["signal_id"], "ticker": signal["ticker"],
                         "order_state": order["state"], "sold": sold, "covered": covered, "closed": closed,
                         "closed_pnl_after_recorded_commissions_before_borrow":
                             round(f["cash"] - f["fees"], 2) if closed else None,
                         "closed_pnl_less_projected_borrow":
                             round(f["cash"] - f["fees"] - projected_on_fills, 2)
                             if closed and projected_on_fills is not None else None,
                         "projection": decision})

    def summary(entries):
        closed = [r for r in entries if r["closed"]]
        return {"entry_intents": len(entries), "filled_entries": sum(r["sold"] > 0 for r in entries),
                "open_positions": sum(r["sold"] > r["covered"] for r in entries), "closed_trades": len(closed),
                "closed_pnl_after_recorded_commissions_before_borrow":
                    round(sum(r["closed_pnl_after_recorded_commissions_before_borrow"] for r in closed), 2),
                "closed_pnl_less_projected_borrow":
                    round(sum(r["closed_pnl_less_projected_borrow"] for r in closed), 2)}

    comparable = [r for r in rows if r["projection"]["decision"] in ("would_take", "would_skip")]
    return {"version": VERSION, "decision_counts": dict(counts), "paper_on_scored_entries": summary(comparable),
            "shadow_on_same_entries": summary([r for r in comparable if r["projection"]["decision"] == "would_take"]),
            "entries": rows}
