"""Tests for Parquet/DuckDB lake, Run A/B diff, Hardware-ROI, Spans, and AI Incident Bundle."""

from __future__ import annotations

import time

from inspector.advisor import build_hardware_roi_report, compare_runs, export_ai_incident_bundle
from inspector.config import InspectorConfig
from inspector.models import (
    AppSpan,
    BlockDeviceMetric,
    CpuMetrics,
    MemoryMetrics,
    NetworkSummary,
    PsiMetric,
    PsiMetrics,
    TelemetrySnapshot,
    WorkloadGroupMetric,
)
from inspector.storage_engine import TelemetryStore


def _make_snap(ts: float, cpu_pct: float, psi_io: float, agent_procs: int) -> TelemetrySnapshot:
    return TelemetrySnapshot(
        ts_utc=ts,
        iso_time="2026-12-06T12:00:00+00:00",
        interval_sec=1.0,
        cpu=CpuMetrics(
            total_pct=cpu_pct,
            user_pct=cpu_pct,
            system_pct=1.0,
            iowait_pct=0.5,
            irq_pct=0.0,
            steal_pct=0.0,
            max_core_pct=min(100.0, cpu_pct * 1.5),
            max_core_id=0,
            active_cores_gt70=2,
            load_1m=1.2,
            load_5m=1.0,
            load_15m=0.8,
            procs_running=2,
            procs_blocked=0,
            ctxt_switches_per_sec=1000.0,
            interrupts_per_sec=500.0,
        ),
        psi=PsiMetrics(io=PsiMetric(some_delta_pct=psi_io)),
        memory=MemoryMetrics(
            total_bytes=60 * 1024**3,
            available_bytes=40 * 1024**3,
            used_bytes=20 * 1024**3,
            used_pct=33.3,
            cached_bytes=12 * 1024**3,
            buffers_bytes=500 * 1024**2,
            slab_bytes=500 * 1024**2,
            dirty_bytes=50 * 1024**2,
            writeback_bytes=0,
            swap_total_bytes=8 * 1024**3,
            swap_used_bytes=0,
        ),
        storage=[
            BlockDeviceMetric(
                device="nvme0n1",
                model="Samsung SSD 9100 PRO 1TB",
                pcie_max_speed="32.0 GT/s PCIe",
                pcie_root_max_speed="16.0 GT/s PCIe",
                pcie_slot_bottleneck=True,
                read_mb_s=450.0,
                write_mb_s=120.0,
                read_iops=18000.0,
                write_iops=5000.0,
                queue_depth=4,
            )
        ],
        network=NetworkSummary(external_rx_mb_s=2.0, external_tx_mb_s=0.5),
        workload_groups=[
            WorkloadGroupMetric(
                group="research-agents",
                process_count=agent_procs,
                thread_count=agent_procs * 2,
                cpu_pct=cpu_pct * 0.6,
                rss_bytes=2 * 1024**3,
                read_mb_s=10.0,
                write_mb_s=20.0,
                nonvoluntary_ctx_s=5.0,
                ccd_spread=1,
            )
        ],
    )


def test_parquet_duckdb_roi_diff_and_bundle(tmp_path) -> None:
    cfg = InspectorConfig(data_dir=tmp_path, flush_batch_size=3, ring_buffer_size=50)
    store = TelemetryStore(cfg)

    base_ts = time.time() - 30.0
    r_a = store.start_run("Before-Optimization")
    for i in range(4):
        store.record_snapshot(_make_snap(base_ts + i, cpu_pct=45.0, psi_io=22.0, agent_procs=8))
    store.stop_run(r_a.run_id)

    r_b = store.start_run("After-Optimization")
    for i in range(4):
        store.record_snapshot(_make_snap(base_ts + 10 + i, cpu_pct=25.0, psi_io=4.0, agent_procs=4))
    store.stop_run(r_b.run_id)

    # Span enrichment
    sp = AppSpan(span_id="sp1", name="parquet_ingest", start_ts=base_ts + 10)
    store.record_span_start(sp)
    done_sp = store.record_span_end("sp1")
    assert done_sp is not None
    assert done_sp.efficiency_score is not None

    # DuckDB query + compaction
    rows = store.query_samples_duckdb(min_ts_utc=base_ts - 1.0, limit=20)
    assert len(rows) == 8
    cmp = store.compact_parquet("samples")
    assert cmp["files_before"] >= 1
    assert cmp["files_after"] == 1
    assert len(store.query_samples_duckdb(limit=20)) == 8

    # Run A/B Diff
    diff = compare_runs(store, r_a.run_id, r_b.run_id)
    assert "diff" in diff
    psi_row = next(r for r in diff["diff"] if r["metric"] == "avg_psi_io")
    assert psi_row["status"] == "improved"

    # Hardware ROI
    roi = build_hardware_roi_report(store, hours=24.0)
    assert roi["status"] == "ok"
    assert len(roi["verdicts"]) >= 3
    assert len(roi["scaling_curve"]) == 2

    # AI Incident Bundle
    bundle = export_ai_incident_bundle(store, minutes=5.0)
    assert "Bottleneck Inspector" in bundle["markdown"]
