"""Hardware-ROI Advisor, Concurrency Scaling Curve, A/B Run Diff, CCD Isolation & AI Bundle."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import duckdb

from inspector.storage_engine import TelemetryStore


def build_hardware_roi_report(store: TelemetryStore, hours: float = 24.0) -> dict[str, Any]:
    """Compute hardware sizing verdicts, wear projection, and concurrency sweet spot from telemetry."""
    store.flush()
    files = store._glob_parquet("samples")
    latest = store.latest_snapshot()
    cutoff = time.time() - (hours * 3600.0)

    if not files:
        return {
            "status": "insufficient_data",
            "message": "Noch keine Parquet-Samples vorhanden. Lass den Inspector ein paar Minuten laufen.",
            "verdicts": [],
            "scaling_curve": [],
            "wear_projections": _build_wear_projections(store),
        }

    con = duckdb.connect(":memory:")
    try:
        agg = con.execute(
            """
            SELECT
                COUNT(*) AS samples,
                MIN(ts_utc) AS min_ts,
                MAX(ts_utc) AS max_ts,
                AVG(cpu_total_pct) AS avg_cpu,
                QUANTILE_CONT(cpu_total_pct, 0.95) AS p95_cpu,
                QUANTILE_CONT(cpu_max_core_pct, 0.95) AS p95_single_core,
                MAX(cpu_max_core_pct) AS max_single_core,
                AVG(cpu_active_cores_gt70) AS avg_hot_cores,
                MAX(cpu_active_cores_gt70) AS max_hot_cores,
                MAX(mem_used_bytes) / (1024*1024*1024.0) AS peak_ram_gb,
                MAX(mem_total_bytes) / (1024*1024*1024.0) AS total_ram_gb,
                AVG(mem_cached_bytes) / (1024*1024*1024.0) AS avg_cache_gb,
                QUANTILE_CONT(disk_read_mb_s + disk_write_mb_s, 0.95) AS p95_disk_mb_s,
                MAX(disk_read_mb_s + disk_write_mb_s) AS peak_disk_mb_s,
                QUANTILE_CONT(disk_iops, 0.95) AS p95_iops,
                MAX(disk_iops) AS peak_iops,
                QUANTILE_CONT(disk_max_qd, 0.95) AS p95_qd,
                MAX(disk_max_qd) AS max_qd,
                QUANTILE_CONT(disk_max_latency_ms, 0.95) AS p95_disk_lat_ms,
                QUANTILE_CONT(psi_io_some, 0.95) AS p95_psi_io,
                QUANTILE_CONT(psi_cpu_some, 0.95) AS p95_psi_cpu,
                QUANTILE_CONT(net_ext_rx_mb_s + net_ext_tx_mb_s, 0.95) AS p95_net_mb_s,
                MAX(net_ext_rx_mb_s + net_ext_tx_mb_s) AS peak_net_mb_s
            FROM read_parquet(?, union_by_name=true)
            WHERE ts_utc >= ?
            """,
            [files, cutoff],
        ).fetchone()

        scaling_rows = con.execute(
            """
            SELECT
                agent_procs,
                COUNT(*) AS samples,
                ROUND(AVG(psi_io_some), 2) AS avg_psi_io,
                ROUND(AVG(psi_cpu_some), 2) AS avg_psi_cpu,
                ROUND(AVG(disk_max_latency_ms), 2) AS avg_disk_lat_ms,
                ROUND(AVG(cpu_total_pct), 2) AS avg_cpu_pct
            FROM read_parquet(?, union_by_name=true)
            WHERE ts_utc >= ? AND agent_procs > 0
            GROUP BY agent_procs
            ORDER BY agent_procs ASC
            """,
            [files, cutoff],
        ).fetchall()
    finally:
        con.close()

    if not agg or agg[0] == 0:
        return {
            "status": "insufficient_data",
            "message": f"Keine Samples in den letzten {hours} Stunden gefunden.",
            "verdicts": [],
            "scaling_curve": [],
            "wear_projections": _build_wear_projections(store),
        }

    (
        samples, min_ts, max_ts, avg_cpu, p95_cpu, p95_single, max_single,
        avg_hot_cores, max_hot_cores, peak_ram_gb, total_ram_gb, avg_cache_gb,
        p95_disk_mb, peak_disk_mb, p95_iops, peak_iops, p95_qd, max_qd,
        p95_disk_lat, p95_psi_io, p95_psi_cpu, p95_net_mb, peak_net_mb,
    ) = [x or 0.0 for x in agg]

    verdicts: list[dict[str, Any]] = []

    # Storage Verdict
    pcie_capped = [d for d in (latest.storage if latest else []) if d.pcie_slot_bottleneck]
    if pcie_capped:
        verdicts.append({
            "subsystem": "Storage / NVMe",
            "rating": "overprovisioned_slot",
            "headline": f"PCIe-5.0-SSD ({pcie_capped[0].device}) laeuft in PCIe-4.0-Slot",
            "detail": (
                f"p95 Durchsatz: {p95_disk_mb:.1f} MB/s (Peak {peak_disk_mb:.1f} MB/s), "
                f"p95 IOPS: {p95_iops:.0f} (Peak {peak_iops:.0f}), p95 Queue Depth: {p95_qd:.1f}."
            ),
            "buying_advice": (
                "Fuer Erweiterungen oder Zweitsysteme spart eine solide PCIe-4.0-TLC-SSD mit DRAM-Cache "
                "viel Geld bei identischer Real-Performance in diesem Slot."
            ),
        })
    elif peak_iops > 80_000 or p95_qd >= 8:
        verdicts.append({
            "subsystem": "Storage / NVMe",
            "rating": "well_utilized",
            "headline": "Hohe Parallel-Last rechtfertigt High-IOPS NVMe",
            "detail": f"Peak {peak_iops:.0f} IOPS, p95 QD={p95_qd:.1f}, p95 Latenz={p95_disk_lat:.2f} ms.",
            "buying_advice": "TLC-NVMe mit eigenem DRAM-Cache beibehalten; auf keinen Fall QLC einsetzen.",
        })
    else:
        verdicts.append({
            "subsystem": "Storage / NVMe",
            "rating": "low_pressure",
            "headline": "Moderate I/O-Last (Page Cache faengt viel ab)",
            "detail": f"p95 {p95_disk_mb:.1f} MB/s, p95 {p95_iops:.0f} IOPS, p95 QD={p95_qd:.1f}.",
            "buying_advice": "Standard-PCIe-4.0-TLC-SSD reicht voellig; Geld lieber in RAM oder Kuehlung stecken.",
        })

    # RAM Verdict
    ram_ratio = (peak_ram_gb / total_ram_gb) if total_ram_gb > 0 else 0.0
    if ram_ratio < 0.50:
        verdicts.append({
            "subsystem": "RAM",
            "rating": "headroom",
            "headline": f"Reichlich RAM-Reserve ({peak_ram_gb:.1f} / {total_ram_gb:.1f} GiB Peak)",
            "detail": f"Zusaetzlich haelt Linux durchschnittlich {avg_cache_gb:.1f} GiB im Page Cache.",
            "buying_advice": "Kein RAM-Upgrade noetig. Bei Budget-Zweitrechnern wuerde aktuell auch die Haelfte reichen (sofern Page Cache passt).",
        })
    elif ram_ratio > 0.85:
        verdicts.append({
            "subsystem": "RAM",
            "rating": "bottleneck",
            "headline": f"RAM wird knapp ({peak_ram_gb:.1f} / {total_ram_gb:.1f} GiB)",
            "detail": "Hohe Auslastung reduziert Page Cache und erhoeht SSD-Reads.",
            "buying_advice": "RAM-Ausbau bringt mehr Durchsatz als eine schnellere SSD.",
        })
    else:
        verdicts.append({
            "subsystem": "RAM",
            "rating": "balanced",
            "headline": f"RAM optimal dimensioniert ({peak_ram_gb:.1f} / {total_ram_gb:.1f} GiB)",
            "detail": f"Page Cache Ø {avg_cache_gb:.1f} GiB beschleunigt DuckDB/Parquet-Reads.",
            "buying_advice": "Aktuelle RAM-Groesse ist ideal fuer diesen Mix aus Backtests und Agenten.",
        })

    # CPU Verdict
    if p95_single >= 85.0 and p95_cpu < 35.0:
        verdicts.append({
            "subsystem": "CPU",
            "rating": "single_thread_bound",
            "headline": "Single-Core-Speed wichtiger als noch mehr Kerne",
            "detail": f"Single-Core p95={p95_single:.1f}% (Max {max_single:.1f}%), aber Gesamt-CPU p95 nur {p95_cpu:.1f}%.",
            "buying_advice": "Kein Threadripper/Core-Monster kaufen — hoher Takt + grosser L3-Cache pro CCD sind entscheidend.",
        })
    elif max_hot_cores >= 12 or p95_psi_cpu >= 15.0:
        verdicts.append({
            "subsystem": "CPU",
            "rating": "well_utilized",
            "headline": "Parallele Agenten/Backtests lasten viele Kerne gut aus",
            "detail": f"Bis zu {int(max_hot_cores)} Kerne gleichzeitig >70%, CPU-PSI p95={p95_psi_cpu:.1f}%.",
            "buying_advice": "Viele Kerne zahlen sich aus — bei weiterem Scaling lohnt CCD-Pinning.",
        })
    else:
        verdicts.append({
            "subsystem": "CPU",
            "rating": "headroom",
            "headline": f"CPU hat viel Luft (Ø {avg_cpu:.1f}%, p95 {p95_cpu:.1f}%)",
            "detail": f"Durchschnittlich {avg_hot_cores:.1f} heisse Kerne (>70%).",
            "buying_advice": "Aktuelle CPU reicht fuer deutlich mehr parallele Agenten.",
        })

    # Network Verdict
    verdicts.append({
        "subsystem": "Netzwerk",
        "rating": "headroom" if peak_net_mb < 100.0 else "active",
        "headline": f"Externer Traffic Peak {peak_net_mb:.2f} MB/s (p95 {p95_net_mb:.2f} MB/s)",
        "detail": "Fuer API-Calls & Scraping zaehlt Latenz/Retransmit-Freiheit mehr als 10GbE-Durchsatz.",
        "buying_advice": "2.5GbE/1GbE reicht fuer reine API-Agenten voellig; 10GbE lohnt erst bei lokalem Storage-NAS.",
    })

    scaling_curve = [
        {
            "agent_procs": int(r[0]),
            "samples": int(r[1]),
            "avg_psi_io": float(r[2] or 0.0),
            "avg_psi_cpu": float(r[3] or 0.0),
            "avg_disk_lat_ms": float(r[4] or 0.0),
            "avg_cpu_pct": float(r[5] or 0.0),
        }
        for r in scaling_rows
    ]

    return {
        "status": "ok",
        "window_hours": hours,
        "samples": int(samples),
        "span_minutes": round((max_ts - min_ts) / 60.0, 1),
        "summary": {
            "avg_cpu_pct": round(avg_cpu, 2),
            "p95_cpu_pct": round(p95_cpu, 2),
            "p95_single_core_pct": round(p95_single, 2),
            "peak_ram_gb": round(peak_ram_gb, 2),
            "total_ram_gb": round(total_ram_gb, 2),
            "peak_disk_mb_s": round(peak_disk_mb, 2),
            "peak_iops": round(peak_iops, 1),
            "p95_psi_io": round(p95_psi_io, 2),
            "p95_psi_cpu": round(p95_psi_cpu, 2),
        },
        "verdicts": verdicts,
        "scaling_curve": scaling_curve,
        "wear_projections": _build_wear_projections(store),
    }


def _build_wear_projections(store: TelemetryStore) -> list[dict[str, Any]]:
    history = store.query_smart_history(limit=500)
    by_dev: dict[str, list[dict[str, Any]]] = {}
    for row in history:
        by_dev.setdefault(str(row.get("device", "")), []).append(row)

    out: list[dict[str, Any]] = []
    for dev, rows in sorted(by_dev.items()):
        rows_sorted = sorted(rows, key=lambda r: float(r.get("ts_utc", 0)))
        latest = rows_sorted[-1]
        earliest = rows_sorted[0]
        tb_day = None
        years_left = None

        b_new = latest.get("bytes_written_smart") or latest.get("host_written_bytes_kernel")
        b_old = earliest.get("bytes_written_smart") or earliest.get("host_written_bytes_kernel")
        dt_days = (float(latest.get("ts_utc", 0)) - float(earliest.get("ts_utc", 0))) / 86400.0
        if b_new and b_old and dt_days >= 0.01:
            d_gb = max(0.0, (b_new - b_old) / (1024**3))
            gb_day = d_gb / dt_days
            tb_day = round(gb_day / 1024.0, 4)

        pct_used = latest.get("percentage_used")
        poh = latest.get("power_on_hours")
        if pct_used is not None and pct_used > 0 and poh and poh > 24:
            pct_per_year = (pct_used / (poh / 24.0)) * 365.0
            if pct_per_year > 0:
                years_left = round(max(0.0, (100.0 - pct_used) / pct_per_year), 1)

        out.append({
            "device": dev,
            "model": latest.get("model", dev),
            "available": bool(latest.get("available", False)),
            "percentage_used": pct_used,
            "available_spare_pct": latest.get("available_spare_pct"),
            "estimated_waf": latest.get("estimated_waf"),
            "tb_written_total": round((latest.get("bytes_written_smart") or 0) / (1024**4), 3)
            if latest.get("bytes_written_smart")
            else None,
            "tb_per_day_observed": tb_day,
            "estimated_years_remaining": years_left,
            "trim_status": latest.get("trim_status", "unknown"),
            "error": latest.get("error"),
        })
    return out


def compare_runs(store: TelemetryStore, run_a: str, run_b: str) -> dict[str, Any]:
    """Compute an A/B performance diff between two named RunSessions."""
    a = store.query_run_summary(run_a)
    b = store.query_run_summary(run_b)
    if not a or not b:
        return {"error": "Mindestens eine Run-ID hat noch keine gespeicherten Samples.", "run_a": a, "run_b": b}

    metrics = [
        ("wall_sec", "Wall-Time (s)", "lower_better"),
        ("avg_cpu_pct", "CPU Ø (%)", "info"),
        ("peak_single_core_pct", "Single-Core Peak (%)", "lower_better"),
        ("avg_psi_cpu", "PSI CPU Ø (%)", "lower_better"),
        ("avg_psi_io", "PSI IO Ø (%)", "lower_better"),
        ("peak_ram_gb", "Peak RAM (GiB)", "lower_better"),
        ("avg_disk_mb_s", "Disk Ø (MB/s)", "info"),
        ("peak_iops", "Peak IOPS", "info"),
        ("peak_disk_latency_ms", "Peak Disk Latenz (ms)", "lower_better"),
        ("est_retransmits", "TCP Retransmits (est.)", "lower_better"),
    ]
    diff_rows: list[dict[str, Any]] = []
    for key, label, direction in metrics:
        va = float(a.get(key) or 0.0)
        vb = float(b.get(key) or 0.0)
        delta = vb - va
        pct = ((vb - va) / va * 100.0) if va > 0 else 0.0
        status = "neutral"
        if direction == "lower_better" and abs(pct) >= 5.0:
            status = "improved" if vb < va else "regressed"
        diff_rows.append({
            "metric": key,
            "label": label,
            "run_a": round(va, 3),
            "run_b": round(vb, 3),
            "delta": round(delta, 3),
            "delta_pct": round(pct, 1),
            "status": status,
        })
    return {"run_a": a, "run_b": b, "diff": diff_rows}


def build_ccd_isolation_plan(ccd_topology: dict[int, list[int]]) -> dict[str, Any]:
    """Generate ready-to-use systemd/taskset isolation commands for Trading vs Research Agents."""
    domains = sorted(ccd_topology.items())
    if len(domains) >= 2:
        ccd0_cores = ",".join(str(c) for c in domains[0][1])
        ccd1_cores = ",".join(str(c) for c in domains[1][1])
    elif len(domains) == 1:
        all_c = domains[0][1]
        mid = max(1, len(all_c) // 2)
        ccd0_cores = ",".join(str(c) for c in all_c[:mid])
        ccd1_cores = ",".join(str(c) for c in all_c[mid:])
    else:
        ccd0_cores = "0-3"
        ccd1_cores = "4-7"

    return {
        "topology": {str(k): v for k, v in domains},
        "trading_cores": ccd0_cores,
        "agent_cores": ccd1_cores,
        "commands": {
            "trading_systemd_run": (
                f"systemd-run --user --scope -p CPUWeight=500 -p IOWeight=500 "
                f"-p AllowedCPUs={ccd0_cores} -- taskset -c {ccd0_cores} <DEIN_TRADING_CMD>"
            ),
            "agents_systemd_run": (
                f"systemd-run --user --scope -p CPUWeight=50 -p IOWeight=50 "
                f"-p MemoryHigh=24G -p AllowedCPUs={ccd1_cores} -- taskset -c {ccd1_cores} <DEIN_AGENT_CMD>"
            ),
            "taskset_trading": f"taskset -c {ccd0_cores} <DEIN_TRADING_CMD>",
            "taskset_agents": f"taskset -c {ccd1_cores} <DEIN_AGENT_CMD>",
        },
    }


def export_ai_incident_bundle(store: TelemetryStore, minutes: float = 5.0) -> dict[str, Any]:
    """Create a compact Markdown + JSON incident bundle for AI-assisted optimization."""
    now = time.time()
    cutoff = now - minutes * 60.0
    snaps = [s for s in store.recent_snapshots(limit=store.config.ring_buffer_size) if s.ts_utc >= cutoff]
    if not snaps:
        snaps = store.recent_snapshots(limit=60)
    diags = [d for d in store.recent_diagnoses(limit=200) if d.ts_utc >= cutoff]
    spans = [sp for sp in store.recent_spans if sp.start_ts >= cutoff]

    latest = snaps[-1] if snaps else None
    peak_cpu = max((s.cpu.total_pct for s in snaps), default=0.0)
    peak_core = max((s.cpu.max_core_pct for s in snaps), default=0.0)
    peak_psi_io = max((s.psi.io.some_delta_pct for s in snaps), default=0.0)
    peak_psi_cpu = max((s.psi.cpu.some_delta_pct for s in snaps), default=0.0)
    peak_disk_lat = max(
        (max((d.avg_read_latency_ms for d in s.storage), default=0.0) for s in snaps),
        default=0.0,
    )

    lines = [
        f"# Bottleneck Inspector — AI Incident Bundle ({datetime.now(UTC).isoformat()})",
        f"- Zeitfenster: letzte {minutes} Min ({len(snaps)} Snapshots)",
        f"- Peak CPU Total: {peak_cpu:.1f}% | Peak Single-Core: {peak_core:.1f}%",
        f"- Peak PSI IO: {peak_psi_io:.1f}% | Peak PSI CPU: {peak_psi_cpu:.1f}% | Peak Disk Latency: {peak_disk_lat:.2f} ms",
        "",
        "## Erkannte Bottlenecks & Diagnosen",
    ]
    if diags:
        for d in diags[:20]:
            lines.append(f"- [{d.severity.upper()}] **{d.code}** (`{d.title}`): {d.summary} -> *{d.recommendation}*")
    else:
        lines.append("- Keine kritischen Diagnosen im Zeitfenster.")

    lines.append("")
    lines.append("## App-Spans")
    if spans:
        for sp in spans[-20:]:
            lines.append(f"- `{sp.name}` ({sp.workload_group}): {sp.duration_ms} ms | Score {sp.efficiency_score} | {sp.bottleneck_summary}")
    else:
        lines.append("- Keine App-Spans aufgezeichnet.")

    if latest and latest.top_processes:
        lines.append("")
        lines.append("## Top-Prozesse (letzter Snapshot)")
        for p in latest.top_processes[:10]:
            lines.append(
                f"- PID {p.pid} `{p.name}` [{p.workload_group}]: CPU {p.cpu_pct:.1f}%, "
                f"RSS {p.rss_bytes / (1024*1024):.0f} MB, R {p.read_mb_s:.2f}/W {p.write_mb_s:.2f} MB/s"
            )

    markdown = "\n".join(lines)
    out_file = store.config.data_dir / "bundles" / f"incident-{int(now)}.md"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(markdown, encoding="utf-8")

    return {
        "file": str(out_file),
        "markdown": markdown,
        "snapshot_count": len(snaps),
        "diagnosis_count": len(diags),
        "span_count": len(spans),
    }
