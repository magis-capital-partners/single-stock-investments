from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from _system.trading.ib_gateway_registry import (
    EXPECTED_REGISTRY_HASH,
    EXPECTED_REGISTRY_VERSION,
    REGISTRY_PATH,
    SSI_HUB_BRIDGE_ROLE,
    SSI_LEGACY_DREW_ROLE,
    SSI_LEGACY_MICHAEL_ROLE,
    SSI_LEGACY_SYNC_ROLE,
    RegistryError,
    allocation_index,
    assert_ssi_client_id,
    canonical_hash,
    load_registry,
    ssi_client_id_for_role,
    validated_hub_bridge_client_id,
    validated_legacy_sleeve_client_id,
)


def _raw_registry() -> dict:
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def _write_registry(tmp_path: Path, raw: dict, *, refresh_hash: bool = True) -> Path:
    payload = deepcopy(raw)
    if refresh_hash:
        payload["registry_hash"] = canonical_hash(payload)
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def test_embedded_registry_version_hash_and_host_facts_are_pinned():
    raw, digest = load_registry()
    assert raw["registry_version"] == EXPECTED_REGISTRY_VERSION
    assert digest == EXPECTED_REGISTRY_HASH
    assert raw["gateway"]["live_port"] == 7496
    assert raw["gateway"]["host_vcpu"] == 2
    client_zero = allocation_index(raw)[0]
    assert client_zero.system == "ls-algo"
    assert client_zero.access == "none"
    assert client_zero.status == "disabled_reserved"
    assert "auto-bind" in client_zero.role
    client_eighty_three = allocation_index(raw)[83]
    assert client_eighty_three.system == "ls-algo"
    assert client_eighty_three.access == "read_only"
    assert "interlock" in client_eighty_three.role
    etf_spy = allocation_index(raw)[50]
    assert etf_spy.system == "etf-0dte"
    assert etf_spy.access == "transmit"
    assert allocation_index(raw)[51].system == "etf-0dte"
    assert allocation_index(raw)[52].system == "etf-0dte"
    assert allocation_index(raw)[130].system == "etf-0dte"
    assert allocation_index(raw)[131].system == "etf-0dte"
    assert allocation_index(raw)[132].system == "etf-0dte"
    for client_id, product in ((53, "NVDA"), (54, "AMZN"), (133, "NVDA"), (134, "AMZN")):
        allocation = allocation_index(raw)[client_id]
        assert (allocation.system, allocation.access) == ("etf-0dte", "transmit"), client_id
        assert raw["systems"]["etf-0dte"]["clients"][str(client_id)]["role"].startswith(f"{product} ")
    assert raw["systems"]["etf-0dte"]["order_ref_prefixes"] == [
        "SPY0DTE|", "QQQ0DTE|", "TSLA0DTE|", "NVDA0DTE|", "AMZN0DTE|",
    ]
    rs_executor, rs_watchdog = allocation_index(raw)[60], allocation_index(raw)[140]
    assert (rs_executor.system, rs_executor.access, rs_executor.status) == (
        "reverse-split", "transmit", "active")
    assert (rs_watchdog.system, rs_watchdog.status) == ("reverse-split", "reserved")
    assert not rs_watchdog.connectable
    assert raw["systems"]["reverse-split"]["order_ref_prefixes"] == ["RSLIVE|"]


def test_duplicate_allocation_fails_even_with_a_recomputed_hash(tmp_path):
    raw = _raw_registry()
    raw["systems"]["ls-algo"]["clients"]["91"] = {
        "role": "collision",
        "access": "transmit",
        "status": "active",
    }
    path = _write_registry(tmp_path, raw)
    with pytest.raises(RegistryError, match="belongs to both"):
        load_registry(path, expected_hash=None)


def test_bad_self_hash_fails(tmp_path):
    raw = _raw_registry()
    raw["gateway"]["host_vcpu"] = 99
    path = _write_registry(tmp_path, raw, refresh_hash=False)
    with pytest.raises(RegistryError, match="registry_hash mismatch"):
        load_registry(path, expected_hash=None)


def test_embedded_hash_pin_rejects_a_self_consistent_local_fork(tmp_path):
    raw = _raw_registry()
    raw["gateway"]["host_vcpu"] = 99
    path = _write_registry(tmp_path, raw)
    with pytest.raises(RegistryError, match="embedded registry hash mismatch"):
        load_registry(path, expected_hash=EXPECTED_REGISTRY_HASH)


