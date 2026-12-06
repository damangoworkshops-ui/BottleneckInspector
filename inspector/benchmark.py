"""Built-in Hardware & Concurrency Benchmark Suite (CrystalDiskMark-style, Cinebench-style, RAM STREAM, Agent Stress)."""

from __future__ import annotations

import hashlib
import json
import mmap
import os
import random
import threading
import time
import uuid
import zlib
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from inspector.models import AppSpan
from inspector.storage_engine import TelemetryStore


def _cpu_burn_worker(duration_sec: float) -> int:
    """Top-level GIL-free native C-kernel compute worker (SHA-256 + zlib + float loop)."""
    payload = bytearray(os.urandom(65536))
    end = time.perf_counter() + duration_sec
    ops = 0
    while time.perf_counter() < end:
        h = hashlib.sha256(payload).digest()
        payload[:32] = h
        _ = zlib.compress(payload[:8192], level=1)
        ops += 1
    return ops


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int((pct / 100.0) * (len(s) - 1))))
    return s[idx]


def _open_direct_or_fallback(path: Path, flags: int) -> tuple[int, bool]:
    """Open file with O_DIRECT when supported by the filesystem, else fall back cleanly."""
    o_direct = getattr(os, "O_DIRECT", 0)
    if o_direct:
        try:
            fd = os.open(path, flags | o_direct, 0o600)
            return fd, True
        except OSError:
            pass
    fd = os.open(path, flags, 0o600)
    return fd, False


