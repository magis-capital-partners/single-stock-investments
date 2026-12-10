from pathlib import Path

import pytest

from _system.trading.rs_paper_executor.gateway_listener import (
    GATEWAY_PORT, gateway_listener_proof, require_gateway_listener_proof,
)
from _system.trading.rs_paper_executor.safety import SafetyError


def listener_row(inode, port=GATEWAY_PORT):
    return f"0: 0100007F:{port:04X} 00000000:0000 0A 0:0 0:0 0 1000 0 {inode}\n"


def test_listener_attestation_requires_current_socket_in_the_gateway_unit(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    net = proc / "net"
    net.mkdir(parents=True)
    tcp = net / "tcp"
    tcp.write_text("header\n" + listener_row(1629))
    unit = tmp_path / "cgroup.procs"
    unit.write_text("579\n")
    java = proc / "579"
    (java / "fd").mkdir(parents=True)
    (java / "comm").write_text("java\n")
    descriptor = java / "fd" / "7"
    descriptor.touch()
    readlink = Path.readlink
    monkeypatch.setattr(Path, "readlink", lambda path: Path("socket:[1629]") if path == descriptor else readlink(path))

    proof = gateway_listener_proof(proc, unit)
    assert proof == {"port": 7496, "inodes": [1629]}
    require_gateway_listener_proof(7496, proof, proc)

    unit.write_text("")
    assert gateway_listener_proof(proc, unit) is None
    unit.write_text("579\n")
    tcp.write_text("header\n" + listener_row(1629) + listener_row(9999))
    assert gateway_listener_proof(proc, unit) is None
    with pytest.raises(SafetyError, match="missing or changed"):
        require_gateway_listener_proof(7496, proof, proc)
