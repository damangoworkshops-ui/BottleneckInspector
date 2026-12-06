"""Tests for live Linux kernel telemetry collectors."""

from __future__ import annotations

import time

from inspector.config import InspectorConfig
from inspector.engine import InspectorEngine


def test_live_collect_once(tmp_path) -> None:
    cfg = InspectorConfig(data_dir=tmp_path, ring_buffer_size=32, flush_batch_size=10)
    eng = InspectorEngine(config=cfg)
    eng.warmup()
    time.sleep(0.15)
    snap = eng.collect_once(record=True)

    assert len(snap.cpu.per_core) >= 1
    assert snap.memory.total_bytes > 0
    assert snap.memory.used_bytes > 0
    assert snap.interval_sec >= 0.05
    assert len(snap.network.interfaces) >= 1
    assert any(iface.kind == "loopback" for iface in snap.network.interfaces)
    assert isinstance(snap.npu.present, bool)
    assert len(snap.top_processes) >= 1
    assert len(snap.workload_groups) >= 1
