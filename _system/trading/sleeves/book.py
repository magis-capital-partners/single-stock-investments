"""Build the dashboard book payload for one owner."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Mapping

from . import PKG_DIR
from .classify_positions import ETF_0DTE_BUCKETS, RS_BUCKETS, norm_sym
from .config_loader import load_config, operator_config
from .flex_positions import statement_session
from .performance import scorecard
from .store import SleeveStore


def build_book(owner: str, store: SleeveStore, cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    op = operator_config(cfg, owner)
    positions = []
    cash_usd = 0.0
    gross = 0.0
    for pos in store.positions():
        cls = pos.get("classification") or {}
        if cls.get("owner") != owner and cls.get("bucket") != owner:
            continue
        # The classifier already resolved the underlying; for an option the raw
        # symbol is the OCC string, and norm_sym turns "APLZ  261016P00011000"
        # into "APLZ--261016P00011000". That is not a ticker, and notes and ideas
        # key on this field, so a thesis written against APLZ would never match.
        ticker = norm_sym(cls.get("ticker") or pos.get("ticker") or pos.get("symbol") or "")
        qty = float(pos.get("qty") or pos.get("position") or 0)
        mark = float(pos.get("mark") or pos.get("avgCost") or 0)
        mv = float(pos.get("marketValue") or pos.get("market_value") or qty * mark)
        cost = float(pos.get("costUsd") or pos.get("cost_usd") or 0) or abs(qty * float(pos.get("avgCost") or 0))
        reason = cls.get("reason") or "residual"
        if reason == "cash":
            cash_usd += abs(mv)
            continue
        idea = next((i for i in store.ideas(owner) if norm_sym(i.get("ticker") or "") == ticker), {})
        notes = [n for n in store.notes(owner) if norm_sym(n.get("ticker") or "") == ticker]
        years_held = idea.get("holding_period_years")
        entry = float(idea.get("entry_price") or pos.get("avgCost") or 0) or None
        cost = float(idea.get("cost_usd") or 0) or cost or abs(mv)
        positions.append({
            "ticker": ticker,
            "name": pos.get("name") or ticker,
            "currency": pos.get("currency") or "USD",
            "side": "BUY" if qty >= 0 else "SELL",
            "status": idea.get("status") or ("filled" if qty else "idea"),
            "qty": qty,
            "mark": mark,
            "market_value": mv,
            "entry_price": entry,
            "cost_usd": cost,
            "pnl_usd": None if cost is None else mv - cost,
            "cluster": idea.get("cluster") or "idiosyncratic",
            "conviction": idea.get("conviction"),
            "plc_score": idea.get("plc_score"),
            "plc_thesis": idea.get("plc_thesis"),
            "holding_period_years": years_held,
            "classifier_reason": reason,
            # Contract identity travels with the row. secType was never emitted
            # here, so every position reached D1 as "STK" no matter what it was,
            # and the option coordinates had nowhere to go at all. The ingest
            # keys on local_symbol, so an option must carry one.
            "secType": str(pos.get("secType") or pos.get("sec_type") or "STK").upper(),
            "conid": int(pos.get("conId") or pos.get("conid") or 0) or None,
            "local_symbol": pos.get("localSymbol") or pos.get("local_symbol") or ticker,
            "expiry": pos.get("expiry") or None,
            "strike": pos.get("strike"),
            "right": pos.get("right") or pos.get("right_code") or None,
            "multiplier": pos.get("multiplier"),
            "notes": notes,
            "needs_thesis": not notes,
        })
        gross += abs(mv)
    positions.sort(key=lambda row: abs(float(row.get("market_value") or 0)), reverse=True)
    equity = op.get("equity_usd")
    if equity is None:
        equity = gross + cash_usd
    extra = float(op.get("extra_margin_usd") or 0)
    metrics = scorecard(
        owner=owner,
        positions=positions,
        notes=store.notes(owner),
        cashflows=store.cashflows(owner),
        capital_base=float(equity) if owner == "drew" else None,
    )
    ideas = store.ideas(owner)
    excluded = {"etf_ls": 0, "spx_0dte": 0, "index_put_hedge": 0, "ignored": 0}
    excluded.update({bucket: 0 for bucket in sorted(ETF_0DTE_BUCKETS | RS_BUCKETS)})
    for pos in store.positions():
        bucket = (pos.get("classification") or {}).get("bucket")
        if bucket in excluded:
            excluded[bucket] += 1
    if owner == "michael":
        blurb = (
            "Live Magis account after taking out the ls-algo universe and SPX 0DTE. "
            "Blacklist names Michael trades by hand stay here even when they are in that universe."
        )
    else:
        blurb = (
            "Names listed on Drew, plus option overlays written against the ls-algo book. "
            "Does not inherit Michael's book. $100k equity plus $100k extra margin."
        )
    return {
        "owner": owner,
        "display_name": op.get("display_name") or owner,
        # The page prints this beside the positions, so it is the date they are
        # true for, not the day this ran: a late statement published on 12-25
        # used to put "12-25" over 12-23 holdings. Live rows carry no date.
        "as_of": statement_session(store.positions()) or date.today().isoformat(),
        "long_term": True,
        "header": {
            "equity_usd": equity,
            "extra_margin_usd": extra,
            "nav_usd": gross + cash_usd,
            "gross_usd": gross,
            "cash_usd": cash_usd,
            "buying_power_usd": float(equity) + extra - gross,
            "open_names": len(positions),
            "blurb": blurb,
            "excluded": excluded,
        },
        "positions": positions,
        "ideas": ideas,
        "notes": store.notes(owner),
        "fills": store.fills(owner),
        "metrics": metrics,
        "dry_run": bool((cfg.get("execution") or {}).get("dry_run", True)),
        "allow_live": bool((cfg.get("execution") or {}).get("allow_live", False)),
    }


def export_static_books(store: SleeveStore, cfg: Mapping[str, Any] | None = None, *, source: str = "desk_export") -> None:
    """Write dashboard fallback JSON so local Pages preview shows the latest book."""
    dash = PKG_DIR.parents[2] / "dashboard" / "data"
    if not dash.is_dir():
        return
    cfg = cfg or load_config()
    for owner in ("drew", "michael"):
        payload = build_book(owner, store, cfg)
        payload["source"] = source
        path = dash / f"sleeves_{owner}.json"
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
