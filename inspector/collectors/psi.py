"""Linux Pressure Stall Information (/proc/pressure/*) collector."""

from __future__ import annotations

from inspector.collectors.utils import read_text
from inspector.models import PsiMetric, PsiMetrics


class PsiCollector:
    """Reads kernel PSI counters and computes interval-exact stall percentages."""

    def __init__(self) -> None:
        self._prev_totals: dict[str, tuple[int, int]] = {}

    def _read_one(self, kind: str, dt: float) -> PsiMetric:
        text = read_text(f"/proc/pressure/{kind}")
        if not text:
            return PsiMetric()
        parsed: dict[str, dict[str, float]] = {}
        for line in text.splitlines():
            parts = line.split()
            if not parts:
                continue
            scope = parts[0]
            kv: dict[str, float] = {}
            for item in parts[1:]:
                if "=" in item:
                    k, v = item.split("=", 1)
                    try:
                        kv[k] = float(v)
                    except ValueError:
                        continue
            parsed[scope] = kv

        some = parsed.get("some", {})
        full = parsed.get("full", {})
        some_tot = int(some.get("total", 0.0))
        full_tot = int(full.get("total", 0.0))
        prev = self._prev_totals.get(kind)
        self._prev_totals[kind] = (some_tot, full_tot)

        some_delta_pct = 0.0
        full_delta_pct = 0.0
        if prev is not None and dt > 0:
            d_some = max(0, some_tot - prev[0])
            d_full = max(0, full_tot - prev[1])
            dt_us = dt * 1_000_000.0
            some_delta_pct = min(100.0, round(100.0 * d_some / dt_us, 2))
            full_delta_pct = min(100.0, round(100.0 * d_full / dt_us, 2))

        return PsiMetric(
            some_avg10=round(some.get("avg10", 0.0), 2),
            some_avg60=round(some.get("avg60", 0.0), 2),
            some_avg300=round(some.get("avg300", 0.0), 2),
            full_avg10=round(full.get("avg10", 0.0), 2),
            full_avg60=round(full.get("avg60", 0.0), 2),
            some_delta_pct=some_delta_pct,
            full_delta_pct=full_delta_pct,
        )

    def sample(self, dt: float) -> PsiMetrics:
        return PsiMetrics(
            cpu=self._read_one("cpu", dt),
            memory=self._read_one("memory", dt),
            io=self._read_one("io", dt),
        )
