"""Public daily restrictions and optional cached RTH context. No broker requests."""
from pathlib import Path
import json

from _system.trading.rs_paper_executor.policy import Calendar
from _system.trading.rs_paper_executor.rule201 import opening_reference
from _system.trading.rs_paper_executor.safety import SafetyError, timestamp
from . import sources
from .store import atomic_write


def _path(config, day):
    return Path(config["evidence"]).with_name("shorthalts" + day.replace("-", "") + ".txt")


def preopen(config, now, fetch=sources.https_get):
    day = sources.eastern_day(now)
    session = Calendar().for_day(day)
    if not session:
        return {"day": day, "status": "closed"}
    path = _path(config, day)
    # A previous valid file remains available through any subsequent outage.
    if path.exists():
        cached = read_preopen(config, now)
        if cached:
            return {"day": day, "status": "cached", "sha256": cached["source_sha256"]}
    data, observed = fetch(sources.shorthalts_url(day), user_agent=config["user_agent"])
    listing = sources.parse_shorthalts(data.decode("utf-8-sig"), day, observed)
    atomic_write(path, data)
    return {"day": day, "status": "saved", "as_of": listing["as_of"],
            "sha256": listing["source_sha256"], "symbols": len(listing["symbols"])}


def read_preopen(config, now, *, prior_calendar=None):
    today = day = sources.eastern_day(now)
    if prior_calendar is not None:
        previous = [row["day"] for row in prior_calendar.rows if row["day"] < today]
        if not previous or not prior_calendar.for_day(today):
            return None
        day = previous[-1]
    try:
        with _path(config, day).open("rb") as handle:
            data = handle.read(5_000_001)
        if len(data) <= 5_000_000:
            return sources.parse_shorthalts(data.decode("utf-8-sig"), day, now,
                                            carry_to=today if day != today else None)
    except (OSError, ValueError):
        pass
    return None


def cached_references(config, calendar, now, identities):
    """Optional operator-exported prices. Missing history leaves status unknown."""
    path = config["eligibility"].get("rule201_prices_file")
    if not path:
        return {}
    day = sources.eastern_day(now)
    prior = [row for row in calendar.rows if row["day"] < day][-2:]
    if len(prior) != 2 or not calendar.for_day(day):
        return {}
    previous, last = prior
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(200_001)
        if len(raw) > 200_000:
            return {}
        data = json.loads(raw)
        if (data.get("schema") != "rs_rule201_prices.v1" or data.get("trading_day") != day
                or data.get("prior_day") != last["day"] or data.get("previous_day") != previous["day"]
                or not timestamp(last["close"]) <= timestamp(data.get("observed_at")) <= timestamp(now)
                or timestamp(data["observed_at"]) >= timestamp(calendar.for_day(day)["open"])):
            return {}
    except (OSError, TypeError, ValueError, AttributeError):
        return {}
    result = {}
    for ticker, identity in identities.items():
        try:
            row = data["symbols"][ticker]
            terms = (identity.get("proof") or {}).get("sec_terms") or {}
            if (identity.get("verified") is not True or terms.get("trading_date") != day
                    or row.get("conid") != identity["conid"] or row.get("ratio") != identity["ratio"]
                    or row.get("source") != "ibkr_rth" or row.get("official_closes_verified") is not True):
                continue
            ref = opening_reference(row["previous_close"], row["prior_low"], row["prior_close"], row["ratio"])
            result[str(identity["conid"])] = {**ref, "ticker": ticker, "trading_day": day,
                                             "observed_at": data["observed_at"]}
        except (KeyError, AttributeError, TypeError, SafetyError):
            continue
    return result
