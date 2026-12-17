"""Wire format and live age limit for the verified Box R operations report."""

import zlib

from .safety import SafetyError

OPERATIONS_FRESH_SECONDS = 240
MAX_OPERATIONS_BYTES = 16_000_000


def decode_operations(payload):
    """Return the original JSON bytes used to compute the publication receipt."""
    if len(payload) > MAX_OPERATIONS_BYTES:
        raise SafetyError("operations object exceeds the input limit")
    if not payload.startswith(b"\x1f\x8b"):
        return payload

    decoder = zlib.decompressobj(zlib.MAX_WBITS | 16)
    try:
        decoded = decoder.decompress(payload, MAX_OPERATIONS_BYTES + 1)
    except zlib.error as exc:
        raise SafetyError("invalid compressed operations object") from exc
    if len(decoded) > MAX_OPERATIONS_BYTES:
        raise SafetyError("operations object exceeds the input limit")
    if not decoder.eof or decoder.unused_data:
        raise SafetyError("invalid compressed operations object")
    return decoded
