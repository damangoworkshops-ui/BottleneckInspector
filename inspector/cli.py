"""Command-line interface for Bottleneck Inspector."""

from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path

import uvicorn

from inspector.advisor import (
    build_ccd_isolation_plan,
    build_hardware_roi_report,
    export_ai_incident_bundle,
)
from inspector.benchmark import BenchmarkRunner
from inspector.collectors.firmware import collect_firmware_audit
from inspector.config import InspectorConfig
from inspector.engine import InspectorEngine
from inspector.offenders import inspect_process_offenders


def _cmd_serve(args: argparse.Namespace) -> int:
    cfg = InspectorConfig(host=args.host, port=args.port)
    from inspector.server import create_app

    app = create_app(config=cfg, start_loop=True)
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")
    return 0


def _cmd_snapshot(_args: argparse.Namespace) -> int:
    eng = InspectorEngine()
    eng.warmup()
    time.sleep(0.5)
    snap = eng.collect_once(record=False)
    print(json.dumps(snap.model_dump(), indent=2))
    return 0


def _cmd_doctor(_args: argparse.Namespace) -> int:
    eng = InspectorEngine()
    eng.warmup()
    time.sleep(0.3)
    snap = eng.collect_once(record=False)
    print("=== Bottleneck Inspector System Doctor ===")
    print(f"CPU Cores (logical): {len(snap.cpu.per_core)} | L3/CCD Domains: {len(snap.cpu.ccd_domains)}")
    for d in snap.cpu.ccd_domains:
        print(f"  CCD {d.domain_id}: cores {d.cores}")
    print(f"PSI Support: cpu={Path('/proc/pressure/cpu').exists()}, mem={Path('/proc/pressure/memory').exists()}, io={Path('/proc/pressure/io').exists()}")
    print(f"RAM: {snap.memory.total_bytes / (1024**3):.1f} GiB (Used {snap.memory.used_pct:.1f}%)")
    print("Storage:")
    for blk in snap.storage:
        cap = " [SLOT-CAP!]" if blk.pcie_slot_bottleneck else ""
        print(f"  - {blk.device}: {blk.model} | cur={blk.pcie_current_speed} x{blk.pcie_current_width} | max={blk.pcie_max_speed} | root={blk.pcie_root_max_speed}{cap} | temp={blk.temp_c}C")
    print("GPUs:")
    for g in snap.gpus:
        print(f"  - {g.id}: {g.name} | busy={g.busy_pct}% | temp={g.temp_c}C")
    print(f"NPU: present={snap.npu.present} ({snap.npu.note})")
    print(f"Tools: nvme={shutil.which('nvme') or 'MISSING'}, smartctl={shutil.which('smartctl') or 'MISSING'}, fstrim={shutil.which('fstrim') or 'MISSING'}")
    return 0


def _cmd_smart(_args: argparse.Namespace) -> int:
    eng = InspectorEngine()
    samples = eng.trigger_smart_sample()
    print(json.dumps([s.model_dump() for s in samples], indent=2))
    return 0


def _cmd_roi(args: argparse.Namespace) -> int:
    eng = InspectorEngine()
    report = build_hardware_roi_report(eng.store, hours=args.hours)
    print(json.dumps(report, indent=2))
    return 0


def _cmd_isolate(_args: argparse.Namespace) -> int:
    eng = InspectorEngine()
    plan = build_ccd_isolation_plan(eng.cpu.get_ccd_topology())
    print(json.dumps(plan, indent=2))
    return 0


def _cmd_bundle(args: argparse.Namespace) -> int:
    eng = InspectorEngine()
    res = export_ai_incident_bundle(eng.store, minutes=args.minutes)
    print(f"Bundle written: {res['file']}")
    print(res["markdown"])
    return 0


def _cmd_bench(args: argparse.Namespace) -> int:
    eng = InspectorEngine()
    runner = BenchmarkRunner(eng.store)
    tdir = Path(args.path) if args.path else None
    res = runner.run_suite_sync(
        suite=args.suite,
        target_dir=tdir,
        on_progress=lambda msg: print(f"[bench] {msg}", flush=True),
    )
    print(json.dumps(res, indent=2))
    return 0


def _cmd_offenders(_args: argparse.Namespace) -> int:
    eng = InspectorEngine()
    eng.warmup()
    time.sleep(0.2)
    snap = eng.collect_once(record=False)
    pids = [p.pid for p in snap.top_processes[:10]]
    print(json.dumps(inspect_process_offenders(pids), indent=2))
    return 0


def _cmd_compact(_args: argparse.Namespace) -> int:
    eng = InspectorEngine()
    res = [eng.store.compact_parquet(sub) for sub in ("samples", "diagnoses", "smart", "spans")]
    print(json.dumps({"compacted": res, "stats": eng.store.storage_stats()}, indent=2))
    return 0


def _cmd_firmware(_args: argparse.Namespace) -> int:
    print(json.dumps(collect_firmware_audit(), indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="inspector", description="Linux Bottleneck Inspector CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve", help="Start live telemetry daemon & web dashboard")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8490)
    p_serve.set_defaults(func=_cmd_serve)

    p_snap = sub.add_parser("snapshot", help="Take one live telemetry snapshot and print JSON")
    p_snap.set_defaults(func=_cmd_snapshot)

    p_doc = sub.add_parser("doctor", help="Check hardware topology, PCIe slots, PSI, GPU/NPU, SMART tools")
    p_doc.set_defaults(func=_cmd_doctor)

    p_smart = sub.add_parser("smart", help="Sample NVMe SMART wear, WAF, and TRIM status")
    p_smart.set_defaults(func=_cmd_smart)

    p_roi = sub.add_parser("roi", help="Compute Hardware-ROI & scaling report from recorded telemetry")
    p_roi.add_argument("--hours", type=float, default=24.0)
    p_roi.set_defaults(func=_cmd_roi)

    p_iso = sub.add_parser("isolate", help="Print CCD-pinning & cgroup isolation commands")
    p_iso.set_defaults(func=_cmd_isolate)

    p_bun = sub.add_parser("bundle", help="Export AI Incident Bundle Markdown")
    p_bun.add_argument("--minutes", type=float, default=5.0)
    p_bun.set_defaults(func=_cmd_bundle)

    p_bench = sub.add_parser("bench", help="Run CrystalDiskMark/Cinebench/STREAM/Concurrency benchmarks")
    p_bench.add_argument("--suite", choices=["quick", "storage", "cpu", "memory", "concurrency", "full"], default="quick")
    p_bench.add_argument("--path", default=None, help="Target directory for CrystalDiskMark storage test (e.g. /mnt/nvme1)")
    p_bench.set_defaults(func=_cmd_bench)

    p_off = sub.add_parser("offenders", help="Inspect open TCP sockets & data files of top processes")
    p_off.set_defaults(func=_cmd_offenders)

    p_cmp = sub.add_parser("compact", help="Compact small Parquet partition files into single zstd Parquet files")
    p_cmp.set_defaults(func=_cmd_compact)

    p_fw = sub.add_parser("firmware", help="Audit BIOS, Kernel, NVMe, GPU, and NIC drivers & firmware")
    p_fw.set_defaults(func=_cmd_firmware)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
