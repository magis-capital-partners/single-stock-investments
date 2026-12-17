"""Prove that a saved broker position receipt closes this exact owned ticket."""

from .safety import timestamp


def matches(
    proof, *, signal_id, conid, last_ref, last_activity, recorded_at, as_of=None
):
    try:
        recorded = timestamp(recorded_at)
        return (
            proof.get("signal_id") == signal_id
            and proof.get("conid") == conid
            and proof.get("last_order_ref") == last_ref
            and type(proof.get("broker_shares")) is int
            and proof["broker_shares"] == 0
            and last_activity <= timestamp(proof["position_at"]) <= recorded
            and (as_of is None or recorded <= as_of)
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
