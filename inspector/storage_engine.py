"""Parquet (zstd) telemetry lake, in-memory flight recorder, and DuckDB query layer."""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from inspector.config import InspectorConfig
from inspector.models import AppSpan, DiagnosisEvent, NvmeSmartSample, RunSession, TelemetrySnapshot


def _flatten_snapshot(s: TelemetrySnapshot) -> dict[str, Any]:
    """Flatten high-frequency telemetry fields for fast columnar DuckDB scans."""
    primary_blk = max(s.storage, key=lambda d: d.read_mb_s + d.write_mb_s, default=None)
    total_read_mb = sum(d.read_mb_s for d in s.storage)
    total_write_mb = sum(d.write_mb_s for d in s.storage)
    total_iops = sum(d.read_iops + d.write_iops for d in s.storage)
    max_qd = max((d.queue_depth for d in s.storage), default=0)
    max_disk_lat = max(
        (max(d.avg_read_latency_ms, d.avg_write_latency_ms, d.avg_flush_latency_ms) for d in s.storage),
        default=0.0,
    )
    max_nvme_temp = max((d.temp_c for d in s.storage if d.temp_c is not None), default=None)

    gpu0 = s.gpus[0] if s.gpus else None
    max_temp = max((t.temp_c for t in s.thermals), default=None)
    agent_groups = [g for g in s.workload_groups if g.group == "research-agents"]
    trading_groups = [g for g in s.workload_groups if g.group == "trading-core"]

    return {
        "ts_utc": s.ts_utc,
        "iso_time": s.iso_time,
        "run_id": s.run_id or "",
        "sampling_mode": s.sampling_mode,
        "interval_sec": s.interval_sec,
        "cpu_total_pct": s.cpu.total_pct,
        "cpu_user_pct": s.cpu.user_pct,
        "cpu_system_pct": s.cpu.system_pct,
        "cpu_iowait_pct": s.cpu.iowait_pct,
        "cpu_max_core_pct": s.cpu.max_core_pct,
        "cpu_active_cores_gt70": s.cpu.active_cores_gt70,
        "cpu_ctxt_s": s.cpu.ctxt_switches_per_sec,
        "cpu_power_w": s.cpu.package_power_watts,
        "psi_cpu_some": s.psi.cpu.some_delta_pct,
        "psi_mem_some": s.psi.memory.some_delta_pct,
        "psi_mem_full": s.psi.memory.full_delta_pct,
        "psi_io_some": s.psi.io.some_delta_pct,
        "psi_io_full": s.psi.io.full_delta_pct,
        "mem_used_bytes": s.memory.used_bytes,
        "mem_total_bytes": s.memory.total_bytes,
        "mem_used_pct": s.memory.used_pct,
        "mem_cached_bytes": s.memory.cached_bytes,
        "mem_dirty_bytes": s.memory.dirty_bytes,
        "mem_writeback_bytes": s.memory.writeback_bytes,
        "mem_major_faults_s": s.memory.major_faults_per_sec,
        "swap_used_bytes": s.memory.swap_used_bytes,
        "disk_read_mb_s": round(total_read_mb, 3),
        "disk_write_mb_s": round(total_write_mb, 3),
        "disk_iops": round(total_iops, 1),
        "disk_max_qd": max_qd,
        "disk_max_latency_ms": round(max_disk_lat, 3),
        "disk_primary": primary_blk.device if primary_blk else "",
        "disk_max_temp_c": max_nvme_temp,
        "net_ext_rx_mb_s": s.network.external_rx_mb_s,
        "net_ext_tx_mb_s": s.network.external_tx_mb_s,
        "net_loopback_mb_s": s.network.loopback_mb_s,
        "net_tcp_retrans_s": s.network.tcp_retrans_per_sec,
        "net_tcp_estab": s.network.tcp_established,
        "net_tcp_tw": s.network.tcp_time_wait,
        "gpu_busy_pct": gpu0.busy_pct if gpu0 else None,
        "gpu_vram_used_bytes": gpu0.vram_used_bytes if gpu0 else None,
        "gpu_gtt_used_bytes": gpu0.gtt_used_bytes if gpu0 else None,
        "gpu_temp_c": gpu0.temp_c if gpu0 else None,
        "max_temp_c": max_temp,
        "agent_procs": sum(g.process_count for g in agent_groups),
        "agent_cpu_pct": sum(g.cpu_pct for g in agent_groups),
        "trading_cpu_pct": sum(g.cpu_pct for g in trading_groups),
        "payload_json": s.model_dump_json() if s.sampling_mode == "burst" else "",
    }