@pytest.mark.parametrize("client_id", [0, 17, 50, 51, 52, 53, 54, 77, 90, 130, 132, 133, 134, 198, 100])
def test_foreign_ids_fail_ssi_validation(client_id):
    with pytest.raises(RegistryError, match="belongs to"):
        assert_ssi_client_id(client_id, SSI_HUB_BRIDGE_ROLE, readonly=False)


@pytest.mark.parametrize("client_id", [92, 197, 207, 551, 241, 1041])
def test_retired_ids_fail_ssi_validation(client_id):
    with pytest.raises(RegistryError, match="retired"):
        assert_ssi_client_id(client_id, SSI_HUB_BRIDGE_ROLE, readonly=False)


@pytest.mark.parametrize(
    ("client_id", "role", "status"),
    [
        (81, "retired portfolio collector", "disabled_reserved"),
        (82, "future master observer", "reserved"),
    ],
)
def test_disabled_and_reserved_ssi_ids_refuse_connection(client_id, role, status):
    with pytest.raises(RegistryError, match=status):
        assert_ssi_client_id(client_id, role, readonly=True)


def test_hub_bridge_is_exactly_client_91():
    assert ssi_client_id_for_role(SSI_HUB_BRIDGE_ROLE) == 91
    assert assert_ssi_client_id(
        91, SSI_HUB_BRIDGE_ROLE, readonly=False
    ).access == "transmit"
    with pytest.raises(RegistryError, match="not 'portfolio hub order bridge'"):
        assert_ssi_client_id(71, SSI_HUB_BRIDGE_ROLE, readonly=False)


def test_legacy_sleeve_ids_remain_role_specific():
    assert ssi_client_id_for_role(SSI_LEGACY_DREW_ROLE) == 71
    assert ssi_client_id_for_role(SSI_LEGACY_MICHAEL_ROLE) == 72
    assert ssi_client_id_for_role(SSI_LEGACY_SYNC_ROLE) == 73
    assert_ssi_client_id(71, SSI_LEGACY_DREW_ROLE, readonly=False)
    assert_ssi_client_id(72, SSI_LEGACY_MICHAEL_ROLE, readonly=False)
    assert_ssi_client_id(73, SSI_LEGACY_SYNC_ROLE, readonly=True)
    with pytest.raises(RegistryError, match="readonly=True"):
        assert_ssi_client_id(73, SSI_LEGACY_SYNC_ROLE, readonly=False)


def test_socket_validators_return_frozen_ids_and_reject_cross_role_use():
    assert validated_hub_bridge_client_id(91) == 91
    assert validated_legacy_sleeve_client_id(
        71, role=SSI_LEGACY_DREW_ROLE, readonly=False
    ) == 71
    with pytest.raises(RegistryError, match="not an approved legacy sleeve"):
        validated_legacy_sleeve_client_id(
            91, role=SSI_HUB_BRIDGE_ROLE, readonly=False
        )
    with pytest.raises(RegistryError, match="not 'legacy Drew sleeve'"):
        validated_legacy_sleeve_client_id(
            72, role=SSI_LEGACY_DREW_ROLE, readonly=False
        )


def test_2026_11_30_etf_morning_unwind_ids_belong_to_etf_0dte():
    """150-154: one transmit id per deliverable product's morning share unwind."""
    raw, _ = load_registry()
    index = allocation_index(raw)
    for client_id, product in ((150, "SPY"), (151, "QQQ"), (152, "TSLA"), (153, "NVDA"), (154, "AMZN")):
        allocation = index[client_id]
        assert (allocation.system, allocation.access, allocation.status) == (
            "etf-0dte", "transmit", "active"), client_id
        role = raw["systems"]["etf-0dte"]["clients"][str(client_id)]["role"]
        assert role.startswith(f"{product} ") and "unwind" in role, role
        with pytest.raises(RegistryError, match="belongs to"):
            assert_ssi_client_id(client_id, SSI_HUB_BRIDGE_ROLE, readonly=False)


def test_2026_11_30_ls_algo_pool_shrinks_to_100_123_and_frees_124_129():
    """ls-algo's leased pool fits MAX_TWS_CLIENTS=16; 124-129 are free, not retired."""
    raw, _ = load_registry()
    pools = raw["systems"]["ls-algo"]["pools"]
    assert [(p["start"], p["end"]) for p in pools] == [(100, 123)]
    index = allocation_index(raw)
    assert index[100].system == index[123].system == "ls-algo"
    for client_id in range(124, 130):
        assert client_id not in index, client_id
        with pytest.raises(RegistryError, match="unregistered"):
            assert_ssi_client_id(client_id, SSI_HUB_BRIDGE_ROLE, readonly=False)
