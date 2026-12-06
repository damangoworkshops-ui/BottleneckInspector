"""GPU (AMD sysfs / DRM / optional Intel & NVIDIA) and NPU (/dev/accel) collector."""

from __future__ import annotations

import re
from pathlib import Path

from inspector.collectors.utils import read_int, read_text
from inspector.models import GpuMetric, NpuStatus


def _active_dpm_mhz(raw: str) -> float | None:
    for line in raw.splitlines():
        if "*" in line:
            m = re.search(r"(\d+)\s*Mhz", line, re.I)
            if m:
                return float(m.group(1))
    return None


class AcceleratorCollector:
    """Reads GPU metrics from Linux DRM sysfs and probes /dev/accel* for NPUs."""

    def sample(self) -> tuple[list[GpuMetric], NpuStatus]:
        gpus: list[GpuMetric] = []
        drm_root = Path("/sys/class/drm")
        if drm_root.exists():
            for card in sorted(drm_root.glob("card[0-9]*")):
                if "-" in card.name:
                    continue
                dev = card / "device"
                if not dev.exists():
                    continue
                uevent = read_text(dev / "uevent")
                driver = ""
                for line in uevent.splitlines():
                    if line.startswith("DRIVER="):
                        driver = line.split("=", 1)[1].strip()
                if not driver:
                    continue

                vendor_hex = read_text(dev / "vendor").lower()
                vendor = {
                    "0x1002": "AMD",
                    "0x10de": "NVIDIA",
                    "0x8086": "Intel",
                }.get(vendor_hex, vendor_hex or "GPU")

                busy = read_int(dev / "gpu_busy_percent")
                vram_tot = read_int(dev / "mem_info_vram_total")
                vram_used = read_int(dev / "mem_info_vram_used")
                gtt_tot = read_int(dev / "mem_info_gtt_total")
                gtt_used = read_int(dev / "mem_info_gtt_used")
                sclk = _active_dpm_mhz(read_text(dev / "pp_dpm_sclk"))
                mclk = _active_dpm_mhz(read_text(dev / "pp_dpm_mclk"))

                temp_c: float | None = None
                power_w: float | None = None
                for hw in sorted(dev.glob("hwmon/hwmon*")):
                    t = read_int(hw / "temp1_input")
                    if t is not None:
                        temp_c = round(t / 1000.0, 1)
                    p = read_int(hw / "power1_average") or read_int(hw / "power1_input")
                    if p is not None:
                        power_w = round(p / 1_000_000.0, 2)
                    break

                spillover = bool(
                    vram_tot
                    and vram_used
                    and gtt_used
                    and (vram_used / vram_tot) > 0.90
                    and gtt_used > 256 * 1024 * 1024
                )

                gpus.append(
                    GpuMetric(
                        id=card.name,
                        vendor=vendor,
                        name=f"{vendor} ({driver})",
                        driver=driver,
                        busy_pct=float(busy) if busy is not None else None,
                        vram_total_bytes=vram_tot,
                        vram_used_bytes=vram_used,
                        gtt_total_bytes=gtt_tot,
                        gtt_used_bytes=gtt_used,
                        sclk_mhz=sclk,
                        mclk_mhz=mclk,
                        temp_c=temp_c,
                        power_watts=power_w,
                        vram_spillover=spillover,
                    )
                )

        npu = self._probe_npu()
        return gpus, npu

    @staticmethod
    def _probe_npu() -> NpuStatus:
        accel_sys = Path("/sys/class/accel")
        if accel_sys.exists():
            devs = sorted(accel_sys.glob("accel*"))
            if devs:
                d = devs[0]
                dev_dir = d / "device"
                uevent = read_text(dev_dir / "uevent")
                driver = None
                for line in uevent.splitlines():
                    if line.startswith("DRIVER="):
                        driver = line.split("=", 1)[1].strip()
                name = read_text(dev_dir / "product_name") or read_text(dev_dir / "device") or d.name
                busy = read_int(dev_dir / "npu_busy_time_us")
                return NpuStatus(
                    present=True,
                    device=f"/dev/accel/{d.name}",
                    driver=driver,
                    name=name,
                    busy_pct=float(busy) if busy is not None else None,
                    note="NPU active via Linux accel subsystem",
                )
        return NpuStatus(
            present=False,
            note="Kein /dev/accel* NPU-Geraet auf diesem Host aktiv",
        )
