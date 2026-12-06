"""Tests for automated bottleneck & noisy-neighbor diagnosis rules."""

from __future__ import annotations

import time

from inspector.diagnoser import BottleneckDiagnoser
from inspector.models import (
    BlockDeviceMetric,
    CpuCoreMetric,
    CpuDomainSummary,
    CpuMetrics,
    GpuMetric,
    MemoryMetrics,
    NetworkSummary,
    NvmeSmartSample,
    PsiMetric,
    PsiMetrics,
    TelemetrySnapshot,
    WorkloadGroupMetric,
)


def _base_snap() -> TelemetrySnapshot:
    return TelemetrySnapshot(
        ts_utc=time.time(),
        iso_time="2026-12-06T12:00:00+00:00",
        interval_sec=1.0,
        cpu=CpuMetrics(
            total_pct=12.0,
            user_pct=10.0,
            system_pct=2.0,
            iowait_pct=0.0,
            irq_pct=0.0,
            steal_pct=0.0,
            max_core_pct=20.0,
            max_core_id=0,
            active_cores_gt70=0,
            load_1m=1.0,
            load_5m=0.8,
            load_15m=0.5,
            procs_running=2,
            procs_blocked=0,
            ctxt_switches_per_sec=1200.0,
            interrupts_per_sec=800.0,
            per_core=[CpuCoreMetric(core_id=0, l3_domain=0, usage_pct=20.0, user_pct=18.0, system_pct=2.0, iowait_pct=0.0)],
            ccd_domains=[
                CpuDomainSummary(domain_id=0, cores=[0, 1], avg_usage_pct=10.0, max_usage_pct=20.0),
                CpuDomainSummary(domain_id=1, cores=[2, 3], avg_usage_pct=5.0, max_usage_pct=10.0),
            ],
        ),
        psi=PsiMetrics(),
        memory=MemoryMetrics(
            total_bytes=64 * 1024**3,
            available_bytes=48 * 1024**3,
            used_bytes=16 * 1024**3,
            used_pct=25.0,
            cached_bytes=8 * 1024**3,
            buffers_bytes=512 * 1024**2,
            slab_bytes=512 * 1024**2,
            dirty_bytes=10 * 1024**2,
            writeback_bytes=0,
            swap_total_bytes=8 * 1024**3,
            swap_used_bytes=0,
        ),
        network=NetworkSummary(),
    )


def test_detects_single_thread_and_noisy_neighbor_and_pcie() -> None:
    diag = BottleneckDiagnoser(cooldown_sec=60.0)
    snap = _base_snap()
    snap.cpu.max_core_pct = 98.5
    snap.cpu.max_core_id = 4
    snap.cpu.active_cores_gt70 = 1
    snap.psi = PsiMetrics(io=PsiMetric(some_delta_pct=24.0, full_delta_pct=6.0))
    snap.storage = [
        BlockDeviceMetric(
            device="nvme0n1",
            model="Samsung SSD 9100 PRO 1TB",
            pcie_max_speed="32.0 GT/s PCIe",
            pcie_root_max_speed="16.0 GT/s PCIe",
            pcie_slot_bottleneck=True,
            avg_write_latency_ms=28.0,
            queue_depth=40,
        )
    ]
    snap.gpus = [
        GpuMetric(
            id="card1",
            vendor="AMD",
            name="AMD",
            driver="amdgpu",
            vram_total_bytes=1024**3,
            vram_used_bytes=int(0.95 * 1024**3),
            gtt_used_bytes=512 * 1024**2,
            vram_spillover=True,
        )
    ]
    snap.workload_groups = [
        WorkloadGroupMetric(
            group="trading-core", process_count=1, thread_count=4, cpu_pct=18.0,
            rss_bytes=500_000_000, read_mb_s=0.1, write_mb_s=0.1, nonvoluntary_ctx_s=2.0, ccd_spread=2,
        ),
        WorkloadGroupMetric(
            group="research-agents", process_count=6, thread_count=24, cpu_pct=260.0,
            rss_bytes=4_000_000_000, read_mb_s=12.0, write_mb_s=120.0, nonvoluntary_ctx_s=90.0, ccd_spread=2,
        ),
    ]

    assert diag.should_burst(snap) is True
    events = diag.evaluate(snap)
    codes = {e.code for e in events}
    assert "SINGLE_THREAD_GIL_LIMIT" in codes
    assert "PSI_IO_STALL" in codes
    assert "PCIE_SLOT_CAP" in codes
    assert "NVME_QUEUE_OR_SYNC_STALL" in codes
    assert "VRAM_GTT_SPILLOVER" in codes
    assert "NOISY_NEIGHBOR" in codes
    assert "CROSS_CCD_SPREAD" in codes


def test_detects_smart_waf_and_media_errors() -> None:
    diag = BottleneckDiagnoser()
    smart = [
        NvmeSmartSample(
            ts_utc=time.time(),
            iso_time="2026-12-06T12:00:00+00:00",
            device="nvme0",
            model="Samsung",
            source="nvme-cli",
            available=True,
            media_errors=1,
            estimated_waf=3.4,
        )
    ]
    events = diag.evaluate_smart(smart, iso_time=smart[0].iso_time, ts_utc=smart[0].ts_utc)
    codes = {e.code for e in events}
    assert "SSD_MEDIA_OR_CRITICAL_ERROR" in codes
    assert "SSD_HIGH_WRITE_AMPLIFICATION" in codes
