"""FastAPI server, WebSocket live telemetry hub, and static dashboard host."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from inspector import __version__
from inspector.advisor import (
    build_ccd_isolation_plan,
    build_hardware_roi_report,
    compare_runs,
    export_ai_incident_bundle,
)
from inspector.benchmark import BenchmarkRunner
from inspector.collectors.firmware import collect_firmware_audit
from inspector.config import InspectorConfig
from inspector.engine import InspectorEngine
from inspector.models import AppSpan
from inspector.offenders import inspect_process_offenders

_WEB_DIR = Path(__file__).parent / "web"


class RunStartRequest(BaseModel):
    label: str
    notes: str = ""


class RunStopRequest(BaseModel):
    run_id: str | None = None


class SpanStartRequest(BaseModel):
    span_id: str | None = None
    name: str
    app: str = "external"
    workload_group: str = "trading-core"
    start_ts: float | None = None
    tags: dict[str, str | float | int] = Field(default_factory=dict)


class SpanEndRequest(BaseModel):
    span_id: str
    status: str = "ok"
    tags: dict[str, str | float | int] = Field(default_factory=dict)


class BenchmarkRunRequest(BaseModel):
    suite: str = "quick"
    target_dir: str | None = None


def create_app(config: InspectorConfig | None = None, start_loop: bool = True) -> FastAPI:
    engine = InspectorEngine(config=config)
    bench_runner = BenchmarkRunner(engine.store)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if start_loop:
            await engine.start()
        yield
        if start_loop:
            await engine.stop()
        else:
            engine.store.flush()

    app = FastAPI(title="Bottleneck Inspector", version=__version__, lifespan=lifespan)
    app.state.engine = engine
    app.state.bench_runner = bench_runner
    bg_tasks: set[asyncio.Task[Any]] = set()

    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        latest = engine.store.latest_snapshot()
        return {
            "status": "ok",
            "version": __version__,
            "data_dir": str(engine.config.data_dir),
            "ring_samples": len(engine.store.ring),
            "active_run_id": engine.store.active_run_id,
            "sampling_mode": latest.sampling_mode if latest else "idle",
        }

    @app.get("/api/v1/snapshot/latest")
    def snapshot_latest() -> dict[str, Any]:
        latest = engine.store.latest_snapshot()
        if latest is None:
            latest = engine.collect_once(record=False)
        return latest.model_dump()

    @app.get("/api/v1/snapshots/recent")
    def snapshots_recent(limit: int = 120) -> list[dict[str, Any]]:
        return [s.model_dump() for s in engine.store.recent_snapshots(limit=min(limit, 600))]

    @app.get("/api/v1/snapshots/history")
    def snapshots_history(minutes: float = 60.0, limit: int = 500) -> list[dict[str, Any]]:
        import time

        cutoff = time.time() - (minutes * 60.0)
        return engine.store.query_samples_duckdb(min_ts_utc=cutoff, limit=min(limit, 5000))

    @app.get("/api/v1/diagnoses")
    def diagnoses(limit: int = 100) -> list[dict[str, Any]]:
        return [d.model_dump() for d in engine.store.recent_diagnoses(limit=min(limit, 400))]

    @app.get("/api/v1/smart")
    def smart_status() -> dict[str, Any]:
        latest = [s.model_dump() for s in engine.store.latest_smart.values()]
        if not latest:
            latest = [s.model_dump() for s in engine.trigger_smart_sample()]
        history = engine.store.query_smart_history(limit=100)
        return {"latest": latest, "history": history}

    @app.get("/api/v1/firmware")
    def firmware_audit() -> dict[str, Any]:
        return collect_firmware_audit()

    @app.post("/api/v1/smart/sample")
    def smart_trigger() -> dict[str, Any]:
        samples = engine.trigger_smart_sample()
        return {"samples": [s.model_dump() for s in samples]}

    @app.get("/api/v1/roi")
    def hardware_roi(hours: float = 24.0) -> dict[str, Any]:
        return build_hardware_roi_report(engine.store, hours=hours)

    @app.get("/api/v1/isolation")
    def isolation_plan() -> dict[str, Any]:
        return build_ccd_isolation_plan(engine.cpu.get_ccd_topology())

    @app.get("/api/v1/runs")
    def list_runs() -> dict[str, Any]:
        active_id, runs = engine.store.list_runs()
        return {
            "active_run_id": active_id,
            "runs": [r.model_dump() for r in runs],
        }

    @app.post("/api/v1/runs/start")
    def start_run(req: RunStartRequest) -> dict[str, Any]:
        sess = engine.store.start_run(label=req.label, notes=req.notes)
        return sess.model_dump()

    @app.post("/api/v1/runs/stop")
    def stop_run(req: RunStopRequest) -> dict[str, Any]:
        sess = engine.store.stop_run(run_id=req.run_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Keine passende aktive Run-Session gefunden.")
        return sess.model_dump()

    @app.get("/api/v1/runs/diff")
    def runs_diff(run_a: str, run_b: str) -> dict[str, Any]:
        return compare_runs(engine.store, run_a=run_a, run_b=run_b)

    @app.get("/api/v1/spans")
    def list_spans() -> dict[str, Any]:
        return {
            "active": [sp.model_dump() for sp in engine.store.list_active_spans()],
            "recent": [sp.model_dump() for sp in engine.store.list_recent_spans(limit=50)],
        }

    @app.post("/api/v1/spans/start")
    def span_start(req: SpanStartRequest) -> dict[str, Any]:
        import time

        sp = AppSpan(
            span_id=req.span_id or uuid.uuid4().hex[:12],
            name=req.name,
            app=req.app,
            workload_group=req.workload_group,
            start_ts=req.start_ts or time.time(),
            tags=req.tags,
        )
        engine.store.record_span_start(sp)
        return sp.model_dump()

    @app.post("/api/v1/spans/end")
    def span_end(req: SpanEndRequest) -> dict[str, Any]:
        sp = engine.store.record_span_end(req.span_id, status=req.status, tags=req.tags)
        if not sp:
            raise HTTPException(status_code=404, detail="Span nicht gefunden.")
        return sp.model_dump()

    @app.post("/api/v1/bundle")
    def create_bundle(minutes: float = 5.0) -> dict[str, Any]:
        return export_ai_incident_bundle(engine.store, minutes=minutes)

    @app.get("/api/v1/benchmarks/status")
    def benchmark_status() -> dict[str, Any]:
        st = bench_runner.state
        return {
            "running": st.running,
            "suite": st.suite,
            "progress": st.progress,
            "started_iso": st.started_iso,
            "finished_iso": st.finished_iso,
            "last_result": st.last_result,
            "history": st.history,
        }

    @app.post("/api/v1/benchmarks/run")
    async def benchmark_run(req: BenchmarkRunRequest) -> dict[str, Any]:
        if not bench_runner.try_mark_running(req.suite):
            raise HTTPException(status_code=409, detail="Ein Benchmark laeuft bereits.")
        tdir = Path(req.target_dir) if req.target_dir else None
        task = asyncio.create_task(
            asyncio.to_thread(bench_runner.run_suite_sync, req.suite, tdir, None, True)
        )
        bg_tasks.add(task)
        task.add_done_callback(bg_tasks.discard)
        return {"status": "started", "suite": req.suite}

    @app.get("/api/v1/offenders")
    def offenders(limit: int = 10) -> dict[str, Any]:
        latest = engine.store.latest_snapshot()
        if latest is None:
            latest = engine.collect_once(record=False)
        pids = [p.pid for p in latest.top_processes[:limit]]
        return {"offenders": inspect_process_offenders(pids)}

    @app.get("/api/v1/storage/stats")
    def storage_stats() -> dict[str, Any]:
        return engine.store.storage_stats()

    @app.post("/api/v1/storage/compact")
    def storage_compact() -> dict[str, Any]:
        results = [
            engine.store.compact_parquet(sub)
            for sub in ("samples", "diagnoses", "smart", "spans")
        ]
        return {"compacted": results, "stats": engine.store.storage_stats()}

    @app.get("/api/v1/roofline")
    def roofline() -> dict[str, Any]:
        latest = engine.store.latest_snapshot() or engine.collect_once(record=False)
        # Derive ceilings from real benchmark results if present, else conservative hardware defaults
        cdm = (bench_runner.state.last_result or {}).get("results", {}).get("storage_cdm", {})
        seq_max_mb = cdm.get("profiles", {}).get("SEQ1M_Q8T1", {}).get("read_mb_s") or 6500.0
        max_disk_mb = sum(d.read_mb_s + d.write_mb_s for d in latest.storage)
        max_nic_pct = max((n.line_rate_pct or 0.0 for n in latest.network.interfaces if n.kind != "loopback"), default=0.0)
        return {
            "cpu_pct": latest.cpu.total_pct,
            "single_core_pct": latest.cpu.max_core_pct,
            "ram_pct": latest.memory.used_pct,
            "storage_pct": round(min(100.0, 100.0 * max_disk_mb / max(1.0, float(seq_max_mb))), 1),
            "storage_ceiling_mb_s": seq_max_mb,
            "network_pct": round(max_nic_pct, 1),
        }

    @app.websocket("/ws/live")
    async def ws_live(websocket: WebSocket) -> None:
        await websocket.accept()
        q = engine.subscribe()
        try:
            latest = engine.store.latest_snapshot()
            if latest is not None:
                await websocket.send_json(
                    {
                        "type": "telemetry",
                        "snapshot": latest.model_dump(),
                        "diagnoses": [d.model_dump() for d in engine.store.recent_diagnoses(limit=25)],
                        "active_run_id": engine.store.active_run_id,
                        "active_spans": [sp.model_dump() for sp in engine.store.list_active_spans()],
                        "recent_spans": [sp.model_dump() for sp in engine.store.list_recent_spans(limit=15)],
                    }
                )
            while True:
                msg = await q.get()
                await websocket.send_json(msg)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            engine.unsubscribe(q)

    if _WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(_WEB_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(_WEB_DIR / "index.html")

    return app


app = create_app()
