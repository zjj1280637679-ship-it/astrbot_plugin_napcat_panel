"""Only the registered portable QQ may own the panel's loopback listener."""
from pathlib import Path
from typing import Literal

import psutil


def _listeners(port: int):
    return [
        (conn.laddr.ip, conn.pid)
        for conn in psutil.net_connections(kind="tcp")
        if conn.status == psutil.CONN_LISTEN and conn.laddr.port == port
    ]


def listener_state(
    shell: Path | None, port: int = 6099
) -> Literal["free", "owned", "external", "unknown"]:
    if type(port) is not int or not 1 <= port <= 65535:
        return "unknown"
    try:
        listeners = _listeners(port)
        if not listeners:
            return "free"
        if shell is None or len(listeners) != 1 or listeners[0][0] != "127.0.0.1":
            return "external"
        pid = listeners[0][1]
        if not pid or pid < 0:
            return "unknown"
        process = psutil.Process(pid)
        exe = process.exe()
        if not exe:
            return "unknown"
        expected = shell / "QQ.exe"
        if not expected.is_absolute() or Path(exe) != expected:
            return "external"
        if expected.resolve(strict=True) != expected or not expected.is_file():
            return "external"
        # Reject a restart or port handover during the executable lookup.
        if _listeners(port) != listeners or not process.is_running():
            return "unknown"
        return "owned"
    except (psutil.Error, OSError, RuntimeError, ValueError):
        return "unknown"
