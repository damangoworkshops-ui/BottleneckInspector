"""Zero-spawn /proc process & cgroup v2 workload aggregator."""

from __future__ import annotations

import os
from collections import defaultdict
from pathlib import Path

from inspector.collectors.utils import read_text
from inspector.config import WorkloadRule
from inspector.models import ProcessMetric, WorkloadGroupMetric

_PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
_CLK_TCK = os.sysconf("SC_CLK_TCK")


class ProcessCollector:
    """Reads /proc/<pid>/{stat,status,io,cgroup,cmdline} without spawning subprocesses."""

    def __init__(self, rules: tuple[WorkloadRule, ...], core_l3_domain: dict[int, int] | None = None) -> None:
        self._rules = tuple(sorted(rules, key=lambda r: r.priority))
        self._core_l3_domain = core_l3_domain or {}
        self._prev_cpu: dict[int, int] = {}
        self._prev_io: dict[int, tuple[int, int]] = {}
        self._prev_ctx: dict[int, tuple[int, int]] = {}

    def _classify(self, cgroup: str, cmdline: str, name: str) -> str:
        target = f"{cgroup} {cmdline} {name}"
        for rule in self._rules:
            if rule.pattern.search(target):
                return rule.group
        if cgroup.startswith("/system.slice") or name in ("systemd", "kthreadd", "journald"):
            return "system"
        return "other"

    def sample(self, dt: float, limit: int = 15) -> tuple[list[ProcessMetric], list[WorkloadGroupMetric]]:
        proc_root = Path("/proc")
        current_pids: set[int] = set()
        all_procs: list[ProcessMetric] = []

        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            stat_raw = read_text(entry / "stat")
            if not stat_raw:
                continue
            rparen = stat_raw.rfind(")")
            lparen = stat_raw.find("(")
            if lparen < 0 or rparen < 0:
                continue
            name = stat_raw[lparen + 1 : rparen]
            rest = stat_raw[rparen + 2 :].split()
            # rest[0] = state (field 3)
            # utime=11, stime=12, num_threads=17, rss_pages=21, processor=36 (0-indexed in rest!)
            if len(rest) <= 36:
                continue
            try:
                cpu_ticks = int(rest[11]) + int(rest[12])
                threads = int(rest[17])
                rss_bytes = int(rest[21]) * _PAGE_SIZE
                last_cpu = int(rest[36])
            except ValueError:
                continue

            current_pids.add(pid)
            prev_ticks = self._prev_cpu.get(pid)
            self._prev_cpu[pid] = cpu_ticks
            cpu_pct = 0.0
            if prev_ticks is not None and dt > 0:
                d_ticks = max(0, cpu_ticks - prev_ticks)
                cpu_pct = round(100.0 * (d_ticks / _CLK_TCK) / dt, 2)

            # cmdline
            try:
                raw_cmd = (entry / "cmdline").read_bytes()
                cmdline = raw_cmd.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
            except OSError:
                cmdline = ""
            if not cmdline:
                cmdline = f"[{name}]"

            # cgroup v2
            cg_raw = read_text(entry / "cgroup")
            cgroup = "/"
            for line in cg_raw.splitlines():
                if line.startswith("0::"):
                    cgroup = line[3:].strip() or "/"
                    break

            # status: voluntary/nonvoluntary ctxt switches
            vol_ctx = nonvol_ctx = 0
            status_raw = read_text(entry / "status")
            for line in status_raw.splitlines():
                if line.startswith("voluntary_ctxt_switches:"):
                    vol_ctx = int(line.split(":", 1)[1].strip())
                elif line.startswith("nonvoluntary_ctxt_switches:"):
                    nonvol_ctx = int(line.split(":", 1)[1].strip())
            prev_ctx = self._prev_ctx.get(pid)
            self._prev_ctx[pid] = (vol_ctx, nonvol_ctx)
            vol_s = nonvol_s = 0.0
            if prev_ctx is not None and dt > 0:
                vol_s = round(max(0, vol_ctx - prev_ctx[0]) / dt, 1)
                nonvol_s = round(max(0, nonvol_ctx - prev_ctx[1]) / dt, 1)

            # /proc/<pid>/io (may raise EACCES for other users' processes)
            r_mb_s = w_mb_s = 0.0
            io_raw = read_text(entry / "io")
            if io_raw:
                r_bytes = w_bytes = 0
                for line in io_raw.splitlines():
                    if line.startswith("read_bytes:"):
                        r_bytes = int(line.split(":", 1)[1].strip())
                    elif line.startswith("write_bytes:"):
                        w_bytes = int(line.split(":", 1)[1].strip())
                prev_io = self._prev_io.get(pid)
                self._prev_io[pid] = (r_bytes, w_bytes)
                if prev_io is not None and dt > 0:
                    r_mb_s = round(max(0, r_bytes - prev_io[0]) / (1024 * 1024) / dt, 3)
                    w_mb_s = round(max(0, w_bytes - prev_io[1]) / (1024 * 1024) / dt, 3)

            group = self._classify(cgroup, cmdline, name)
            all_procs.append(
                ProcessMetric(
                    pid=pid,
                    name=name,
                    cmdline=cmdline[:220],
                    workload_group=group,
                    cgroup=cgroup,
                    threads=threads,
                    last_cpu=last_cpu,
                    cpu_pct=cpu_pct,
                    rss_bytes=rss_bytes,
                    read_mb_s=r_mb_s,
                    write_mb_s=w_mb_s,
                    voluntary_ctx_s=vol_s,
                    nonvoluntary_ctx_s=nonvol_s,
                )
            )

        # Clean dead pids from delta caches
        dead = set(self._prev_cpu) - current_pids
        for pid in dead:
            self._prev_cpu.pop(pid, None)
            self._prev_io.pop(pid, None)
            self._prev_ctx.pop(pid, None)

        # Group aggregates
        by_group: dict[str, list[ProcessMetric]] = defaultdict(list)
        for p in all_procs:
            by_group[p.workload_group].append(p)

        groups: list[WorkloadGroupMetric] = []
        for grp, plist in sorted(by_group.items()):
            ccds = {
                self._core_l3_domain[p.last_cpu]
                for p in plist
                if p.cpu_pct > 1.0 and p.last_cpu in self._core_l3_domain
            }
            groups.append(
                WorkloadGroupMetric(
                    group=grp,
                    process_count=len(plist),
                    thread_count=sum(p.threads for p in plist),
                    cpu_pct=round(sum(p.cpu_pct for p in plist), 2),
                    rss_bytes=sum(p.rss_bytes for p in plist),
                    read_mb_s=round(sum(p.read_mb_s for p in plist), 3),
                    write_mb_s=round(sum(p.write_mb_s for p in plist), 3),
                    nonvoluntary_ctx_s=round(sum(p.nonvoluntary_ctx_s for p in plist), 1),
                    ccd_spread=len(ccds),
                )
            )

        groups.sort(key=lambda g: g.cpu_pct + (g.write_mb_s + g.read_mb_s) * 2.0, reverse=True)
        top = sorted(
            all_procs,
            key=lambda p: p.cpu_pct + (p.read_mb_s + p.write_mb_s) * 5.0 + (p.rss_bytes / (1024**3)),
            reverse=True,
        )[:limit]
        return top, groups
