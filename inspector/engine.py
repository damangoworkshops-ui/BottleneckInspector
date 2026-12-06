"""Async adaptive telemetry engine orchestrating collectors, diagnosis, storage, and WS subscribers."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import time
from datetime import UTC, datetime
from typing import Any

from inspector.collectors import (
    AcceleratorCollector,
    CpuCollector,
    MemoryCollector,
    NetworkCollector,
    NvmeHealthCollector,
    ProcessCollector,
    PsiCollector,
    StorageCollector,
    ThermalCollector,
)
from inspector.config import InspectorConfig
from inspector.diagnoser import BottleneckDiagnoser
from inspector.models import NvmeSmartSample, TelemetrySnapshot
from inspector.storage_engine import TelemetryStore


class InspectorEngine:
    """Coordinates zero-spawn kernel sampling, adaptive burst mode, SMART wear checks, and WS broadcast."""

    def __init__(self, config: InspectorConfig | None = None) -> None:
        self.config = config or InspectorConfig()
        self.store = TelemetryStore(self.config)
        self.diagnoser = BottleneckDiagnoser()

        self.cpu = CpuCollector()
        self.psi = PsiCollector()
        self.memory = MemoryCollector()
        self.storage = StorageCollector()
        self.network = NetworkCollector()
        self.accelerators = AcceleratorCollector()
        self.thermals = ThermalCollector()
        self.processes = ProcessCollector(self.config.workload_rules, self.cpu._core_l3_domain)
        self.nvme_health = NvmeHealthCollector()

        self._last_sample_monotonic: float | None = None
        self._last_proc_monotonic: float = 0.0
        self._cached_top_procs: list[Any] = []
        self._cached_wl_groups: list[Any] = []
        self._burst_until: float = 0.0
        self._last_smart_check: float = 0.0
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._last_notify_by_code: dict[str, float] = {}

    def warmup(self) -> None:
        """Prime delta-based counters before first real sample."""
        self.collect_once(record=False)
        self._last_sample_monotonic = time.monotonic()

    def collect_once(self, record: bool = True, sampling_mode: str = "normal") -> TelemetrySnapshot:
        now_mono = time.monotonic()
        dt = max(0.05, now_mono - self._last_sample_monotonic) if self._last_sample_monotonic else 1.0
        self._last_sample_monotonic = now_mono

        now_utc = time.time()
        iso = datetime.now(UTC).isoformat()

        cpu_m = self.cpu.sample(dt)
        psi_m = self.psi.sample(dt)
        mem_m = self.memory.sample(dt)
        blk_m = self.storage.sample(dt)
        net_m = self.network.sample(dt)
        gpus_m, npu_m = self.accelerators.sample()
        therm_m = self.thermals.sample()
        # Process scan (/proc/<pid>/*) capped to >= 1.0s to keep 100ms burst mode <2% CPU
        if not self._cached_top_procs or (now_mono - self._last_proc_monotonic) >= 1.0 or not record:
            proc_dt = max(0.05, now_mono - self._last_proc_monotonic) if self._last_proc_monotonic else dt
            self._cached_top_procs, self._cached_wl_groups = self.processes.sample(
                proc_dt, limit=self.config.top_processes_limit
            )
            self._last_proc_monotonic = now_mono
        top_procs, wl_groups = self._cached_top_procs, self._cached_wl_groups

        snap = TelemetrySnapshot(
            ts_utc=now_utc,
            iso_time=iso,
            sampling_mode=sampling_mode,  # type: ignore[arg-type]
            interval_sec=round(dt, 3),
            cpu=cpu_m,
            psi=psi_m,
            memory=mem_m,
            storage=blk_m,
            network=net_m,
            gpus=gpus_m,
            npu=npu_m,
            thermals=therm_m,
            top_processes=top_procs,
            workload_groups=wl_groups,
        )

        if record:
            self.store.record_snapshot(snap)
            diags = self.diagnoser.evaluate(snap)
            if diags:
                self.store.record_diagnoses(diags)
                self._maybe_notify_critical(diags)
            if self.diagnoser.should_burst(snap) or self.store.list_active_spans():
                self._burst_until = max(self._burst_until, now_mono + self.config.burst_duration_sec)
        return snap

    def _maybe_notify_critical(self, diags: list[Any]) -> None:
        if not self.config.desktop_notifications:
            return
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            return
        notify_bin = shutil.which("notify-send")
        if not notify_bin:
            return
        now = time.monotonic()
        for d in diags:
            if d.severity != "critical":
                continue
            prev = self._last_notify_by_code.get(d.code, 0.0)
            if (now - prev) < 120.0:
                continue
            self._last_notify_by_code[d.code] = now
            with contextlib.suppress(OSError):
                subprocess.Popen(
                    [notify_bin, "-u", "critical", f"Bottleneck Inspector: {d.title}", d.summary],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )

    def trigger_smart_sample(self) -> list[NvmeSmartSample]:
        samples = self.nvme_health.sample_all()
        self.store.record_smart_samples(samples)
        if samples:
            diags = self.diagnoser.evaluate_smart(
                samples,
                iso_time=samples[0].iso_time,
                ts_utc=samples[0].ts_utc,
            )
            if diags:
                self.store.record_diagnoses(diags)
        self._last_smart_check = time.monotonic()
        return samples

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=16)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def _broadcast(self, payload: dict[str, Any]) -> None:
        for q in list(self._subscribers):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(payload)

    async def start(self) -> None:
        self._stop_event.clear()
        await asyncio.to_thread(self.warmup)
        await asyncio.to_thread(self.trigger_smart_sample)
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self.store.flush()

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            now_mono = time.monotonic()
            in_burst = now_mono < self._burst_until
            mode = "burst" if in_burst else "normal"
            interval = self.config.burst_interval_sec if in_burst else self.config.base_interval_sec

            snap = await asyncio.to_thread(self.collect_once, True, mode)

            if (now_mono - self._last_smart_check) >= self.config.smart_interval_sec:
                await asyncio.to_thread(self.trigger_smart_sample)

            self._broadcast(
                {
                    "type": "telemetry",
                    "snapshot": snap.model_dump(),
                    "diagnoses": [d.model_dump() for d in self.store.recent_diagnoses(limit=25)],
                    "active_run_id": self.store.active_run_id,
                    "active_spans": [sp.model_dump() for sp in self.store.list_active_spans()],
                    "recent_spans": [sp.model_dump() for sp in self.store.list_recent_spans(limit=15)],
                }
            )

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except TimeoutError:
                continue
