# Bottleneck Inspector

**Production-grade Linux system & application telemetry profiler, bottleneck diagnoser, NVMe SMART wear/WAF auditor, and hardware benchmark suite.**

Built for high-concurrency Linux workstations running latency-sensitive workloads (e.g., algorithmic trading bots, DuckDB/Parquet pipelines, and parallel AI research agents) without becoming a bottleneck itself.

---

## Screenshots

### 1. Live Cockpit (Kernel PSI · Per-Core & L3/CCD Heatmap · Roofline · Top Offenders)
![Live Cockpit](docs/screenshots/01-live-cockpit.png)

### 2. NVMe Wear, Write Amplification (WAF), TRIM & Firmware Audit
![SSD Wear and Firmware Audit](docs/screenshots/02-ssd-wear-and-firmware.png)

### 3. Built-in Benchmarks (CrystalDiskMark `O_DIRECT` · Cinebench Multi/Single · RAM STREAM)
![Built-in Benchmark Suite](docs/screenshots/03-benchmarks.png)

---

## Why Bottleneck Inspector?

Traditional monitors (`htop`, `btop`) show *what* is happening right now, not *why* throughput dropped 40% during a specific run. Bottleneck Inspector correlates kernel-level stall signals with your code phases over time:

* **Zero-Spawn Kernel Collectors (< 0.5% CPU):** Reads `/proc` and `/sys` directly without forking `ps`, `iostat`, `ss`, or `lsof` in the hot loop.
* **Linux Pressure Stall Information (PSI):** Exact microsecond-delta stalls from `/proc/pressure/{cpu,memory,io}`.
* **L3 / CCD Topology & Cross-CCD Contention:** Auto-discovers multi-CCD CPUs (e.g., AMD Ryzen 9 9955HX `CCD0` / `CCD1`) and detects cross-cache migration & single-thread/Python-GIL bottlenecks.
* **NVMe Wear, WAF & PCIe Slot-Cap Detection:**
  * Detects PCIe root-port slot caps (e.g., a PCIe 5.0 SSD running in a PCIe 4.0 slot) and AMD RAID PCI-ID remapping (`0x1022:0xb000`).
  * Samples NVMe SMART health (`nvme-cli` / `smartctl`), `fstrim.timer` status, and computes **Write Amplification Factor (WAF)** by comparing kernel host writes vs. SMART flash writes.
* **Adaptive Burst Sampling & zstd-Parquet/DuckDB Lake:** Runs at `1.0 s` normally, switches automatically to `100 ms` burst mode on PSI/CPU/NVMe spikes (with 1 Hz process-scan throttling), buffers in a flight-recorder ring buffer, and stores zstd-compressed Parquet partitions queryable via DuckDB.
* **Automated Root-Cause Diagnoses & Noisy-Neighbor Detector:** Flags `SINGLE_THREAD_GIL_LIMIT`, `PSI_IO_STALL`, `PSI_MEMORY_THRASH`, `NOISY_NEIGHBOR`, `PCIE_SLOT_CAP`, `USB_SATA_IO_STALL`, `VRAM_GTT_SPILLOVER`, and `SSD_HIGH_WRITE_AMPLIFICATION`.
* **Built-in Benchmark Suite (`inspector bench`):**
  * **CrystalDiskMark-style Storage** (`O_DIRECT` aligned `mmap` I/O — no RAM page-cache cheating): `SEQ1M Q8T1`, `SEQ1M Q1T1`, `RND4K Q32`, `RND4K Q1T1` + p99 latency.
  * **Cinebench-style CPU**: GIL-free `ProcessPoolExecutor` single-core & multi-core scoring + MP scaling ratio.
  * **RAM STREAM**: Sequential bandwidth exceeding L3 cache.
  * **Multi-Agent Concurrency Stress**: Measures trading-loop p99 jitter while ramping parallel workers.
* **Hardware-ROI Advisor, A/B Run Diff & AI Incident Bundle:** Quantifies whether hardware upgrades actually pay off, diffs two benchmark/code runs side-by-side, and exports compact Markdown incident dossiers for AI-assisted debugging.
* **Zero-Spawn Socket & Open-File Offenders Drilldown:** Resolves `/proc/net/tcp{,6}` + `/proc/<pid>/fd` in pure Python to reveal active remote TCP endpoints and open `.parquet`/`.duckdb`/`.log` files per process.

---

## Quickstart (Ubuntu / Linux)

```bash
git clone https://github.com/damangoworkshops-ui/BottleneckInspector.git
cd BottleneckInspector

# Install dependencies + systemd --user service (requires uv)
./deploy/install.sh

# Enable 24/7 user autostart
systemctl --user enable --now bottleneck-inspector.service
```

Open the dashboard at **http://127.0.0.1:8490**.

### Optional: Passwordless Read-Only NVMe SMART Sampling
To let the user-space daemon read `/dev/nvme*` SMART logs (`percentage_used`, `data_units_written`, WAF) without running the whole web server as root:

```bash
sudo apt install -y nvme-cli smartmontools
echo "$USER ALL=(root) NOPASSWD: /usr/sbin/nvme smart-log /dev/nvme* -o json" | sudo tee /etc/sudoers.d/inspector-nvme-smart
sudo chmod 440 /etc/sudoers.d/inspector-nvme-smart
```

---

## CLI Reference

```bash
.venv/bin/inspector serve --host 127.0.0.1 --port 8490   # Start daemon & web cockpit
.venv/bin/inspector doctor                                # Hardware, PCIe slot-caps, CCDs & tools check
.venv/bin/inspector firmware                              # BIOS, kernel, NVMe, GPU VBIOS & NIC firmware audit
.venv/bin/inspector smart                                 # Sample NVMe SMART wear, WAF & fstrim.timer
.venv/bin/inspector bench --suite quick                   # Run CDM/Cinebench/STREAM benchmarks
.venv/bin/inspector offenders                             # Show active TCP sockets & open data files per PID
.venv/bin/inspector isolate                               # Print CCD-pinning & cgroup v2 isolation commands
.venv/bin/inspector roi --hours 24                        # Hardware-ROI & concurrency scaling report
.venv/bin/inspector compact                               # Compact zstd Parquet partitions
.venv/bin/inspector bundle --minutes 5                    # Export AI Incident Bundle Markdown
```

---

## Python App-Span SDK

Correlate your own Python application phases (backtests, ETL jobs, agent steps) directly with system stalls:

```python
from inspector.sdk import BottleneckClient

client = BottleneckClient(app="moneypenny", workload_group="trading-core")
with client.span("parquet_ingest", symbol="BTC/USDT"):
    ...
```

---

## Workload Isolation Helpers (`deploy/`)

* `deploy/run-trading.sh <cmd>` — Runs latency-critical workloads pinned to **CCD 0** with elevated `CPUWeight=500` & `IOWeight=500`.
* `deploy/run-agent.sh <cmd>` — Runs parallel research/scraping agents pinned to **CCD 1** (`CPUWeight=50`, `IOWeight=50`, `MemoryHigh=24G`) and redirects `TMPDIR` to `/mnt/agent-scratch/tmp` when present.

---

## Development & Tests

```bash
.venv/bin/pytest -v
.venv/bin/ruff check inspector tests
.venv/bin/pyright --project pyproject.toml
```

## License

MIT — see [LICENSE](LICENSE).
