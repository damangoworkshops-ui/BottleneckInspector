"""Fast, safe sysfs/procfs file reading helpers."""

from __future__ import annotations

from pathlib import Path


def read_text(path: Path | str, default: str = "") -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return default


def read_int(path: Path | str, default: int | None = None) -> int | None:
    raw = read_text(path)
    if not raw:
        return default
    try:
        return int(raw.split()[0])
    except (ValueError, IndexError):
        return default


def read_float(path: Path | str, default: float | None = None) -> float | None:
    raw = read_text(path)
    if not raw:
        return default
    try:
        return float(raw.split()[0])
    except (ValueError, IndexError):
        return default


def parse_cpulist(spec: str) -> list[int]:
    """Parse Linux cpulist syntax like '0-7,16-23' into sorted core IDs."""
    cores: list[int] = []
    if not spec:
        return cores
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            try:
                lo, hi = int(lo_s), int(hi_s)
                cores.extend(range(lo, hi + 1))
            except ValueError:
                continue
        else:
            try:
                cores.append(int(part))
            except ValueError:
                continue
    return sorted(set(cores))
