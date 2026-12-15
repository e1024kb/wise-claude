"""Process facts from the operating system: socket peer, parent, start time.

Standard library only. macOS reads libproc through ctypes, Linux reads /proc.
A caller treats `None` as "not known" and never as "not alive".
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import signal
import socket
import struct
import sys
import time
from dataclasses import dataclass
from typing import Any

_SOL_LOCAL = 0
_LOCAL_PEERPID = 2
_SO_PEERCRED = 17
_PROC_PIDTBSDINFO = 3
_BSDINFO_SIZE = 136
_libproc: Any = None


@dataclass(frozen=True)
class ProcInfo:
    pid: int
    ppid: int
    start: str
    comm: str


def peer_pid(sock: socket.socket | None) -> int | None:
    """Return the pid of the process at the other end of a unix socket."""
    if sock is None:
        return None
    try:
        if sys.platform == "darwin":
            pid = struct.unpack("i", sock.getsockopt(_SOL_LOCAL, _LOCAL_PEERPID, 4))[0]
        else:
            pid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, _SO_PEERCRED, 12))[0]
    except (OSError, struct.error):
        return None
    return pid if pid > 0 else None


def _darwin_info(pid: int) -> ProcInfo | None:
    global _libproc
    if _libproc is None:
        name = ctypes.util.find_library("proc")
        if not name:
            return None
        _libproc = ctypes.CDLL(name, use_errno=True)
    buffer = ctypes.create_string_buffer(_BSDINFO_SIZE)
    size = _libproc.proc_pidinfo(pid, _PROC_PIDTBSDINFO, ctypes.c_uint64(0), buffer, _BSDINFO_SIZE)
    if size != _BSDINFO_SIZE:
        return None
    ppid = struct.unpack_from("I", buffer, 16)[0]
    seconds, micros = struct.unpack_from("QQ", buffer, 120)
    comm = buffer.raw[48:64].split(b"\0")[0].decode("utf-8", "replace")
    return ProcInfo(pid, ppid, f"{seconds}.{micros:06d}", comm)


def _linux_info(pid: int) -> ProcInfo | None:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as handle:
            stat = handle.read()
    except OSError:
        return None
    try:
        close = stat.rindex(")")
        fields = stat[close + 2 :].split()
        return ProcInfo(pid, int(fields[1]), fields[19], stat[stat.index("(") + 1 : close])
    except (ValueError, IndexError):
        return None


def proc_info(pid: int) -> ProcInfo | None:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        return _darwin_info(pid) if sys.platform == "darwin" else _linux_info(pid)
    except (OSError, AttributeError, struct.error):
        return None


def ancestors(pid: int, limit: int = 32) -> list[ProcInfo]:
    """Return the process and its parents, nearest first, up to and with pid 1."""
    chain: list[ProcInfo] = []
    seen: set[int] = set()
    current = pid
    while current >= 1 and current not in seen and len(chain) < limit:
        seen.add(current)
        info = proc_info(current)
        if info is None:
            break
        chain.append(info)
        current = info.ppid
    return chain


def same_process(pid: int, start: str) -> bool:
    """True when `pid` is alive and is the process that started at `start`."""
    info = proc_info(pid)
    return info is not None and info.start == start


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False


def stop_process(pid: int, start: str | None = None, grace_s: float = 2.0) -> bool:
    """Stop one process: SIGTERM, then SIGKILL. Check the identity before each signal.

    True means that the process is gone, or that another process has its pid now.
    False means that it is alive, or that its identity is unknown: no signal goes out then.
    """
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not alive(pid):
            return True
        if start is not None:
            info = proc_info(pid)
            if info is None:
                return not alive(pid)
            if info.start != start:
                return True
        try:
            os.kill(pid, sig)
        except OSError:
            return not alive(pid)
        deadline = time.monotonic() + grace_s
        while time.monotonic() < deadline:
            if not alive(pid):
                return True
            if start is not None:
                now = proc_info(pid)
                if now is not None and now.start != start:
                    return True
            time.sleep(0.02)
    return not alive(pid)
