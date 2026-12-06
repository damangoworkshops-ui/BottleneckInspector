"""Tests for built-in CrystalDiskMark/Cinebench/STREAM/Concurrency benchmark suite."""

from __future__ import annotations

from inspector.benchmark import BenchmarkRunner, run_memory_stream, run_storage_cdm
from inspector.config import InspectorConfig
from inspector.storage_engine import TelemetryStore


def test_storage_cdm_and_memory_stream_and_runner(tmp_path) -> None:
    cdm = run_storage_cdm(tmp_path / "cdm", file_size_mb=32, rnd_seconds=0.2)
    assert "SEQ1M_Q8T1" in cdm["profiles"]
    assert "RND4K_Q32" in cdm["profiles"]
    assert "RND4K_Q1T1" in cdm["profiles"]
    assert cdm["profiles"]["SEQ1M_Q1T1"]["read_mb_s"] > 0

    mem = run_memory_stream(buffer_mb=64)
    assert mem["copy_gb_s"] > 0
    assert mem["read_checksum_gb_s"] > 0

    cfg = InspectorConfig(data_dir=tmp_path / "data", flush_batch_size=10)
    store = TelemetryStore(cfg)
    runner = BenchmarkRunner(store)
    rep = runner.run_suite_sync(suite="memory", target_dir=tmp_path / "cdm2")
    assert rep["suite"] == "memory"
    assert "memory_stream" in rep["results"]
    assert rep["run_id"] in store.runs
