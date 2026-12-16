"""Use the same completed-session inputs for all names in Darwin.

Calculate missing members outside the portfolio, without changing its breadth,
ranks, enrollments or the shared technical signals payload.
"""
from __future__ import annotations

import time
import urllib.error

from market_sessions import completed_session, is_session, sessions_behind


def prepare(symbols, doc, now, *, model=None, sleep=time.sleep):
    if model is None:
        import build_technical_signals as model
    context = (doc.get("market_context") or {}).get("internal") or {}
    as_of = context.get("as_of")
    if (doc.get("model_version") != model.MODEL_VERSION or not as_of or not is_session(as_of)
            or sessions_behind(as_of, completed_session(now)) not in {0, 1}):
        raise ValueError("No recent completed-session technical model")
    rows = doc.get("by_ticker") or {}
    valid, extra = {}, {}
    for sym in symbols:
        row = rows.get(sym) or rows.get(sym.replace(".", "-")) or {}
        if (row.get("as_of") == as_of and not row.get("fetch_status")
                and row.get("model_version") == model.MODEL_VERSION and row.get("benchmark") == "SPY"):
            valid[sym] = row
    missing = sorted(set(symbols) - set(valid))
    info = {"as_of": as_of, "model": model.MODEL_VERSION, "additional": []}
    if not missing or len(missing) > 20:
        return valid, info

    def history(symbol):
        quotes, source = model.fetch_yahoo_history(symbol, require_us=True)
        dated = [q for q in quotes if q["date"] <= as_of]
        dates = [q["date"] for q in dated]
        if len(dated) < 252 or dates != sorted(set(dates)) or dates[-1] != as_of:
            raise ValueError("Missing technical history")
        return dated, source

    try:
        benchmark, _ = history("SPY")
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return valid, info
    deadline = time.monotonic() + 90
    for sym in missing:
        if time.monotonic() >= deadline:
            break
        try:
            sleep(0.8)
            prices, source = history(sym.replace(".", "-"))
            snap = model.calculate_snapshot(sym, prices, benchmark_rows=benchmark, benchmark="SPY", source=source)
            if snap.get("as_of") == as_of and snap.get("model_version") == model.MODEL_VERSION:
                extra[sym] = snap
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 429):
                break
        except (OSError, ValueError, KeyError, TypeError, IndexError, ArithmeticError):
            continue

    # Risk uses own history and the market panic score only. Cross-sectional
    # estimates such as rebound must never be inferred from this subset.
    panic = model._finite((context.get("scores") or {}).get("panic"))
    config = model._load_model_config()
    if panic is not None and config and context.get("state") in model.STATE_CODES:
        for symbol, snap in extra.items():
            inputs = snap.get("_model_inputs") or {}
            risk = model.calibrated_risk(inputs, panic, config)
            if risk is not None:
                snap["outlook"] = {"risk": risk}
                valid[symbol] = snap
                info["additional"].append(symbol)
    return valid, info
