# Bottleneck Inspector

Produktionsreife Linux-Telemetrie- & Bottleneck-Analyse-App fuer lokale Entwicklung, Bot-Trading und parallele Recherche-Agenten.

## Features
- **Zero-Spawn Kernel-Collector**: Liest `/proc` & `/sys` direkt ohne Subprozess-Forks (<0,5% CPU):
  - CPU Per-Core + **L3/CCD-Topologie** + Frequenzen + RAPL Package-Power
  - **PSI (Pressure Stall Information)**: `/proc/pressure/{cpu,memory,io}`
  - **RAM, Page Cache, Dirty/Writeback & Major Page Faults**
  - **NVMe/Block Storage**: IOPS, MB/s, Read/Write/Flush-Latenz, Queue Depth, PCIe-Link vs. Root-Port-Cap
  - **NVMe Wear, WAF & TRIM-Audit**: Stichproben via `nvme-cli`/`smartctl`, Write Amplification Factor (WAF), `fstrim.timer` Status & Restlebensdauer-Prognose
  - **Netzwerk**: Loopback vs. LAN/VPN getrennt, Line-Rate %, TCP Retransmits & `TIME_WAIT`
  - **GPU & NPU**: AMD `amdgpu` sysfs (VRAM vs. GTT Spillover, Takte, Power) + `/dev/accel*` NPU-Erkennung
  - **Workload-Gruppen & Noisy-Neighbor-Detector**: `trading-core` vs. `research-agents` vs. `backtest-heavy`
- **Adaptive Burst-Sampling (1s -> 100ms) + Ring-Buffer Flight Recorder + zstd-Parquet/DuckDB Lake**
- **Hardware-ROI Advisor, Scaling-Kurve, A/B Run-Diff, CCD-Pinning & AI Incident Bundle**
- **App-Span SDK (`inspector.sdk.BottleneckClient`)** zur Korrelation von Code-Phasen (z. B. aus *Mi$$ Moneypenny*)

## Schnellstart

```bash
cd /home/moneypenny/Dokumente/Vibe/BottleneckInspector
./deploy/install.sh

# Systemcheck & PCIe/CCD/SMART-Diagnose
.venv/bin/inspector doctor

# Built-in Benchmark Suite (CrystalDiskMark-Style, Cinebench-Style, RAM STREAM, Agent-Jitter)
.venv/bin/inspector bench --suite quick

# Live Cockpit + WebSocket + API starten (http://127.0.0.1:8490)
.venv/bin/inspector serve
```

## App-Spans aus Python (z. B. Moneypenny) einbinden

```python
from inspector.sdk import BottleneckClient

client = BottleneckClient(app="moneypenny", workload_group="trading-core")
with client.span("backtest_run", symbol="BTC/USDT"):
    ...
```
