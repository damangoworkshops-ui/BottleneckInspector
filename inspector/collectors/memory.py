"""RAM, Page Cache, Dirty/Writeback, and vmstat Page-Fault/Swap collector."""

from __future__ import annotations

from inspector.collectors.utils import read_text
from inspector.models import MemoryMetrics


class MemoryCollector:
    """Collects /proc/meminfo and /proc/vmstat metrics."""

    def __init__(self) -> None:
        self._prev_vm: dict[str, int] = {}

    def sample(self, dt: float) -> MemoryMetrics:
        mem_raw = read_text("/proc/meminfo")
        mem: dict[str, int] = {}
        for line in mem_raw.splitlines():
            if ":" not in line:
                continue
            k, rest = line.split(":", 1)
            parts = rest.strip().split()
            if not parts:
                continue
            try:
                val = int(parts[0])
                if len(parts) > 1 and parts[1].lower() == "kb":
                    val *= 1024
                mem[k] = val
            except ValueError:
                continue

        total = mem.get("MemTotal", 0)
        avail = mem.get("MemAvailable", mem.get("MemFree", 0))
        used = max(0, total - avail)
        used_pct = round((100.0 * used / total), 2) if total > 0 else 0.0
        swap_total = mem.get("SwapTotal", 0)
        swap_free = mem.get("SwapFree", 0)

        vm_raw = read_text("/proc/vmstat")
        vm_cur: dict[str, int] = {}
        for line in vm_raw.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] in ("pgfault", "pgmajfault", "pswpin", "pswpout"):
                try:
                    vm_cur[parts[0]] = int(parts[1])
                except ValueError:
                    continue

        rates = {"pgfault": 0.0, "pgmajfault": 0.0, "pswpin": 0.0, "pswpout": 0.0}
        if dt > 0 and self._prev_vm:
            for k in rates:
                if k in vm_cur and k in self._prev_vm:
                    rates[k] = round(max(0, vm_cur[k] - self._prev_vm[k]) / dt, 2)
        self._prev_vm = vm_cur

        return MemoryMetrics(
            total_bytes=total,
            available_bytes=avail,
            used_bytes=used,
            used_pct=used_pct,
            cached_bytes=mem.get("Cached", 0),
            buffers_bytes=mem.get("Buffers", 0),
            slab_bytes=mem.get("Slab", 0),
            dirty_bytes=mem.get("Dirty", 0),
            writeback_bytes=mem.get("Writeback", 0),
            swap_total_bytes=swap_total,
            swap_used_bytes=max(0, swap_total - swap_free),
            page_faults_per_sec=rates["pgfault"],
            major_faults_per_sec=rates["pgmajfault"],
            swap_in_pages_per_sec=rates["pswpin"],
            swap_out_pages_per_sec=rates["pswpout"],
        )
