"""CPU per-core, L3/CCD topology, frequency, context switches, and RAPL power collector."""

from __future__ import annotations

from pathlib import Path

from inspector.collectors.utils import parse_cpulist, read_int, read_text
from inspector.models import CpuCoreMetric, CpuDomainSummary, CpuMetrics


class CpuCollector:
    """Collects per-core CPU utilization, L3/CCD topology, frequencies, and package power."""

    def __init__(self) -> None:
        self._prev_times: dict[str, tuple[int, ...]] = {}
        self._prev_ctxt: int | None = None
        self._prev_intr: int | None = None
        self._prev_energy_uj: dict[Path, int] = {}
        self._core_phys: dict[int, int] = {}
        self._core_l3_domain: dict[int, int] = {}
        self._l3_domains: dict[int, list[int]] = {}
        self._discover_topology()

    def _discover_topology(self) -> None:
        cpu_root = Path("/sys/devices/system/cpu")
        if not cpu_root.exists():
            return
        domain_map: dict[tuple[int, ...], int] = {}
        for cpu_dir in sorted(cpu_root.glob("cpu[0-9]*")):
            try:
                cid = int(cpu_dir.name[3:])
            except ValueError:
                continue
            phys = read_int(cpu_dir / "topology/core_id")
            if phys is not None:
                self._core_phys[cid] = phys
            shared_raw = read_text(cpu_dir / "cache/index3/shared_cpu_list")
            if not shared_raw:
                shared_raw = read_text(cpu_dir / "topology/package_cpus_list")
            shared = tuple(parse_cpulist(shared_raw)) if shared_raw else (cid,)
            if shared not in domain_map:
                did = len(domain_map)
                domain_map[shared] = did
                self._l3_domains[did] = list(shared)
            self._core_l3_domain[cid] = domain_map[shared]

    def _read_core_freq(self, cid: int) -> tuple[float | None, float | None]:
        base = Path(f"/sys/devices/system/cpu/cpu{cid}/cpufreq")
        cur_khz = read_int(base / "scaling_cur_freq")
        max_khz = read_int(base / "cpuinfo_max_freq") or read_int(base / "scaling_max_freq")
        return (
            round(cur_khz / 1000.0, 1) if cur_khz else None,
            round(max_khz / 1000.0, 1) if max_khz else None,
        )

    def _read_package_power(self, dt: float) -> float | None:
        rapl_root = Path("/sys/class/powercap")
        if not rapl_root.exists() or dt <= 0:
            return None
        total_watts = 0.0
        found = False
        for zone in rapl_root.glob("intel-rapl:*"):
            if ":" in zone.name and zone.name.count(":") == 1:
                name = read_text(zone / "name")
                if not name.startswith("package"):
                    continue
                energy_file = zone / "energy_uj"
                val = read_int(energy_file)
                if val is None:
                    continue
                prev = self._prev_energy_uj.get(energy_file)
                self._prev_energy_uj[energy_file] = val
                if prev is not None:
                    delta = val - prev
                    if delta < 0:
                        max_range = read_int(zone / "max_energy_range_uj") or 0
                        delta = (max_range - prev) + val if max_range > prev else 0
                    total_watts += (delta / 1_000_000.0) / dt
                    found = True
        return round(total_watts, 2) if found else None

    @staticmethod
    def _calc_pcts(prev: tuple[int, ...], cur: tuple[int, ...]) -> tuple[float, float, float, float, float, float]:
        # Fields: user, nice, system, idle, iowait, irq, softirq, steal
        p = prev + (0,) * max(0, 8 - len(prev))
        c = cur + (0,) * max(0, 8 - len(cur))
        d = [max(0, c[i] - p[i]) for i in range(8)]
        total = sum(d)
        if total <= 0:
            return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        idle_all = d[3] + d[4]
        busy = total - idle_all
        return (
            round(100.0 * busy / total, 2),
            round(100.0 * (d[0] + d[1]) / total, 2),
            round(100.0 * d[2] / total, 2),
            round(100.0 * d[4] / total, 2),
            round(100.0 * (d[5] + d[6]) / total, 2),
            round(100.0 * d[7] / total, 2),
        )

    def sample(self, dt: float) -> CpuMetrics:
        stat_text = read_text("/proc/stat")
        load_text = read_text("/proc/loadavg")
        load_parts = load_text.split()
        load_1m = float(load_parts[0]) if len(load_parts) > 0 else 0.0
        load_5m = float(load_parts[1]) if len(load_parts) > 1 else 0.0
        load_15m = float(load_parts[2]) if len(load_parts) > 2 else 0.0

        total_pcts = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        per_core: list[CpuCoreMetric] = []
        ctxt = 0
        intr = 0
        procs_running = 0
        procs_blocked = 0

        for line in stat_text.splitlines():
            parts = line.split()
            if not parts:
                continue
            key = parts[0]
            if key == "cpu":
                cur = tuple(int(x) for x in parts[1:9])
                prev = self._prev_times.get("cpu")
                self._prev_times["cpu"] = cur
                if prev is not None:
                    total_pcts = self._calc_pcts(prev, cur)
            elif key.startswith("cpu") and key[3:].isdigit():
                cid = int(key[3:])
                cur = tuple(int(x) for x in parts[1:9])
                prev = self._prev_times.get(key)
                self._prev_times[key] = cur
                usage, user, sys, iow, _, _ = self._calc_pcts(prev, cur) if prev is not None else (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                cur_freq, max_freq = self._read_core_freq(cid)
                per_core.append(
                    CpuCoreMetric(
                        core_id=cid,
                        physical_core_id=self._core_phys.get(cid),
                        l3_domain=self._core_l3_domain.get(cid),
                        usage_pct=usage,
                        user_pct=user,
                        system_pct=sys,
                        iowait_pct=iow,
                        freq_mhz=cur_freq,
                        max_freq_mhz=max_freq,
                    )
                )
            elif key == "ctxt" and len(parts) > 1:
                ctxt = int(parts[1])
            elif key == "intr" and len(parts) > 1:
                intr = int(parts[1])
            elif key == "procs_running" and len(parts) > 1:
                procs_running = int(parts[1])
            elif key == "procs_blocked" and len(parts) > 1:
                procs_blocked = int(parts[1])

        ctxt_s = 0.0
        intr_s = 0.0
        if dt > 0:
            if self._prev_ctxt is not None:
                ctxt_s = round(max(0, ctxt - self._prev_ctxt) / dt, 1)
            if self._prev_intr is not None:
                intr_s = round(max(0, intr - self._prev_intr) / dt, 1)
        self._prev_ctxt = ctxt
        self._prev_intr = intr

        max_core = max(per_core, key=lambda c: c.usage_pct, default=None)
        active_gt70 = sum(1 for c in per_core if c.usage_pct >= 70.0)

        # Aggregate per CCD / L3 domain
        core_by_id = {c.core_id: c for c in per_core}
        domains: list[CpuDomainSummary] = []
        for did, cids in sorted(self._l3_domains.items()):
            items = [core_by_id[cid] for cid in cids if cid in core_by_id]
            if not items:
                continue
            freqs = [c.freq_mhz for c in items if c.freq_mhz is not None]
            domains.append(
                CpuDomainSummary(
                    domain_id=did,
                    cores=cids,
                    avg_usage_pct=round(sum(c.usage_pct for c in items) / len(items), 2),
                    max_usage_pct=round(max(c.usage_pct for c in items), 2),
                    avg_freq_mhz=round(sum(freqs) / len(freqs), 1) if freqs else None,
                )
            )

        return CpuMetrics(
            total_pct=total_pcts[0],
            user_pct=total_pcts[1],
            system_pct=total_pcts[2],
            iowait_pct=total_pcts[3],
            irq_pct=total_pcts[4],
            steal_pct=total_pcts[5],
            max_core_pct=max_core.usage_pct if max_core else 0.0,
            max_core_id=max_core.core_id if max_core else 0,
            active_cores_gt70=active_gt70,
            load_1m=load_1m,
            load_5m=load_5m,
            load_15m=load_15m,
            procs_running=procs_running,
            procs_blocked=procs_blocked,
            ctxt_switches_per_sec=ctxt_s,
            interrupts_per_sec=intr_s,
            package_power_watts=self._read_package_power(dt),
            per_core=per_core,
            ccd_domains=domains,
        )

    def get_ccd_topology(self) -> dict[int, list[int]]:
        """Expose discovered L3/CCD topology for pinning recommendations."""
        return dict(self._l3_domains)
