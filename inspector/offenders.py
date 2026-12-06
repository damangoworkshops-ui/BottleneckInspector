"""Zero-spawn /proc/<pid>/fd + /proc/net/tcp offender drilldown (sockets & open data files)."""

from __future__ import annotations

import os
import socket
import struct
from pathlib import Path
from typing import Any

from inspector.collectors.utils import read_text

_TCP_STATES = {
    "01": "ESTABLISHED",
    "02": "SYN_SENT",
    "03": "SYN_RECV",
    "04": "FIN_WAIT1",
    "05": "FIN_WAIT2",
    "06": "TIME_WAIT",
    "07": "CLOSE",
    "08": "CLOSE_WAIT",
    "09": "LAST_ACK",
    "0A": "LISTEN",
    "0B": "CLOSING",
}


def _decode_ipv4(hex_ip_port: str) -> tuple[str, int]:
    ip_hex, port_hex = hex_ip_port.split(":", 1)
    ip_int = int(ip_hex, 16)
    ip = socket.inet_ntoa(struct.pack("<I", ip_int))
    return ip, int(port_hex, 16)


def _decode_ipv6(hex_ip_port: str) -> tuple[str, int]:
    ip_hex, port_hex = hex_ip_port.split(":", 1)
    words = [int(ip_hex[i : i + 8], 16) for i in range(0, 32, 8)]
    raw = struct.pack("<4I", *words)
    ip = socket.inet_ntop(socket.AF_INET6, raw)
    return ip, int(port_hex, 16)


def _parse_socket_table() -> dict[str, dict[str, Any]]:
    """Map socket inode -> {proto, local, remote, state}."""
    sockets: dict[str, dict[str, Any]] = {}
    for proto, path, is_v6 in (
        ("tcp", "/proc/net/tcp", False),
        ("tcp6", "/proc/net/tcp6", True),
    ):
        raw = read_text(path)
        if not raw:
            continue
        for line in raw.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 10:
                continue
            state_hex = parts[3]
            inode = parts[9]
            if inode == "0":
                continue
            try:
                lip, lport = _decode_ipv6(parts[1]) if is_v6 else _decode_ipv4(parts[1])
                rip, rport = _decode_ipv6(parts[2]) if is_v6 else _decode_ipv4(parts[2])
            except (ValueError, OSError):
                continue
            sockets[inode] = {
                "proto": proto,
                "local": f"{lip}:{lport}",
                "remote": f"{rip}:{rport}",
                "state": _TCP_STATES.get(state_hex, state_hex),
            }
    return sockets


def inspect_process_offenders(pids: list[int], max_files_per_pid: int = 8) -> list[dict[str, Any]]:
    """Inspect active TCP sockets and interesting open files for the given PIDs without spawning lsof/ss."""
    sock_map = _parse_socket_table()
    out: list[dict[str, Any]] = []

    for pid in pids:
        fd_dir = Path(f"/proc/{pid}/fd")
        if not fd_dir.exists():
            continue
        name = read_text(f"/proc/{pid}/comm") or str(pid)
        connections: list[dict[str, Any]] = []
        open_files: list[str] = []
        seen_files: set[str] = set()

        try:
            entries = list(fd_dir.iterdir())
        except OSError:
            continue

        for fd_link in entries:
            try:
                target = os.readlink(fd_link)
            except OSError:
                continue

            if target.startswith("socket:[") and target.endswith("]"):
                inode = target[8:-1]
                sinfo = sock_map.get(inode)
                if sinfo and sinfo["state"] in ("ESTABLISHED", "SYN_SENT", "CLOSE_WAIT", "LISTEN"):
                    connections.append(sinfo)
            elif (
                target.startswith("/")
                and not target.startswith(("/dev/null", "/dev/pts", "/usr/lib", "/lib"))
                and target not in seen_files
                and (
                    any(
                        target.endswith(ext)
                        for ext in (".parquet", ".duckdb", ".db", ".sqlite", ".log", ".json", ".csv", ".wal")
                    )
                    or target.startswith(("/mnt/", "/media/", "/home/"))
                )
            ):
                seen_files.add(target)
                open_files.append(target)

        if connections or open_files:
            # Prefer ESTABLISHED external sockets first
            connections.sort(key=lambda c: (c["state"] != "ESTABLISHED", c["remote"].startswith(("127.", "::1"))))
            out.append(
                {
                    "pid": pid,
                    "name": name,
                    "connections": connections[:max_files_per_pid],
                    "open_files": open_files[:max_files_per_pid],
                }
            )
    return out
