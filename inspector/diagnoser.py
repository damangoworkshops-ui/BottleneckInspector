"""Automated real-time bottleneck & noisy-neighbor diagnosis engine."""

from __future__ import annotations

import uuid

from inspector.models import DiagnosisEvent, NvmeSmartSample, TelemetrySnapshot


class BottleneckDiagnoser:
    """Evaluates telemetry snapshots and SMART health with cooldown-aware root-cause rules."""

    def __init__(self, cooldown_sec: float = 20.0) -> None:
        self._cooldown_sec = cooldown_sec
        self._last_emitted: dict[str, float] = {}
        self._pcie_reported: set[str] = set()

    def _can_emit(self, key: str, now: float) -> bool:
        prev = self._last_emitted.get(key)
        if prev is not None and (now - prev) < self._cooldown_sec:
            return False
        self._last_emitted[key] = now
        return True

    def should_burst(self, snap: TelemetrySnapshot) -> bool:
        """Determine whether adaptive sampler should switch to 100ms burst mode."""
        if snap.psi.io.some_delta_pct >= 10.0 or snap.psi.cpu.some_delta_pct >= 15.0 or snap.psi.memory.some_delta_pct >= 5.0:
            return True
        if snap.cpu.max_core_pct >= 90.0:
            return True
        if snap.memory.dirty_bytes >= 1_500_000_000:
            return True
        if any(
            d.transport == "nvme" and (d.queue_depth >= 16 or d.avg_write_latency_ms >= 15.0 or d.avg_read_latency_ms >= 15.0)
            for d in snap.storage
        ):
            return True
        return snap.network.tcp_retrans_per_sec >= 5.0

    def evaluate(self, snap: TelemetrySnapshot) -> list[DiagnosisEvent]:
        events: list[DiagnosisEvent] = []
        now = snap.ts_utc

        def emit(
            key: str,
            severity: str,
            code: str,
            title: str,
            summary: str,
            evidence: dict[str, str | float | int],
            recommendation: str,
            use_cooldown: bool = True,
        ) -> None:
            if use_cooldown and not self._can_emit(key, now):
                return
            events.append(
                DiagnosisEvent(
                    id=uuid.uuid4().hex[:12],
                    ts_utc=now,
                    iso_time=snap.iso_time,
                    severity=severity,  # type: ignore[arg-type]
                    code=code,
                    title=title,
                    summary=summary,
                    evidence=evidence,
                    recommendation=recommendation,
                )
            )

        # 1. Single-thread / Python GIL bottleneck
        if snap.cpu.max_core_pct >= 90.0 and snap.cpu.total_pct <= 28.0 and snap.cpu.active_cores_gt70 <= 2:
            top_p = snap.top_processes[0] if snap.top_processes else None
            emit(
                "single_thread_gil",
                "warn",
                "SINGLE_THREAD_GIL_LIMIT",
                f"Single-Thread / GIL-Limit auf Core #{snap.cpu.max_core_id}",
                f"Core #{snap.cpu.max_core_id} bei {snap.cpu.max_core_pct:.1f}%, waehrend Gesamt-CPU nur {snap.cpu.total_pct:.1f}% nutzt.",
                {
                    "max_core_id": snap.cpu.max_core_id,
                    "max_core_pct": snap.cpu.max_core_pct,
                    "cpu_total_pct": snap.cpu.total_pct,
                    "top_process": top_p.name if top_p else "unknown",
                },
                "Parallelisierung via Multiprocessing/Worker-Pool, DuckDB/NumPy Vectorization oder Rust/C-Extension pruefen.",
            )

        # 2. PSI stalls (kernel-verified waiting)
        if snap.psi.io.some_delta_pct >= 18.0 or snap.psi.io.full_delta_pct >= 5.0:
            emit(
                "psi_io",
                "critical" if snap.psi.io.full_delta_pct >= 10.0 else "warn",
                "PSI_IO_STALL",
                "Kernel I/O-Stall (Tasks warten auf Storage)",
                f"PSI IO some={snap.psi.io.some_delta_pct:.1f}%, full={snap.psi.io.full_delta_pct:.1f}%.",
                {
                    "psi_io_some_pct": snap.psi.io.some_delta_pct,
                    "psi_io_full_pct": snap.psi.io.full_delta_pct,
                    "dirty_mb": round(snap.memory.dirty_bytes / (1024 * 1024), 1),
                },
                "Grosse Schreibvorgaenge batchen, unnoetige fsync-Calls reduzieren oder Agenten-Scratch auf zweite SSD legen.",
            )

        if snap.psi.cpu.some_delta_pct >= 25.0:
            emit(
                "psi_cpu",
                "warn",
                "PSI_CPU_CONTENTION",
                "CPU-Scheduler Contention",
                f"Threads mussten {snap.psi.cpu.some_delta_pct:.1f}% der Zeit auf freie CPU-Slots warten ({snap.cpu.procs_running} runnable).",
                {
                    "psi_cpu_some_pct": snap.psi.cpu.some_delta_pct,
                    "procs_running": snap.cpu.procs_running,
                    "ctxt_s": snap.cpu.ctxt_switches_per_sec,
                },
                "Parallele Agenten-Concurrency drosseln oder cgroup CPUWeight fuer Trading-Core priorisieren.",
            )

        if snap.psi.memory.some_delta_pct >= 8.0 or snap.memory.major_faults_per_sec >= 25.0:
            emit(
                "psi_mem",
                "critical" if snap.psi.memory.full_delta_pct >= 5.0 else "warn",
                "PSI_MEMORY_THRASH",
                "Memory-Pressure / Page-Thrashing",
                f"PSI Memory some={snap.psi.memory.some_delta_pct:.1f}%, Major Faults={snap.memory.major_faults_per_sec:.1f}/s.",
                {
                    "psi_mem_some_pct": snap.psi.memory.some_delta_pct,
                    "major_faults_s": snap.memory.major_faults_per_sec,
                    "mem_used_pct": snap.memory.used_pct,
                },
                "MemoryHigh-Limits per cgroup setzen, DuckDB memory_limit konfigurieren oder parallele Worker reduzieren.",
            )

        # 3. Storage latency, dirty pages, PCIe slot mismatch
        if snap.memory.dirty_bytes >= 2 * 1024**3:
            emit(
                "dirty_pages",
                "warn",
                "DIRTY_PAGE_ACCUMULATION",
                "Hoher Linux Dirty-Page-Rueckstau",
                f"{snap.memory.dirty_bytes / (1024**3):.2f} GiB ungeschriebene Dirty Pages im RAM.",
                {"dirty_gb": round(snap.memory.dirty_bytes / (1024**3), 2)},
                "Flushes von Agenten-Logs/Downloads entzerren, damit kein ploetzlicher Writeback-Freeze den Trading-Bot bremst.",
            )

        for blk in snap.storage:
            if blk.pcie_slot_bottleneck and blk.device not in self._pcie_reported:
                self._pcie_reported.add(blk.device)
                emit(
                    f"pcie_slot_{blk.device}",
                    "info",
                    "PCIE_SLOT_CAP",
                    f"{blk.device}: SSD durch PCIe-Slot gedrosselt",
                    f"{blk.model} unterstuetzt {blk.pcie_max_speed}, laeuft aber am Root-Port mit {blk.pcie_root_max_speed or blk.pcie_current_speed}.",
                    {
                        "device": blk.device,
                        "ssd_max": blk.pcie_max_speed or "",
                        "slot_max": blk.pcie_root_max_speed or "",
                        "current": blk.pcie_current_speed or "",
                    },
                    "Hardware-Hinweis: Beim Kauf weiterer SSDs reicht fuer diesen Slot eine guenstigere PCIe-4.0-TLC-SSD (mit DRAM).",
                    use_cooldown=False,
                )

            if blk.avg_write_latency_ms >= 20.0 or blk.avg_flush_latency_ms >= 25.0 or blk.queue_depth >= 32:
                is_nvme = blk.transport == "nvme" or blk.device.startswith("nvme")
                code = "NVME_QUEUE_OR_SYNC_STALL" if is_nvme else "USB_SATA_IO_STALL"
                kind_label = "NVMe" if is_nvme else "USB/SATA Block-Device"
                emit(
                    f"blk_lat_{blk.device}",
                    "warn",
                    code,
                    f"{blk.device} ({blk.model or kind_label}): Hohe I/O-Latenz / Queue Depth",
                    f"{blk.device}: QD={blk.queue_depth}, Write-Lat={blk.avg_write_latency_ms:.1f}ms, Flush-Lat={blk.avg_flush_latency_ms:.1f}ms (R={blk.read_mb_s:.2f}/W={blk.write_mb_s:.2f} MB/s).",
                    {
                        "device": blk.device,
                        "transport": blk.transport,
                        "queue_depth": blk.queue_depth,
                        "write_lat_ms": blk.avg_write_latency_ms,
                        "flush_lat_ms": blk.avg_flush_latency_ms,
                        "write_mb_s": blk.write_mb_s,
                    },
                    (
                        "Schreib-Bursts auf zweites Laufwerk trennen, fdatasync-Frequenz pruefen und TRIM-Status kontrollieren."
                        if is_nvme
                        else "Langsames USB/SATA-Laufwerk bremst Kernel-I/O (PSI IO): Kopiervorgang/Sync abwarten oder auf NVMe verschieben."
                    ),
                )

            if blk.temp_c is not None and blk.temp_c >= 72.0:
                emit(
                    f"nvme_temp_{blk.device}",
                    "critical" if blk.temp_c >= 80.0 else "warn",
                    "NVME_THERMAL_THROTTLE",
                    f"{blk.device}: NVMe ueberhitzt ({blk.temp_c:.1f} °C)",
                    f"Hohe Controller-Temperatur ({blk.temp_c:.1f} °C) droht mit PCIe/NAND Thermal Throttling.",
                    {"device": blk.device, "temp_c": blk.temp_c},
                    "NVMe-Heatsink/Airflow pruefen oder Dauer-Schreiblast auf mehrere Intervalle verteilen.",
                )

        # 4. Noisy Neighbor detection (trading-core vs research-agents / backtest-heavy)
        groups = {g.group: g for g in snap.workload_groups}
        trading = groups.get("trading-core")
        agents = groups.get("research-agents")
        backtest = groups.get("backtest-heavy")

        if trading and trading.cpu_pct > 1.0:
            if trading.ccd_spread > 1 and len(snap.cpu.ccd_domains) > 1:
                emit(
                    "trading_ccd_spread",
                    "info",
                    "CROSS_CCD_SPREAD",
                    "Trading-Core verteilt ueber mehrere L3-CCDs",
                    f"trading-core laeuft gleichzeitig ueber {trading.ccd_spread} L3-Cache-Domaenen (CCD-Wechsel kosten Latenz).",
                    {"ccd_spread": trading.ccd_spread, "trading_cpu_pct": trading.cpu_pct},
                    "Trading-Prozesse per taskset/systemd CPUAffinity auf einen L3-CCD pinnen.",
                )

            noisy = None
            if agents and (agents.write_mb_s >= 50.0 or agents.cpu_pct >= 200.0):
                noisy = agents
            elif backtest and (backtest.write_mb_s >= 80.0 or backtest.cpu_pct >= 400.0):
                noisy = backtest
            if noisy and (snap.psi.io.some_delta_pct >= 8.0 or snap.psi.cpu.some_delta_pct >= 12.0):
                emit(
                    f"noisy_{noisy.group}",
                    "warn",
                    "NOISY_NEIGHBOR",
                    f"Noisy Neighbor: {noisy.group} bremst System waehrend trading-core aktiv ist",
                    f"{noisy.group} verbraucht {noisy.cpu_pct:.1f}% CPU / {noisy.write_mb_s:.1f} MB/s Write bei PSI IO={snap.psi.io.some_delta_pct:.1f}%.",
                    {
                        "offender_group": noisy.group,
                        "offender_cpu_pct": noisy.cpu_pct,
                        "offender_write_mb_s": noisy.write_mb_s,
                        "psi_io_some": snap.psi.io.some_delta_pct,
                    },
                    "cgroups v2 Isolation (CPUWeight, IOWeight, CCD-Affinity) ueber den Isolation-Tab anwenden.",
                )

        # 5. GPU VRAM -> GTT spillover
        for gpu in snap.gpus:
            if gpu.vram_spillover:
                emit(
                    f"vram_spill_{gpu.id}",
                    "warn",
                    "VRAM_GTT_SPILLOVER",
                    f"GPU {gpu.id}: VRAM voll -> GTT-Spillover ins System-RAM",
                    "VRAM-Auslastung >90% bei wachsendem GTT-Transfer ueber PCIe.",
                    {
                        "gpu": gpu.id,
                        "vram_used_mb": round((gpu.vram_used_bytes or 0) / (1024 * 1024), 1),
                        "gtt_used_mb": round((gpu.gtt_used_bytes or 0) / (1024 * 1024), 1),
                    },
                    "Batch-Groesse oder Modell-Quantisierung reduzieren.",
                )

        # 6. Network retransmits / drops
        if snap.network.tcp_retrans_per_sec >= 10.0:
            emit(
                "net_retrans",
                "warn",
                "NETWORK_TCP_RETRANSMITS",
                "Erhoehte TCP-Retransmits",
                f"{snap.network.tcp_retrans_per_sec:.1f} TCP-Retransmits/s (latenzkritisch fuer Marktdaten-Feeds & APIs).",
                {"retrans_per_sec": snap.network.tcp_retrans_per_sec},
                "Netzwerkpfad, DNS/Tailscale-MTU oder parallele Scraper-Verbindungslimits pruefen.",
            )

        return events

    def evaluate_smart(self, samples: list[NvmeSmartSample], iso_time: str, ts_utc: float) -> list[DiagnosisEvent]:
        events: list[DiagnosisEvent] = []
        for s in samples:
            if not s.available:
                continue
            if (s.media_errors or 0) > 0 or (s.critical_warning or 0) > 0:
                events.append(
                    DiagnosisEvent(
                        id=uuid.uuid4().hex[:12],
                        ts_utc=ts_utc,
                        iso_time=iso_time,
                        severity="critical",
                        code="SSD_MEDIA_OR_CRITICAL_ERROR",
                        title=f"{s.device}: SMART Media/Critical Warning!",
                        summary=f"media_errors={s.media_errors}, critical_warning={s.critical_warning}.",
                        evidence={"device": s.device, "media_errors": s.media_errors or 0},
                        recommendation="Sofort Backup ziehen und SSD auf Hardware-Defekt pruefen!",
                    )
                )
            if s.estimated_waf is not None and s.estimated_waf >= 2.5:
                events.append(
                    DiagnosisEvent(
                        id=uuid.uuid4().hex[:12],
                        ts_utc=ts_utc,
                        iso_time=iso_time,
                        severity="warn",
                        code="SSD_HIGH_WRITE_AMPLIFICATION",
                        title=f"{s.device}: Hohe Write Amplification (WAF={s.estimated_waf}x)",
                        summary=f"Der SSD-Controller schreibt {s.estimated_waf}x mehr Flash-Bytes als das OS anfordert.",
                        evidence={"device": s.device, "waf": s.estimated_waf},
                        recommendation="fstrim ausfuehren/pruefen und haeufige kleine Log-/SQLite-Updates buendeln.",
                    )
                )
        return events
