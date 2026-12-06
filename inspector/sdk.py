"""Zero-dependency client SDK for tagging application phases (spans) in Bottleneck Inspector."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any


class BottleneckClient:
    """Lightweight client to correlate Moneypenny/Agent code phases with kernel bottlenecks."""

    def __init__(self, base_url: str = "http://127.0.0.1:8490", app: str = "moneypenny", workload_group: str = "trading-core") -> None:
        self.base_url = base_url.rstrip("/")
        self.app = app
        self.workload_group = workload_group

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=0.4) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            # Never fail host application if inspector daemon is offline
            return None

    @contextmanager
    def span(self, name: str, **tags: str | float | int) -> Iterator[str]:
        span_id = uuid.uuid4().hex[:12]
        self._post(
            "/api/v1/spans/start",
            {
                "span_id": span_id,
                "name": name,
                "app": self.app,
                "workload_group": self.workload_group,
                "start_ts": time.time(),
                "tags": tags,
            },
        )
        status = "ok"
        try:
            yield span_id
        except BaseException:
            status = "error"
            raise
        finally:
            self._post(
                "/api/v1/spans/end",
                {"span_id": span_id, "status": status, "tags": tags},
            )
