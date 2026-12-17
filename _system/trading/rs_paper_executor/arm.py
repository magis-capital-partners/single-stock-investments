"""Live transmission arm. A validated live endpoint alone runs in shadow.

Shadow means: every gate, quote, borrow, claim check and the exact-stock WhatIf
run against the real account, and the would-be entry is journalled as an event,
but no SELL is transmitted. Covers of positions the journal already holds are
never shadowed: an exit must always be possible.

The arm is an owner-written JSON file bound to the account, client ID and the
policy hash, with an expiry. Any policy change disarms it.
"""

from __future__ import annotations

import json
from pathlib import Path

from .policy import FIVE_RULES
from .safety import timestamp

SCHEMA = "rs_live_arm.v1"
FIVE_SCHEMA = "rs_live_arm.v3"
AUTOMATIC_SCHEMA = "rs_live_arm.v2"
AUTOMATIC_GATEWAY_RULES = "ny4_rs_client60_automatic.v1"


def arm_mode(path, endpoint, policy, now, *, required_through=None):
    """Return the authorized launch mode and its status."""
    if not endpoint.live:
        return "paper", "paper"
    if not path:
        return None, "no arm file configured"
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        schema = data.get("schema")
        five = getattr(policy, "split_five", False)
        if five:
            policy.validate()
            if policy.price_unknown_ssr and data.get("consolidated_nbbo") is not True:
                return None, "owner confirmation of consolidated live US equity quotes required"
            if (schema != FIVE_SCHEMA or data.get("overnight") is not True
                    or data.get("hold_sessions") != 5 or data.get("entry") != "split_open"
                    or data.get("routine_price_stop") is not False or endpoint.client_id != 60):
                return None, "five-session owner authorization required"
        if schema == SCHEMA:
            mode = "supervised"
        elif schema == (FIVE_SCHEMA if five else AUTOMATIC_SCHEMA) and data.get("launch_mode") == "automatic":
            mode = "automatic"
            if data.get("gateway_rules") != (FIVE_RULES if five else AUTOMATIC_GATEWAY_RULES):
                return None, "automatic arm Gateway authorization mismatch"
            if (
                data.get("target_notional") != policy.target_notional
                or data.get("max_name_notional") != policy.max_name_notional
                or data.get("max_gross_notional") != policy.max_gross_notional
                or type(data.get("max_names")) is not int or data["max_names"] != policy.max_names
            ):
                return None, "automatic arm sizing limits mismatch"
        else:
            return None, "arm schema or launch mode mismatch"
        checks = (
            (data.get("account") == endpoint.account, "arm account mismatch"),
            (data.get("client_id") == endpoint.client_id, "arm client mismatch"),
            (data.get("policy_hash") == policy.digest, "arm policy hash mismatch"),
            (bool(str(data.get("armed_by") or "").strip()), "arm has no owner"),
        )
        for ok, reason in checks:
            if not ok:
                return None, reason
        if timestamp(data.get("valid_until")) <= timestamp(now):
            return None, "arm expired"
        if required_through is not None and timestamp(data["valid_until"]) <= timestamp(required_through):
            return None, "owner arm must remain valid through fifth close"
    except FileNotFoundError:
        return None, "arm file absent"
    except (OSError, AttributeError, TypeError, ValueError) as exc:
        return None, "arm unreadable: " + type(exc).__name__
    return mode, "armed"


def arm_state(path, endpoint, policy, now, *, required_mode=None, required_through=None):
    """Return (armed, reason) for a specific launch or for reporting."""
    mode, reason = arm_mode(path, endpoint, policy, now, required_through=required_through)
    if mode is not None and required_mode is not None and mode != required_mode:
        return False, f"{required_mode} launch requires a matching arm"
    return mode is not None, reason
