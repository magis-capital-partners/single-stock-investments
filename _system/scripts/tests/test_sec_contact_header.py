"""Requests to the SEC carry a neutral contact, never the firm or a person."""
import re
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import sec_client

EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)*)")
# Names that cannot belong to anyone (RFC 2606 and RFC 6762), plus bare host names.
RESERVED = re.compile(r"(^|\.)(invalid|example|local|example\.(com|org|net))$|^[\w-]+$")
# Frozen short-selling studies record this file's SHA-256, so its header changes only with a new freeze.
FROZEN = {"build_short_quant_screen.py"}


@pytest.mark.parametrize("value", [None, "", "  ", "Someone contact@example.com"])
def test_default_contact_is_neutral(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    else:
        monkeypatch.setenv("SEC_USER_AGENT", value)
    agent = sec_client.sec_user_agent()
    assert "magis" not in agent.lower()
    assert RESERVED.search(EMAIL.search(agent)[1])


def test_a_configured_contact_is_used(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "Research desk filings@desk.test")
    assert sec_client.sec_user_agent() == "Research desk filings@desk.test"


def test_no_script_that_calls_the_sec_hard_codes_a_real_address():
    found = []
    for path in SCRIPTS.rglob("*.py"):
        if path.name.startswith("test_") or path.name in FROZEN:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "sec.gov" not in text:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if re.search(r"agent|\bUA\b|_UA\b|contact", line, re.I):
                found += [f"{path.name}:{number}" for host in EMAIL.findall(line) if not RESERVED.search(host)]
    assert found == []
