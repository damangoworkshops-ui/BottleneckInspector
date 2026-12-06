"""Pydantic models for telemetry snapshots, SMART health, diagnoses, spans, and ROI reports."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CpuCoreMetric(BaseModel):
    core_id: int
    physical_core_id: int | None = None
    l3_domain: int | None = None
    usage_pct: float
    user_pct: float
    system_pct: float
    iowait_pct: float
    freq_mhz: float | None = None
    max_freq_mhz: float | None = None


class CpuDomainSummary(BaseModel):
    domain_id: int
    cores: list[int]
    avg_usage_pct: float
    max_usage_pct: float
    avg_freq_mhz: float | None = None


class CpuMetrics(BaseModel):
    total_pct: float
    user_pct: float
    system_pct: float
    iowait_pct: float
    irq_pct: float
    steal_pct: float
    max_core_pct: float
    max_core_id: int
    active_cores_gt70: int
    load_1m: float
    load_5m: float
    load_15m: float
    procs_running: int
    procs_blocked: int
    ctxt_switches_per_sec: float
    interrupts_per_sec: float
    package_power_watts: float | None = None
    per_core: list[CpuCoreMetric] = Field(default_factory=list)
    ccd_domains: list[CpuDomainSummary] = Field(default_factory=list)


class PsiMetric(BaseModel):
    some_avg10: float = 0.0
    some_avg60: float = 0.0
    some_avg300: float = 0.0
    full_avg10: float = 0.0
    full_avg60: float = 0.0
    some_delta_pct: float = 0.0
    full_delta_pct: float = 0.0


class PsiMetrics(BaseModel):
    cpu: PsiMetric = Field(default_factory=PsiMetric)
    memory: PsiMetric = Field(default_factory=PsiMetric)
    io: PsiMetric = Field(default_factory=PsiMetric)


class MemoryMetrics(BaseModel):
    total_bytes: int
    available_bytes: int
    used_bytes: int
    used_pct: float
    cached_bytes: int
    buffers_bytes: int
    slab_bytes: int
    dirty_bytes: int
    writeback_bytes: int
    swap_total_bytes: int
    swap_used_bytes: int
    page_faults_per_sec: float = 0.0
    major_faults_per_sec: float = 0.0
    swap_in_pages_per_sec: float = 0.0
    swap_out_pages_per_sec: float = 0.0


class BlockDeviceMetric(BaseModel):
    device: str
    model: str = ""
    firmware: str = ""
    transport: str = "unknown"
    pcie_current_speed: str | None = None
    pcie_current_width: int | None = None
    pcie_max_speed: str | None = None
    pcie_max_width: int | None = None
    pcie_root_max_speed: str | None = None
    pcie_slot_bottleneck: bool = False
    scheduler: str = ""
    temp_c: float | None = None
    read_mb_s: float = 0.0
    write_mb_s: float = 0.0
    read_iops: float = 0.0
    write_iops: float = 0.0
    discard_iops: float = 0.0
    flush_iops: float = 0.0
    avg_read_latency_ms: float = 0.0
    avg_write_latency_ms: float = 0.0
    avg_flush_latency_ms: float = 0.0
    queue_depth: int = 0
    util_pct: float = 0.0
    host_written_bytes_total: int = 0
    host_read_bytes_total: int = 0


class NetworkInterfaceMetric(BaseModel):
    interface: str
    kind: Literal["loopback", "ethernet", "wifi", "vpn", "virtual"] = "ethernet"
    operstate: str = "unknown"
    speed_mbps: int | None = None
    rx_mb_s: float = 0.0
    tx_mb_s: float = 0.0
    rx_pps: float = 0.0
    tx_pps: float = 0.0
    rx_drops_per_sec: float = 0.0
    tx_drops_per_sec: float = 0.0
    rx_errs_per_sec: float = 0.0
    tx_errs_per_sec: float = 0.0
    line_rate_pct: float | None = None


class NetworkSummary(BaseModel):
    total_rx_mb_s: float = 0.0
    total_tx_mb_s: float = 0.0
    loopback_mb_s: float = 0.0
    external_rx_mb_s: float = 0.0
    external_tx_mb_s: float = 0.0
    tcp_retrans_per_sec: float = 0.0
    tcp_established: int = 0
    tcp_time_wait: int = 0
    listen_drops_per_sec: float = 0.0
    interfaces: list[NetworkInterfaceMetric] = Field(default_factory=list)


class GpuMetric(BaseModel):
    id: str
    vendor: str
    name: str
    driver: str
    busy_pct: float | None = None
    vram_total_bytes: int | None = None
    vram_used_bytes: int | None = None
    gtt_total_bytes: int | None = None
    gtt_used_bytes: int | None = None
    sclk_mhz: float | None = None
    mclk_mhz: float | None = None
    temp_c: float | None = None
    power_watts: float | None = None
    vram_spillover: bool = False


class NpuStatus(BaseModel):
    present: bool = False
    device: str | None = None
    driver: str | None = None
    name: str | None = None
    busy_pct: float | None = None
    note: str = "No /dev/accel* NPU device detected on this host"


class ThermalSensor(BaseModel):
    hwmon: str
    chip: str
    label: str
    temp_c: float


class ProcessMetric(BaseModel):
    pid: int
    name: str
    cmdline: str
    workload_group: str
    cgroup: str
    threads: int
    last_cpu: int
    cpu_pct: float
    rss_bytes: int
    read_mb_s: float
    write_mb_s: float
    voluntary_ctx_s: float
    nonvoluntary_ctx_s: float


class WorkloadGroupMetric(BaseModel):
    group: str
    process_count: int
    thread_count: int
    cpu_pct: float
    rss_bytes: int
    read_mb_s: float
    write_mb_s: float
    nonvoluntary_ctx_s: float
    ccd_spread: int


class TelemetrySnapshot(BaseModel):
    ts_utc: float
    iso_time: str
    run_id: str | None = None
    sampling_mode: Literal["normal", "burst"] = "normal"
    interval_sec: float
    cpu: CpuMetrics
    psi: PsiMetrics
    memory: MemoryMetrics
    storage: list[BlockDeviceMetric] = Field(default_factory=list)
    network: NetworkSummary = Field(default_factory=NetworkSummary)
    gpus: list[GpuMetric] = Field(default_factory=list)
    npu: NpuStatus = Field(default_factory=NpuStatus)
    thermals: list[ThermalSensor] = Field(default_factory=list)
    top_processes: list[ProcessMetric] = Field(default_factory=list)
    workload_groups: list[WorkloadGroupMetric] = Field(default_factory=list)


class NvmeSmartSample(BaseModel):
    ts_utc: float
    iso_time: str
    device: str
    model: str
    source: Literal["nvme-cli", "smartctl", "sysfs-fallback"]
    available: bool = True
    error: str | None = None
    critical_warning: int = 0
    temperature_c: float | None = None
    available_spare_pct: int | None = None
    available_spare_threshold_pct: int | None = None
    percentage_used: int | None = None
    data_units_read: int | None = None
    data_units_written: int | None = None
    bytes_read_smart: int | None = None
    bytes_written_smart: int | None = None
    host_written_bytes_kernel: int | None = None
    estimated_waf: float | None = None
    power_on_hours: int | None = None
    unsafe_shutdowns: int | None = None
    media_errors: int | None = None
    num_err_log_entries: int | None = None
    warning_temp_time_min: int | None = None
    critical_comp_time_min: int | None = None
    thermal_t1_transitions: int | None = None
    thermal_t2_transitions: int | None = None
    trim_last_run_iso: str | None = None
    trim_status: str = "unknown"


class DiagnosisEvent(BaseModel):
    id: str
    ts_utc: float
    iso_time: str
    run_id: str | None = None
    severity: Literal["critical", "warn", "info"]
    code: str
    title: str
    summary: str
    evidence: dict[str, str | float | int] = Field(default_factory=dict)
    recommendation: str


class AppSpan(BaseModel):
    span_id: str
    name: str
    app: str = "external"
    workload_group: str = "trading-core"
    start_ts: float
    end_ts: float | None = None
    duration_ms: float | None = None
    status: Literal["running", "ok", "error"] = "running"
    tags: dict[str, str | float | int] = Field(default_factory=dict)
    efficiency_score: float | None = None
    bottleneck_summary: str | None = None


class RunSession(BaseModel):
    run_id: str
    label: str
    started_ts: float
    ended_ts: float | None = None
    notes: str = ""
    active: bool = True
    sample_count: int = 0
