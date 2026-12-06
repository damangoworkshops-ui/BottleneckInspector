"""Hardware temperature sensor discovery from /sys/class/hwmon."""

from __future__ import annotations

from pathlib import Path

from inspector.collectors.utils import read_int, read_text
from inspector.models import ThermalSensor


class ThermalCollector:
    """Reads all available hwmon temperature sensors."""

    def sample(self) -> list[ThermalSensor]:
        sensors: list[ThermalSensor] = []
        hwmon_root = Path("/sys/class/hwmon")
        if not hwmon_root.exists():
            return sensors
        for hw in sorted(hwmon_root.glob("hwmon*")):
            chip = read_text(hw / "name") or hw.name
            for inp in sorted(hw.glob("temp*_input")):
                val = read_int(inp)
                if val is None or val <= -50000 or val > 200000:
                    continue
                idx = inp.name.split("_")[0]
                label = read_text(hw / f"{idx}_label") or idx
                sensors.append(
                    ThermalSensor(
                        hwmon=hw.name,
                        chip=chip,
                        label=label,
                        temp_c=round(val / 1000.0, 1),
                    )
                )
        return sensors