class TelemetryStore:
    """Thread-safe flight recorder + zstd Parquet writer + DuckDB query interface."""

    def __init__(self, config: InspectorConfig) -> None:
        self.config = config
        self.config.ensure_dirs()
        self._lock = threading.RLock()
        self.ring: deque[TelemetrySnapshot] = deque(maxlen=config.ring_buffer_size)
        self.diagnoses_ring: deque[DiagnosisEvent] = deque(maxlen=400)
        self.latest_smart: dict[str, NvmeSmartSample] = {}
        self.active_spans: dict[str, AppSpan] = {}
        self.recent_spans: deque[AppSpan] = deque(maxlen=200)
        self._sample_buf: list[dict[str, Any]] = []
        self._diag_buf: list[dict[str, Any]] = []
        self._smart_buf: list[dict[str, Any]] = []
        self._span_buf: list[dict[str, Any]] = []
        self._runs_file = self.config.data_dir / "runs" / "runs.json"
        self._last_flush_ts = time.time()
        self.runs: dict[str, RunSession] = self._load_runs()
        self.active_run_id: str | None = self._find_active_run_id()

    def _load_runs(self) -> dict[str, RunSession]:
        if not self._runs_file.exists():
            return {}
        try:
            raw = json.loads(self._runs_file.read_text(encoding="utf-8"))
            return {k: RunSession.model_validate(v) for k, v in raw.items()}
        except (OSError, ValueError):
            return {}

    def _save_runs(self) -> None:
        data = {k: v.model_dump() for k, v in self.runs.items()}
        self._runs_file.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _find_active_run_id(self) -> str | None:
        for r in self.runs.values():
            if r.active:
                return r.run_id
        return None

    def start_run(self, label: str, notes: str = "") -> RunSession:
        with self._lock:
            now = time.time()
            if self.active_run_id and self.active_run_id in self.runs:
                prev = self.runs[self.active_run_id]
                prev.active = False
                prev.ended_ts = now
            rid = f"run-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
            session = RunSession(run_id=rid, label=label, started_ts=now, notes=notes, active=True)
            self.runs[rid] = session
            self.active_run_id = rid
            self._save_runs()
            return session

    def stop_run(self, run_id: str | None = None) -> RunSession | None:
        with self._lock:
            target = run_id or self.active_run_id
            if not target or target not in self.runs:
                return None
            sess = self.runs[target]
            sess.active = False
            sess.ended_ts = time.time()
            if self.active_run_id == target:
                self.active_run_id = None
            self._save_runs()
            self.flush()
            return sess

    def record_snapshot(self, snap: TelemetrySnapshot) -> None:
        with self._lock:
            snap.run_id = self.active_run_id
            if self.active_run_id and self.active_run_id in self.runs:
                self.runs[self.active_run_id].sample_count += 1
            self.ring.append(snap)
            self._sample_buf.append(_flatten_snapshot(snap))
            now = time.time()
            if len(self._sample_buf) >= self.config.flush_batch_size or (now - self._last_flush_ts) >= 60.0:
                self._flush_samples_locked()
                self._last_flush_ts = now

    def record_diagnoses(self, events: list[DiagnosisEvent]) -> None:
        if not events:
            return
        with self._lock:
            for ev in events:
                ev.run_id = self.active_run_id
                self.diagnoses_ring.append(ev)
                self._diag_buf.append(
                    {
                        "id": ev.id,
                        "ts_utc": ev.ts_utc,
                        "iso_time": ev.iso_time,
                        "run_id": ev.run_id or "",
                        "severity": ev.severity,
                        "code": ev.code,
                        "title": ev.title,
                        "summary": ev.summary,
                        "evidence_json": json.dumps(ev.evidence),
                        "recommendation": ev.recommendation,
                    }
                )
            if len(self._diag_buf) >= 10:
                self._flush_diagnoses_locked()

    def record_smart_samples(self, samples: list[NvmeSmartSample]) -> None:
        if not samples:
            return
        with self._lock:
            for s in samples:
                self.latest_smart[s.device] = s
                self._smart_buf.append(s.model_dump())
            self._flush_smart_locked()

    def record_span_start(self, span: AppSpan) -> AppSpan:
        with self._lock:
            self.active_spans[span.span_id] = span
            return span

    def record_span_end(
        self,
        span_id: str,
        status: str = "ok",
        tags: dict[str, str | float | int] | None = None,
    ) -> AppSpan | None:
        with self._lock:
            span = self.active_spans.pop(span_id, None)
            if span is None:
                return None
            now = time.time()
            span.end_ts = now
            span.duration_ms = round((now - span.start_ts) * 1000.0, 2)
            span.status = status  # type: ignore[assignment]
            if tags:
                span.tags.update(tags)
            self._enrich_span_from_ring_locked(span)
            self.recent_spans.append(span)
            self._span_buf.append(
                {
                    "span_id": span.span_id,
                    "name": span.name,
                    "app": span.app,
                    "workload_group": span.workload_group,
                    "start_ts": span.start_ts,
                    "end_ts": span.end_ts,
                    "duration_ms": span.duration_ms,
                    "status": span.status,
                    "tags_json": json.dumps(span.tags),
                    "efficiency_score": span.efficiency_score,
                    "bottleneck_summary": span.bottleneck_summary or "",
                }
            )
            self._flush_spans_locked()
            return span

    def _enrich_span_from_ring_locked(self, span: AppSpan) -> None:
        window = [
            s
            for s in self.ring
            if s.ts_utc >= span.start_ts - 0.5 and s.ts_utc <= (span.end_ts or time.time()) + 0.2
        ]
        if not window:
            span.efficiency_score = 100.0
            span.bottleneck_summary = "Keine System-Stalls im Zeitfenster beobachtet."
            return
        max_io_psi = max(s.psi.io.some_delta_pct for s in window)
        max_cpu_psi = max(s.psi.cpu.some_delta_pct for s in window)
        max_mem_psi = max(s.psi.memory.some_delta_pct for s in window)
        avg_cpu = sum(s.cpu.total_pct for s in window) / len(window)
        max_core = max(s.cpu.max_core_pct for s in window)
        peak_io_mb = max(sum(d.read_mb_s + d.write_mb_s for d in s.storage) for s in window)

        penalty = min(85.0, max_io_psi * 0.8 + max_cpu_psi * 0.7 + max_mem_psi * 1.2)
        if max_core > 92.0 and avg_cpu < 20.0:
            penalty += 15.0
        span.efficiency_score = round(max(5.0, 100.0 - penalty), 1)

        if max_io_psi > 15.0:
            span.bottleneck_summary = f"IO-Bound: PSI IO Peak {max_io_psi:.1f}%, Disk Peak {peak_io_mb:.1f} MB/s"
        elif max_mem_psi > 8.0:
            span.bottleneck_summary = f"Memory-Stall: PSI Mem Peak {max_mem_psi:.1f}%"
        elif max_core > 92.0 and avg_cpu < 20.0:
            span.bottleneck_summary = f"Single-Thread/GIL-Limit: 1 Core {max_core:.1f}%, Gesamt-CPU {avg_cpu:.1f}%"
        elif max_cpu_psi > 15.0:
            span.bottleneck_summary = f"CPU-Contention: PSI CPU Peak {max_cpu_psi:.1f}%"
        else:
            span.bottleneck_summary = f"Effizient: CPU Ø {avg_cpu:.1f}%, Disk Peak {peak_io_mb:.1f} MB/s"

    @staticmethod
    def _write_parquet(rows: list[dict[str, Any]], out_path: Path) -> None:
        if not rows:
            return
        out_path.parent.mkdir(parents=True, exist_ok=True)
        table = pa.Table.from_pylist(rows)
        pq.write_table(table, out_path, compression="zstd")

    def _flush_samples_locked(self) -> None:
        if not self._sample_buf:
            return
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        fname = f"part-{int(time.time())}-{uuid.uuid4().hex[:8]}.parquet"
        self._write_parquet(self._sample_buf, self.config.data_dir / "samples" / f"date={day}" / fname)
        self._sample_buf.clear()

    def _flush_diagnoses_locked(self) -> None:
        if not self._diag_buf:
            return
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        fname = f"part-{int(time.time())}-{uuid.uuid4().hex[:8]}.parquet"
        self._write_parquet(self._diag_buf, self.config.data_dir / "diagnoses" / f"date={day}" / fname)
        self._diag_buf.clear()

    def _flush_smart_locked(self) -> None:
        if not self._smart_buf:
            return
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        fname = f"smart-{int(time.time())}-{uuid.uuid4().hex[:8]}.parquet"
        self._write_parquet(self._smart_buf, self.config.data_dir / "smart" / f"date={day}" / fname)
        self._smart_buf.clear()

    def _flush_spans_locked(self) -> None:
        if not self._span_buf:
            return
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        fname = f"spans-{int(time.time())}-{uuid.uuid4().hex[:8]}.parquet"
        self._write_parquet(self._span_buf, self.config.data_dir / "spans" / f"date={day}" / fname)
        self._span_buf.clear()

    def flush(self) -> None:
        with self._lock:
            self._flush_samples_locked()
            self._flush_diagnoses_locked()
            self._flush_smart_locked()
            self._flush_spans_locked()
            if self.runs:
                self._save_runs()

    def latest_snapshot(self) -> TelemetrySnapshot | None:
        with self._lock:
            return self.ring[-1] if self.ring else None

    def recent_snapshots(self, limit: int = 120) -> list[TelemetrySnapshot]:
        with self._lock:
            items = list(self.ring)
            return items[-limit:]

    def recent_diagnoses(self, limit: int = 100) -> list[DiagnosisEvent]:
        with self._lock:
            items = list(self.diagnoses_ring)
            return items[-limit:][::-1]

    def list_active_spans(self) -> list[AppSpan]:
        with self._lock:
            return list(self.active_spans.values())

    def list_recent_spans(self, limit: int = 50) -> list[AppSpan]:
        with self._lock:
            items = list(self.recent_spans)
            return items[-limit:][::-1]

    def list_runs(self) -> tuple[str | None, list[RunSession]]:
        with self._lock:
            runs = sorted(self.runs.values(), key=lambda r: r.started_ts, reverse=True)
            return self.active_run_id, runs

    def _glob_parquet(self, subdir: str) -> list[str]:
        base = self.config.data_dir / subdir
        if not base.exists():
            return []
        return sorted(str(p) for p in base.rglob("*.parquet"))

    def storage_stats(self) -> dict[str, Any]:
        """Report Parquet file counts and compressed disk footprint per telemetry table."""
        tables: dict[str, dict[str, Any]] = {}
        total_bytes = 0
        total_files = 0
        for sub in ("samples", "smart", "diagnoses", "spans"):
            files = [Path(p) for p in self._glob_parquet(sub)]
            sz = sum(f.stat().st_size for f in files if f.exists())
            total_bytes += sz
            total_files += len(files)
            tables[sub] = {"files": len(files), "bytes": sz, "mb": round(sz / (1024 * 1024), 3)}
        return {
            "data_dir": str(self.config.data_dir),
            "total_files": total_files,
            "total_mb": round(total_bytes / (1024 * 1024), 3),
            "tables": tables,
        }

    def compact_parquet(self, subdir: str = "samples") -> dict[str, Any]:
        """Merge small part-*.parquet files per date partition into single compacted zstd Parquet files."""
        self.flush()
        base = self.config.data_dir / subdir
        if not base.exists():
            return {"subdir": subdir, "partitions_compacted": 0, "files_before": 0, "files_after": 0}
        files_before = 0
        files_after = 0
        compacted_parts = 0
        for part_dir in sorted(base.glob("date=*")):
            if not part_dir.is_dir():
                continue
            parts = sorted(part_dir.glob("*.parquet"))
            files_before += len(parts)
            if len(parts) <= 1:
                files_after += len(parts)
                continue
            out_file = part_dir / f"compacted-{int(time.time())}-{uuid.uuid4().hex[:6]}.parquet"
            order_col = "start_ts" if subdir == "spans" else "ts_utc"
            con = duckdb.connect(":memory:")
            try:
                con.execute(
                    f"COPY (SELECT * FROM read_parquet(?, union_by_name=true) ORDER BY {order_col} ASC) "
                    f"TO '{out_file}' (FORMAT PARQUET, COMPRESSION ZSTD)",
                    [[str(p) for p in parts]],
                )
            finally:
                con.close()
            if out_file.exists() and out_file.stat().st_size > 0:
                for old in parts:
                    old.unlink(missing_ok=True)
                compacted_parts += 1
                files_after += 1
            else:
                files_after += len(parts)
        return {
            "subdir": subdir,
            "partitions_compacted": compacted_parts,
            "files_before": files_before,
            "files_after": files_after,
        }

    def query_samples_duckdb(self, min_ts_utc: float | None = None, limit: int = 500) -> list[dict[str, Any]]:
        """Query persisted + buffered samples via DuckDB with bound parameters."""
        self.flush()
        files = self._glob_parquet("samples")
        if not files:
            return []
        con = duckdb.connect(":memory:")
        try:
            if min_ts_utc is not None:
                cur = con.execute(
                    """
                    SELECT ts_utc, iso_time, run_id, sampling_mode, cpu_total_pct, cpu_max_core_pct,
                           cpu_iowait_pct, psi_cpu_some, psi_mem_some, psi_io_some, psi_io_full,
                           mem_used_pct, mem_dirty_bytes, disk_read_mb_s, disk_write_mb_s,
                           disk_iops, disk_max_qd, disk_max_latency_ms, net_ext_rx_mb_s,
                           net_ext_tx_mb_s, net_tcp_retrans_s, gpu_busy_pct, agent_procs
                    FROM read_parquet(?, union_by_name=true)
                    WHERE ts_utc >= ?
                    ORDER BY ts_utc DESC
                    LIMIT ?
                    """,
                    [files, min_ts_utc, limit],
                )
            else:
                cur = con.execute(
                    """
                    SELECT ts_utc, iso_time, run_id, sampling_mode, cpu_total_pct, cpu_max_core_pct,
                           cpu_iowait_pct, psi_cpu_some, psi_mem_some, psi_io_some, psi_io_full,
                           mem_used_pct, mem_dirty_bytes, disk_read_mb_s, disk_write_mb_s,
                           disk_iops, disk_max_qd, disk_max_latency_ms, net_ext_rx_mb_s,
                           net_ext_tx_mb_s, net_tcp_retrans_s, gpu_busy_pct, agent_procs
                    FROM read_parquet(?, union_by_name=true)
                    ORDER BY ts_utc DESC
                    LIMIT ?
                    """,
                    [files, limit],
                )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]
        finally:
            con.close()

    def query_smart_history(self, limit: int = 200) -> list[dict[str, Any]]:
        self.flush()
        files = self._glob_parquet("smart")
        if not files:
            return [s.model_dump() for s in self.latest_smart.values()]
        con = duckdb.connect(":memory:")
        try:
            cur = con.execute(
                """
                SELECT * FROM read_parquet(?, union_by_name=true)
                ORDER BY ts_utc DESC
                LIMIT ?
                """,
                [files, limit],
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]
        finally:
            con.close()

    def query_run_summary(self, run_id: str) -> dict[str, Any] | None:
        self.flush()
        files = self._glob_parquet("samples")
        if not files:
            return None
        con = duckdb.connect(":memory:")
        try:
            row = con.execute(
                """
                SELECT
                    COUNT(*) AS samples,
                    MIN(ts_utc) AS start_ts,
                    MAX(ts_utc) AS end_ts,
                    AVG(cpu_total_pct) AS avg_cpu_pct,
                    MAX(cpu_max_core_pct) AS peak_single_core_pct,
                    AVG(psi_cpu_some) AS avg_psi_cpu,
                    AVG(psi_io_some) AS avg_psi_io,
                    MAX(psi_io_some) AS peak_psi_io,
                    AVG(mem_used_bytes) / (1024*1024*1024.0) AS avg_ram_gb,
                    MAX(mem_used_bytes) / (1024*1024*1024.0) AS peak_ram_gb,
                    AVG(disk_read_mb_s + disk_write_mb_s) AS avg_disk_mb_s,
                    MAX(disk_read_mb_s + disk_write_mb_s) AS peak_disk_mb_s,
                    AVG(disk_iops) AS avg_iops,
                    MAX(disk_iops) AS peak_iops,
                    MAX(disk_max_latency_ms) AS peak_disk_latency_ms,
                    AVG(net_ext_rx_mb_s + net_ext_tx_mb_s) AS avg_net_mb_s,
                    SUM(net_tcp_retrans_s * interval_sec) AS est_retransmits
                FROM read_parquet(?, union_by_name=true)
                WHERE run_id = ?
                """,
                [files, run_id],
            ).fetchone()
            if not row or row[0] == 0:
                return None
            keys = [
                "samples", "start_ts", "end_ts", "avg_cpu_pct", "peak_single_core_pct",
                "avg_psi_cpu", "avg_psi_io", "peak_psi_io", "avg_ram_gb", "peak_ram_gb",
                "avg_disk_mb_s", "peak_disk_mb_s", "avg_iops", "peak_iops",
                "peak_disk_latency_ms", "avg_net_mb_s", "est_retransmits",
            ]
            res = dict(zip(keys, row, strict=False))
            res["run_id"] = run_id
            res["wall_sec"] = round((res["end_ts"] or 0) - (res["start_ts"] or 0), 2)
            return res
        finally:
            con.close()
