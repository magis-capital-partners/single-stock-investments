"""Local Linux socket ownership evidence for the NY4 automatic pilot."""

from pathlib import Path
import re

from .safety import SafetyError

IB_PROCESS = re.compile(r"^(java|javaw|ibgateway|tws)(\.exe)?$", re.I)
GATEWAY_PORT = 7496
PROC = Path("/proc")
GATEWAY_CGROUP = Path("/sys/fs/cgroup/system.slice/ibc.service/cgroup.procs")


def listening_inodes(port, proc=PROC):
    """Read the kernel's listener table without opening any socket."""
    listeners = set()
    for name in ("tcp", "tcp6"):
        try:
            rows = (proc / "net" / name).read_text(encoding="ascii").splitlines()[1:]
        except FileNotFoundError:
            continue
        for row in rows:
            fields = row.split()
            if fields[3] == "0A" and int(fields[1].rsplit(":", 1)[1], 16) == port:
                listeners.add(int(fields[9]))
    return sorted(listeners)


def gateway_listener_proof(proc=PROC, cgroup=GATEWAY_CGROUP):
    """Prove each listener is a Gateway process in the installed service."""
    try:
        listeners = listening_inodes(GATEWAY_PORT, proc)
        if not listeners:
            return None
        owned = set()
        for pid in cgroup.read_text(encoding="ascii").split():
            if not pid.isdecimal():
                return None
            process = proc / pid
            try:
                if not IB_PROCESS.fullmatch((process / "comm").read_text(encoding="ascii").strip()):
                    continue
                for fd in (process / "fd").iterdir():
                    try:
                        match = re.fullmatch(r"socket:\[(\d+)\]", str(fd.readlink()))
                    except FileNotFoundError:
                        continue
                    if match:
                        owned.add(int(match[1]))
            except FileNotFoundError:
                continue
        if set(listeners) <= owned:
            return {"port": GATEWAY_PORT, "inodes": listeners}
    except (OSError, IndexError, ValueError):
        pass
    return None


def require_gateway_listener_proof(port, proof, proc=PROC):
    """Confirm the published proof still names the current kernel listeners."""
    try:
        current = listening_inodes(port, proc)
        if port == GATEWAY_PORT and current and proof == {"port": port, "inodes": current}:
            return
    except (OSError, IndexError, ValueError):
        pass
    raise SafetyError("local Gateway listener ownership is missing or changed")
