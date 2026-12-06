"""FastAPI REST & WebSocket integration tests."""

from __future__ import annotations

from fastapi.testclient import TestClient

from inspector.config import InspectorConfig
from inspector.server import create_app


def test_api_endpoints_and_spans(tmp_path) -> None:
    cfg = InspectorConfig(data_dir=tmp_path, flush_batch_size=5)
    app = create_app(config=cfg, start_loop=False)

    with TestClient(app) as client:
        r = client.get("/api/v1/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        snap = client.get("/api/v1/snapshot/latest")
        assert snap.status_code == 200
        assert "cpu" in snap.json()

        iso = client.get("/api/v1/isolation")
        assert iso.status_code == 200
        assert "trading_cores" in iso.json()

        r_start = client.post("/api/v1/runs/start", json={"label": "TestRun"})
        assert r_start.status_code == 200
        rid = r_start.json()["run_id"]

        sp_start = client.post("/api/v1/spans/start", json={"name": "backtest_step", "app": "moneypenny"})
        assert sp_start.status_code == 200
        sp_id = sp_start.json()["span_id"]

        sp_end = client.post("/api/v1/spans/end", json={"span_id": sp_id, "status": "ok"})
        assert sp_end.status_code == 200
        assert sp_end.json()["duration_ms"] is not None

        r_stop = client.post("/api/v1/runs/stop", json={"run_id": rid})
        assert r_stop.status_code == 200

        bundle = client.post("/api/v1/bundle?minutes=5")
        assert bundle.status_code == 200
        assert "markdown" in bundle.json()

        page = client.get("/")
        assert page.status_code == 200
        assert "BOTTLENECK INSPECTOR" in page.text

        off = client.get("/api/v1/offenders")
        assert off.status_code == 200
        assert "offenders" in off.json()

        roof = client.get("/api/v1/roofline")
        assert roof.status_code == 200
        assert "cpu_pct" in roof.json()

        st = client.get("/api/v1/storage/stats")
        assert st.status_code == 200
        assert "tables" in st.json()

        cmp = client.post("/api/v1/storage/compact")
        assert cmp.status_code == 200
        assert "compacted" in cmp.json()

        fw = client.get("/api/v1/firmware")
        assert fw.status_code == 200
        assert "system" in fw.json()
        assert "nvme" in fw.json()