def _aligned_buffer(size: int, pattern: bytes = b"\xA5") -> mmap.mmap:
    """Allocate a page-aligned buffer compatible with Linux O_DIRECT."""
    buf = mmap.mmap(-1, size)
    buf.write((pattern * (size // len(pattern) + 1))[:size])
    buf.seek(0)
    return buf


def run_storage_cdm(
    target_dir: Path,
    file_size_mb: int = 128,
    rnd_seconds: float = 1.5,
) -> dict[str, Any]:
    """CrystalDiskMark-style NVMe/SSD benchmark (SEQ1M Q8T1, SEQ1M Q1T1, RND4K Q32, RND4K Q1)."""
    target_dir.mkdir(parents=True, exist_ok=True)
    test_file = target_dir / f".inspector-cdm-{uuid.uuid4().hex[:8]}.bin"
    total_bytes = max(32, file_size_mb) * 1024 * 1024
    block_1m = 1024 * 1024
    block_4k = 4096
    num_1m = total_bytes // block_1m
    max_4k_offset_idx = (total_bytes // block_4k) - 1

    direct_io = False
    try:
        # 1. Prepare file with SEQ1M Q1T1 Write
        buf_1m = _aligned_buffer(block_1m, b"BINSPECT")
        try:
            fd, direct_io = _open_direct_or_fallback(test_file, os.O_CREAT | os.O_WRONLY | os.O_TRUNC)
            try:
                t0 = time.perf_counter()
                for _ in range(num_1m):
                    os.write(fd, buf_1m)
                if not direct_io:
                    os.fsync(fd)
                t_seq_q1_w = max(1e-6, time.perf_counter() - t0)
            finally:
                os.close(fd)

            # 2. SEQ1M Q1T1 Read (using preadv/readv into page-aligned mmap buffer for O_DIRECT)
            read_buf_1m = _aligned_buffer(block_1m, b"\x00")
            try:
                fd, _ = _open_direct_or_fallback(test_file, os.O_RDONLY)
                try:
                    t0 = time.perf_counter()
                    for _ in range(num_1m):
                        _ = os.readv(fd, [read_buf_1m])
                    t_seq_q1_r = max(1e-6, time.perf_counter() - t0)
                finally:
                    os.close(fd)
            finally:
                read_buf_1m.close()
        finally:
            buf_1m.close()

        # 3. SEQ1M Q8T1 (8 parallel workers writing/reading partitioned regions)
        def _seq_worker(worker_id: int, write_mode: bool) -> int:
            chunk_blocks = max(4, num_1m // 8)
            start_off = (worker_id * chunk_blocks) % num_1m * block_1m
            buf = _aligned_buffer(block_1m, b"Q8T1DATA" if write_mode else b"\x00")
            flags = os.O_WRONLY if write_mode else os.O_RDONLY
            wfd, is_dir = _open_direct_or_fallback(test_file, flags)
            done_bytes = 0
            try:
                for b in range(chunk_blocks):
                    off = (start_off + b * block_1m) % total_bytes
                    if write_mode:
                        os.pwrite(wfd, buf, off)
                    else:
                        _ = os.preadv(wfd, [buf], off)
                    done_bytes += block_1m
                if write_mode and not is_dir:
                    os.fsync(wfd)
            finally:
                os.close(wfd)
                buf.close()
            return done_bytes

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as pool:
            w8_bytes = sum(pool.map(lambda i: _seq_worker(i, True), range(8)))
        t_seq_q8_w = max(1e-6, time.perf_counter() - t0)

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as pool:
            r8_bytes = sum(pool.map(lambda i: _seq_worker(i, False), range(8)))
        t_seq_q8_r = max(1e-6, time.perf_counter() - t0)

        # 4. RND4K Q1T1 Read & Write (real QD1 latency!)
        buf_4k = _aligned_buffer(block_4k, b"4KIO")
        rbuf_4k = _aligned_buffer(block_4k, b"\x00")
        rng = random.Random(42)
        try:
            fd_rw, is_dir_4k = _open_direct_or_fallback(test_file, os.O_RDWR)
            try:
                r_lats: list[float] = []
                deadline = time.perf_counter() + rnd_seconds
                while time.perf_counter() < deadline:
                    off = rng.randint(0, max_4k_offset_idx) * block_4k
                    ts = time.perf_counter()
                    _ = os.preadv(fd_rw, [rbuf_4k], off)
                    r_lats.append((time.perf_counter() - ts) * 1000.0)

                w_lats: list[float] = []
                deadline = time.perf_counter() + min(rnd_seconds, 1.0)
                while time.perf_counter() < deadline:
                    off = rng.randint(0, max_4k_offset_idx) * block_4k
                    ts = time.perf_counter()
                    os.pwrite(fd_rw, buf_4k, off)
                    if not is_dir_4k:
                        os.fdatasync(fd_rw)
                    w_lats.append((time.perf_counter() - ts) * 1000.0)
            finally:
                os.close(fd_rw)
        finally:
            buf_4k.close()
            rbuf_4k.close()

        # 5. RND4K Q32 (8 parallel threads hammering 4K random offsets)
        def _rnd4k_worker(write_mode: bool, dur: float) -> tuple[int, list[float]]:
            local_rng = random.Random(threading.get_ident())
            buf = _aligned_buffer(block_4k, b"R32" if write_mode else b"\x00")
            flags = os.O_WRONLY if write_mode else os.O_RDONLY
            fd, is_dir = _open_direct_or_fallback(test_file, flags)
            lats: list[float] = []
            ops = 0
            end_t = time.perf_counter() + dur
            try:
                while time.perf_counter() < end_t:
                    off = local_rng.randint(0, max_4k_offset_idx) * block_4k
                    ts = time.perf_counter()
                    if write_mode:
                        os.pwrite(fd, buf, off)
                        if not is_dir and ops % 8 == 0:
                            os.fdatasync(fd)
                    else:
                        _ = os.preadv(fd, [buf], off)
                    lats.append((time.perf_counter() - ts) * 1000.0)
                    ops += 1
            finally:
                os.close(fd)
                buf.close()
            return ops, lats

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as pool:
            res_r32 = list(pool.map(lambda _: _rnd4k_worker(False, rnd_seconds), range(8)))
        dur_r32 = max(1e-6, time.perf_counter() - t0)
        r32_ops = sum(r[0] for r in res_r32)
        r32_lats = [x for r in res_r32 for x in r[1]]

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as pool:
            res_w32 = list(pool.map(lambda _: _rnd4k_worker(True, min(rnd_seconds, 1.2)), range(8)))
        dur_w32 = max(1e-6, time.perf_counter() - t0)
        w32_ops = sum(r[0] for r in res_w32)
        w32_lats = [x for r in res_w32 for x in r[1]]

        total_mb = total_bytes / (1024 * 1024)
        return {
            "target_dir": str(target_dir),
            "file_size_mb": file_size_mb,
            "direct_io": direct_io,
            "profiles": {
                "SEQ1M_Q8T1": {
                    "read_mb_s": round((r8_bytes / (1024 * 1024)) / t_seq_q8_r, 1),
                    "write_mb_s": round((w8_bytes / (1024 * 1024)) / t_seq_q8_w, 1),
                },
                "SEQ1M_Q1T1": {
                    "read_mb_s": round(total_mb / t_seq_q1_r, 1),
                    "write_mb_s": round(total_mb / t_seq_q1_w, 1),
                },
                "RND4K_Q32": {
                    "read_iops": round(r32_ops / dur_r32, 0),
                    "read_mb_s": round((r32_ops * 4096 / (1024 * 1024)) / dur_r32, 1),
                    "read_p99_ms": round(_percentile(r32_lats, 99), 3),
                    "write_iops": round(w32_ops / dur_w32, 0),
                    "write_mb_s": round((w32_ops * 4096 / (1024 * 1024)) / dur_w32, 1),
                    "write_p99_ms": round(_percentile(w32_lats, 99), 3),
                },
                "RND4K_Q1T1": {
                    "read_iops": round(len(r_lats) / max(1e-6, sum(r_lats) / 1000.0), 0),
                    "read_avg_ms": round(sum(r_lats) / max(1, len(r_lats)), 3),
                    "read_p99_ms": round(_percentile(r_lats, 99), 3),
                    "write_iops": round(len(w_lats) / max(1e-6, sum(w_lats) / 1000.0), 0),
                    "write_avg_ms": round(sum(w_lats) / max(1, len(w_lats)), 3),
                    "write_p99_ms": round(_percentile(w_lats, 99), 3),
                },
            },
        }
    finally:
        if test_file.exists():
            test_file.unlink(missing_ok=True)


def run_cpu_cinebench(duration_sec: float = 2.0) -> dict[str, Any]:
    """Cinebench-style Single-Core vs Multi-Core benchmark using GIL-free native compute kernels."""
    cores = os.cpu_count() or 1
    # Single-core
    t0 = time.perf_counter()
    single_ops = _cpu_burn_worker(duration_sec)
    t_single = max(1e-6, time.perf_counter() - t0)
    single_rate = single_ops / t_single

    # Multi-core across all logical CPUs
    t0 = time.perf_counter()
    with ProcessPoolExecutor(max_workers=cores) as pool:
        multi_ops = sum(pool.map(_cpu_burn_worker, [duration_sec] * cores))
    t_multi = max(1e-6, time.perf_counter() - t0)
    multi_rate = multi_ops / t_multi

    # Normalized points (baseline 1000 pts ~ 1000 ops/s single core)
    single_pts = round(single_rate * 0.5, 0)
    multi_pts = round(multi_rate * 0.5, 0)
    mp_ratio = round(multi_rate / max(1e-6, single_rate), 2)

    return {
        "logical_cores": cores,
        "duration_sec": duration_sec,
        "single_core_pts": int(single_pts),
        "multi_core_pts": int(multi_pts),
        "mp_scaling_ratio": mp_ratio,
        "scaling_efficiency_pct": round(100.0 * mp_ratio / cores, 1),
    }


def run_memory_stream(buffer_mb: int = 256) -> dict[str, Any]:
    """AIDA64/STREAM-style sequential RAM bandwidth benchmark exceeding L3 cache."""
    size = max(64, buffer_mb) * 1024 * 1024
    src = bytearray(os.urandom(1024 * 1024)) * (size // (1024 * 1024))
    dst = bytearray(size)

    t0 = time.perf_counter()
    dst[:] = src
    t_copy = max(1e-6, time.perf_counter() - t0)

    # Read pass (crc32 in C speed)
    t0 = time.perf_counter()
    _ = zlib.crc32(memoryview(dst))
    t_read = max(1e-6, time.perf_counter() - t0)

    gb = size / (1024**3)
    return {
        "buffer_mb": buffer_mb,
        "copy_gb_s": round(gb / t_copy, 2),
        "read_checksum_gb_s": round(gb / t_read, 2),
    }


def _probe_concurrency_level(n: int) -> dict[str, Any]:
    stop_flag = threading.Event()
    jitter_ms: list[float] = []

    def _trading_probe() -> None:
        target_dt = 0.01  # 10ms trading tick
        while not stop_flag.is_set():
            t0 = time.perf_counter()
            time.sleep(target_dt)
            elapsed = (time.perf_counter() - t0) - target_dt
            jitter_ms.append(max(0.0, elapsed * 1000.0))

    probe_t = threading.Thread(target=_trading_probe, daemon=True)
    probe_t.start()

    with ProcessPoolExecutor(max_workers=n) as pool:
        t0 = time.perf_counter()
        ops = sum(pool.map(_cpu_burn_worker, [1.0] * n))
        dur = max(1e-6, time.perf_counter() - t0)

    stop_flag.set()
    probe_t.join(timeout=1.0)

    return {
        "agents": n,
        "throughput_ops_s": round(ops / dur, 1),
        "trading_jitter_avg_ms": round(sum(jitter_ms) / max(1, len(jitter_ms)), 3),
        "trading_jitter_p99_ms": round(_percentile(jitter_ms, 99), 3),
    }


def run_agent_concurrency(levels: tuple[int, ...] = (1, 2, 4, 8)) -> dict[str, Any]:
    """Measures trading-loop p99 jitter while scaling parallel research-agent workers."""
    return {"levels": [_probe_concurrency_level(n) for n in levels]}


@dataclass
class BenchmarkState:
    running: bool = False
    suite: str | None = None
    progress: str = "idle"
    started_iso: str | None = None
    finished_iso: str | None = None
    last_result: dict[str, Any] | None = None
    history: list[dict[str, Any]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.history is None:
            self.history = []


class BenchmarkRunner:
    """Runs hardware benchmarks wrapped in Inspector RunSessions + AppSpans with persistent history."""

    def __init__(self, store: TelemetryStore) -> None:
        self.store = store
        self.state = BenchmarkState()
        self._lock = threading.Lock()
        self._history_file = self.store.config.data_dir / "runs" / "benchmarks.json"
        self._load_history()

    def _load_history(self) -> None:
        if not self._history_file.exists():
            return
        try:
            items = json.loads(self._history_file.read_text(encoding="utf-8"))
            if isinstance(items, list):
                self.state.history = items[:20]
                if self.state.history:
                    self.state.last_result = self.state.history[0]
        except (OSError, ValueError):
            pass

    def _save_history(self) -> None:
        self._history_file.parent.mkdir(parents=True, exist_ok=True)
        self._history_file.write_text(json.dumps(self.state.history[:20], indent=2), encoding="utf-8")

    def try_mark_running(self, suite: str) -> bool:
        with self._lock:
            if self.state.running:
                return False
            self.state.running = True
            self.state.suite = suite
            self.state.progress = "starting"
            self.state.started_iso = datetime.now(UTC).isoformat()
            self.state.finished_iso = None
            return True

    def run_suite_sync(
        self,
        suite: str = "quick",
        target_dir: Path | None = None,
        on_progress: Callable[[str], None] | None = None,
        already_marked: bool = False,
    ) -> dict[str, Any]:
        if not already_marked and not self.try_mark_running(suite):
            return {"error": "Ein Benchmark laeuft bereits."}

        bench_dir = target_dir or (self.store.config.data_dir / "bench_tmp")
        run_sess = self.store.start_run(label=f"Benchmark:{suite}", notes=f"Target={bench_dir}")
        report: dict[str, Any] = {
            "suite": suite,
            "run_id": run_sess.run_id,
            "started_iso": self.state.started_iso,
            "results": {},
        }

        def step(msg: str) -> None:
            self.state.progress = msg
            if on_progress:
                on_progress(msg)

        try:
            is_quick = suite == "quick"
            if suite in ("quick", "storage", "full"):
                step("CrystalDiskMark-Style Storage (SEQ1M & RND4K)...")
                sp = AppSpan(
                    span_id=uuid.uuid4().hex[:12],
                    name=f"bench_storage_{suite}",
                    app="benchmark",
                    workload_group="backtest-heavy",
                    start_ts=time.time(),
                )
                self.store.record_span_start(sp)
                report["results"]["storage_cdm"] = run_storage_cdm(
                    bench_dir,
                    file_size_mb=64 if is_quick else 256,
                    rnd_seconds=0.8 if is_quick else 2.0,
                )
                self.store.record_span_end(sp.span_id, status="ok")

            if suite in ("quick", "cpu", "full"):
                step("Cinebench-Style CPU (Single-Core & Multi-Core)...")
                sp = AppSpan(
                    span_id=uuid.uuid4().hex[:12],
                    name=f"bench_cpu_{suite}",
                    app="benchmark",
                    workload_group="backtest-heavy",
                    start_ts=time.time(),
                )
                self.store.record_span_start(sp)
                report["results"]["cpu_cinebench"] = run_cpu_cinebench(
                    duration_sec=1.0 if is_quick else 3.0
                )
                self.store.record_span_end(sp.span_id, status="ok")

            if suite in ("quick", "memory", "full"):
                step("RAM STREAM Memory Bandwidth...")
                report["results"]["memory_stream"] = run_memory_stream(
                    buffer_mb=128 if is_quick else 384
                )

            if suite in ("concurrency", "full"):
                step("Multi-Agent & Trading-Jitter Stress Test...")
                sp = AppSpan(
                    span_id=uuid.uuid4().hex[:12],
                    name="bench_agent_concurrency",
                    app="benchmark",
                    workload_group="research-agents",
                    start_ts=time.time(),
                )
                self.store.record_span_start(sp)
                report["results"]["agent_concurrency"] = run_agent_concurrency(levels=(1, 2, 4, 8))
                self.store.record_span_end(sp.span_id, status="ok")

            snap = self.store.latest_snapshot()
            if snap:
                report["system_peaks_at_end"] = {
                    "max_nvme_temp_c": max((d.temp_c for d in snap.storage if d.temp_c is not None), default=None),
                    "gpu_temp_c": snap.gpus[0].temp_c if snap.gpus else None,
                    "pkg_power_w": snap.cpu.package_power_watts,
                }
        finally:
            self.store.stop_run(run_sess.run_id)
            report["finished_iso"] = datetime.now(UTC).isoformat()
            with self._lock:
                self.state.running = False
                self.state.progress = "done"
                self.state.finished_iso = report["finished_iso"]
                self.state.last_result = report
                self.state.history.insert(0, report)
                self.state.history = self.state.history[:20]
                self._save_history()

        return report
