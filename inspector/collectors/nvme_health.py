"""NVMe SMART wear, Write Amplification Factor (WAF), thermal throttle & TRIM audit collector."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from inspector.collectors.utils import read_int, read_text
from inspector.models import NvmeSmartSample


def _parse_int_field(data: dict[str, object], *keys: str) -> int | None:
    for k in keys:
        if k in data and data[k] is not None:
            try:
                return int(str(data[k]).replace(",", ""))
            except ValueError:
                continue
    return None


def _check_fstrim_status() -> tuple[str | None, str]:
    """Check systemd fstrim.timer last trigger / mount discard options."""
    try:
        res = subprocess.run(
            ["systemctl", "show", "fstrim.timer", "--property=LastTriggerUSec,ActiveState"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            props: dict[str, str] = {}
            for line in res.stdout.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    props[k.strip()] = v.strip()
            active = props.get("ActiveState", "unknown")
            last = props.get("LastTriggerUSec", "")
            return (last if last and last != "n/a" else None, f"fstrim.timer={active}")
    except (OSError, subprocess.SubprocessError):
        pass
    return None, "fstrim.timer status unavailable"


class NvmeHealthCollector:
    """Low-frequency NVMe SMART & wear sampler with WAF calculation."""

    def __init__(self) -> None:
        self._last_smart_bytes: dict[str, int] = {}
        self._last_host_bytes: dict[str, int] = {}

    @staticmethod
    def _host_written_bytes(ctrl_name: str) -> int | None:
        total = 0
        found = False
        for ns_dir in Path("/sys/block").glob(f"{ctrl_name}n*"):
            stat_raw = read_text(ns_dir / "stat")
            if not stat_raw:
                continue
            fields = stat_raw.split()
            if len(fields) >= 7:
                try:
                    total += int(fields[6]) * 512
                    found = True
                except ValueError:
                    continue
        return total if found else None

    @staticmethod
    def _sysfs_temp(ctrl_path: Path) -> float | None:
        for base in (ctrl_path, ctrl_path / "device"):
            for hw in sorted(list(base.glob("hwmon*")) + list(base.glob("hwmon/hwmon*"))):
                if not hw.is_dir():
                    continue
                t = read_int(hw / "temp1_input")
                if t is not None and -50000 < t < 200000:
                    return round(t / 1000.0, 1)
        return None

    def _run_nvme_cli(self, dev_node: str) -> dict[str, object] | None:
        nvme_bin = shutil.which("nvme")
        if not nvme_bin:
            return None
        for cmd in ([nvme_bin, "smart-log", dev_node, "-o", "json"], ["sudo", "-n", nvme_bin, "smart-log", dev_node, "-o", "json"]):
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=3.0, check=False)
                if res.returncode == 0 and res.stdout.strip().startswith("{"):
                    return json.loads(res.stdout)
            except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
                continue
        return None

    def _run_smartctl(self, dev_node: str) -> dict[str, object] | None:
        smart_bin = shutil.which("smartctl")
        if not smart_bin:
            return None
        for cmd in ([smart_bin, "-A", "-j", dev_node], ["sudo", "-n", smart_bin, "-A", "-j", dev_node]):
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=3.0, check=False)
                if res.stdout.strip().startswith("{"):
                    data = json.loads(res.stdout)
                    if "nvme_smart_health_information_log" in data:
                        return data["nvme_smart_health_information_log"]
            except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
                continue
        return None

    def sample_all(self) -> list[NvmeSmartSample]:
        samples: list[NvmeSmartSample] = []
        nvme_root = Path("/sys/class/nvme")
        if not nvme_root.exists():
            return samples

        now = time.time()
        iso = datetime.now(UTC).isoformat()
        trim_last, trim_status = _check_fstrim_status()

        for ctrl_path in sorted(nvme_root.glob("nvme*")):
            if not re.match(r"^nvme\d+$", ctrl_path.name):
                continue
            ctrl = ctrl_path.name
            dev_node = f"/dev/{ctrl}"
            model = read_text(ctrl_path / "model") or ctrl
            host_written = self._host_written_bytes(ctrl)

            raw = self._run_nvme_cli(dev_node)
            source: str = "nvme-cli"
            if raw is None:
                raw = self._run_smartctl(dev_node)
                source = "smartctl"

            if raw is None:
                samples.append(
                    NvmeSmartSample(
                        ts_utc=now,
                        iso_time=iso,
                        device=ctrl,
                        model=model,
                        source="sysfs-fallback",
                        available=False,
                        error="nvme-cli/smartctl nicht installiert oder ohne Root-Leserechte fuer /dev/nvme*",
                        temperature_c=self._sysfs_temp(ctrl_path),
                        host_written_bytes_kernel=host_written,
                        trim_last_run_iso=trim_last,
                        trim_status=trim_status,
                    )
                )
                continue

            # NVMe data_units_written: 1 unit = 1000 * 512 bytes = 512,000 bytes
            du_read = _parse_int_field(raw, "data_units_read")
            du_written = _parse_int_field(raw, "data_units_written")
            bytes_read_smart = du_read * 512_000 if du_read is not None else None
            bytes_written_smart = du_written * 512_000 if du_written is not None else None

            temp_raw = _parse_int_field(raw, "temperature")
            temp_c: float | None = None
            if temp_raw is not None:
                # nvme-cli reports Kelvin (e.g., 312 -> 38.85 C) or Celsius depending on version
                temp_c = round(temp_raw - 273.15, 1) if temp_raw > 200 else float(temp_raw)
            if temp_c is None:
                temp_c = self._sysfs_temp(ctrl_path)

            waf: float | None = None
            if bytes_written_smart is not None and host_written is not None:
                prev_smart = self._last_smart_bytes.get(ctrl)
                prev_host = self._last_host_bytes.get(ctrl)
                self._last_smart_bytes[ctrl] = bytes_written_smart
                self._last_host_bytes[ctrl] = host_written
                if prev_smart is not None and prev_host is not None:
                    d_smart = bytes_written_smart - prev_smart
                    d_host = host_written - prev_host
                    if d_host > 1_048_576:  # at least 1 MB delta to avoid noise
                        waf = round(max(0.0, d_smart / d_host), 2)

            samples.append(
                NvmeSmartSample(
                    ts_utc=now,
                    iso_time=iso,
                    device=ctrl,
                    model=model,
                    source=source,  # type: ignore[arg-type]
                    available=True,
                    critical_warning=_parse_int_field(raw, "critical_warning") or 0,
                    temperature_c=temp_c,
                    available_spare_pct=_parse_int_field(raw, "avail_spare", "available_spare"),
                    available_spare_threshold_pct=_parse_int_field(raw, "spare_thresh", "available_spare_threshold"),
                    percentage_used=_parse_int_field(raw, "percent_used", "percentage_used"),
                    data_units_read=du_read,
                    data_units_written=du_written,
                    bytes_read_smart=bytes_read_smart,
                    bytes_written_smart=bytes_written_smart,
                    host_written_bytes_kernel=host_written,
                    estimated_waf=waf,
                    power_on_hours=_parse_int_field(raw, "power_on_hours"),
                    unsafe_shutdowns=_parse_int_field(raw, "unsafe_shutdowns"),
                    media_errors=_parse_int_field(raw, "media_errors"),
                    num_err_log_entries=_parse_int_field(raw, "num_err_log_entries"),
                    warning_temp_time_min=_parse_int_field(raw, "warning_temp_time"),
                    critical_comp_time_min=_parse_int_field(raw, "critical_comp_time"),
                    thermal_t1_transitions=_parse_int_field(raw, "thm_temp1_trans_count"),
                    thermal_t2_transitions=_parse_int_field(raw, "thm_temp2_trans_count"),
                    trim_last_run_iso=trim_last,
                    trim_status=trim_status,
                )
            )
        return samples
