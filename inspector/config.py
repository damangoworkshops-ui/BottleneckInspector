"""Runtime configuration for Bottleneck Inspector."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class WorkloadRule:
    """Maps a process cgroup or cmdline to a logical workload group."""

    group: str
    priority: int
    pattern: re.Pattern[str]


DEFAULT_WORKLOAD_RULES: tuple[WorkloadRule, ...] = (
    WorkloadRule(
        group="inspector-self",
        priority=1,
        pattern=re.compile(r"(BottleneckInspector|inspector\s+(serve|bench|doctor))", re.I),
    ),
    WorkloadRule(
        group="ide-desktop",
        priority=2,
        pattern=re.compile(r"(antigravity|language_server|firefox|nautilus|gnome-shell|Isolated Web Co)", re.I),
    ),
    WorkloadRule(
        group="trading-core",
        priority=3,
        pattern=re.compile(r"(Moneypenny/backend|botdipper|\bdipper\b|order_exec|broker|uvicorn.*app\.main)", re.I),
    ),
    WorkloadRule(
        group="backtest-heavy",
        priority=4,
        pattern=re.compile(r"(backtest|duckdb|parquet|pyarrow|polars|pytest)", re.I),
    ),
    WorkloadRule(
        group="research-agents",
        priority=5,
        pattern=re.compile(r"(research_agent|scraper|crawl|playwright|langchain|ollama|vllm|llama)", re.I),
    ),
    WorkloadRule(
        group="dev-tooling",
        priority=6,
        pattern=re.compile(r"(vite|esbuild|pyright|ruff|node)", re.I),
    ),
)


@dataclass(slots=True)
class InspectorConfig:
    """Central configuration loaded from environment variables or defaults."""

    data_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("INSPECTOR_DATA_DIR", str(Path.home() / ".local/share/bottleneck-inspector"))
        )
    )
    host: str = field(default_factory=lambda: os.environ.get("INSPECTOR_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.environ.get("INSPECTOR_PORT", "8490")))
    base_interval_sec: float = field(
        default_factory=lambda: float(os.environ.get("INSPECTOR_INTERVAL_SEC", "1.0"))
    )
    burst_interval_sec: float = field(
        default_factory=lambda: float(os.environ.get("INSPECTOR_BURST_INTERVAL_SEC", "0.1"))
    )
    burst_duration_sec: float = field(
        default_factory=lambda: float(os.environ.get("INSPECTOR_BURST_DURATION_SEC", "12.0"))
    )
    ring_buffer_size: int = field(
        default_factory=lambda: int(os.environ.get("INSPECTOR_RING_SIZE", "600"))
    )
    flush_batch_size: int = field(
        default_factory=lambda: int(os.environ.get("INSPECTOR_FLUSH_BATCH", "120"))
    )
    smart_interval_sec: float = field(
        default_factory=lambda: float(os.environ.get("INSPECTOR_SMART_INTERVAL_SEC", "900.0"))
    )
    top_processes_limit: int = field(
        default_factory=lambda: int(os.environ.get("INSPECTOR_TOP_PROCS", "15"))
    )
    unix_socket_path: Path = field(
        default_factory=lambda: Path(
            os.environ.get("INSPECTOR_UNIX_SOCK", "/tmp/bottleneck-inspector.sock")
        )
    )
    desktop_notifications: bool = field(
        default_factory=lambda: os.environ.get("INSPECTOR_DESKTOP_NOTIFY", "0").lower() in ("1", "true", "yes")
    )
    workload_rules: tuple[WorkloadRule, ...] = DEFAULT_WORKLOAD_RULES

    def ensure_dirs(self) -> None:
        """Create required telemetry storage directories."""
        for sub in ("samples", "smart", "diagnoses", "spans", "runs", "bundles"):
            (self.data_dir / sub).mkdir(parents=True, exist_ok=True)
