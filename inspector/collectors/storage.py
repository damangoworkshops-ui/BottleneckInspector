"""Block storage, NVMe IOPS/latency/QD, PCIe link speed & root-port bottleneck collector."""

from __future__ import annotations

import re
from pathlib import Path

from inspector.collectors.utils import read_int, read_text
from inspector.models import BlockDeviceMetric


def _parse_pcie_gt(spec: str) -> float | None:
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*GT/s", spec)
    return float(m.group(1)) if m else None


def _active_scheduler(raw: str) -> str:
    m = re.search(r"\[([^\]]+)\]", raw)
    return m.group(1) if m else raw


class StorageCollector:
    """Collects per-device IOPS, MB/s, latency, Queue Depth, PCIe link status, and temp."""

    def __init__(self) -> None:
        self._prev_stat: dict[str, tuple[int, ...]] = {}

    def _nvme_ctrl_info(self, dev: str) -> dict[str, object]:
        info: dict[str, object] = {}
        # dev e.g. nvme0n1 -> ctrl nvme0
        ctrl_match = re.match(r"^(nvme\d+)n\d+$", dev)
        if not ctrl_match:
            return info
        ctrl = ctrl_match.group(1)
        ctrl_path = Path(f"/sys/class/nvme/{ctrl}")
        if not ctrl_path.exists():
            return info

        info["model"] = read_text(ctrl_path / "model")
        info["firmware"] = read_text(ctrl_path / "firmware_rev")
        info["transport"] = read_text(ctrl_path / "transport") or "nvme"

        dev_dir = ctrl_path / "device"
        cur_spd = read_text(dev_dir / "current_link_speed")
        max_spd = read_text(dev_dir / "max_link_speed")
        cur_w = read_int(dev_dir / "current_link_width")
        max_w = read_int(dev_dir / "max_link_width")
        root_max_spd = read_text(dev_dir / ".." / "max_link_speed")

        info["pcie_current_speed"] = cur_spd or None
        info["pcie_max_speed"] = max_spd or None
        info["pcie_current_width"] = cur_w
        info["pcie_max_width"] = max_w
        info["pcie_root_max_speed"] = root_max_spd or None

        max_gt = _parse_pcie_gt(max_spd)
        root_gt = _parse_pcie_gt(root_max_spd)
        cur_gt = _parse_pcie_gt(cur_spd)
        slot_bottleneck = bool(
            (max_gt and root_gt and root_gt < max_gt)
            or (max_gt and cur_gt and cur_gt < max_gt)
            or (max_w and cur_w and cur_w < max_w)
        )
        info["pcie_slot_bottleneck"] = slot_bottleneck

        # Temperature from hwmon under ctrl_path/hwmon* or ctrl_path/device/hwmon*
        temp_c: float | None = None
        for hw_base in (ctrl_path, dev_dir):
            for hw in sorted(list(hw_base.glob("hwmon*")) + list(hw_base.glob("hwmon/hwmon*"))):
                if not hw.is_dir():
                    continue
                t = read_int(hw / "temp1_input")
                if t is not None and -50000 < t < 200000:
                    temp_c = round(t / 1000.0, 1)
                    break
            if temp_c is not None:
                break
        info["temp_c"] = temp_c
        return info

    def sample(self, dt: float) -> list[BlockDeviceMetric]:
        results: list[BlockDeviceMetric] = []
        sys_block = Path("/sys/block")
        if not sys_block.exists():
            return results

        for bdev in sorted(sys_block.iterdir()):
            name = bdev.name
            if name.startswith(("loop", "ram", "zram", "dm-", "sr")):
                continue
            stat_raw = read_text(bdev / "stat")
            if not stat_raw:
                continue
            fields = [int(x) for x in stat_raw.split()]
            if len(fields) < 11:
                continue
            # Pad to 17 fields (Linux 5.5+)
            fields = fields + [0] * max(0, 17 - len(fields))
            # 0:read_ios 1:read_merges 2:read_sectors 3:read_ticks
            # 4:write_ios 5:write_merges 6:write_sectors 7:write_ticks
            # 8:in_flight 9:io_ticks 10:time_in_queue
            # 11:discard_ios 12:discard_merges 13:discard_sectors 14:discard_ticks
            # 15:flush_ios 16:flush_ticks
            prev = self._prev_stat.get(name)
            self._prev_stat[name] = tuple(fields)

            read_mb_s = write_mb_s = read_iops = write_iops = discard_iops = flush_iops = 0.0
            avg_r_ms = avg_w_ms = avg_f_ms = util_pct = 0.0
            if prev is not None and dt > 0:
                d_r_ios = max(0, fields[0] - prev[0])
                d_r_sec = max(0, fields[2] - prev[2])
                d_r_ms = max(0, fields[3] - prev[3])
                d_w_ios = max(0, fields[4] - prev[4])
                d_w_sec = max(0, fields[6] - prev[6])
                d_w_ms = max(0, fields[7] - prev[7])
                d_io_ms = max(0, fields[9] - prev[9])
                d_disc_ios = max(0, fields[11] - prev[11])
                d_flush_ios = max(0, fields[15] - prev[15])
                d_flush_ms = max(0, fields[16] - prev[16])

                read_mb_s = round((d_r_sec * 512.0) / (1024 * 1024) / dt, 2)
                write_mb_s = round((d_w_sec * 512.0) / (1024 * 1024) / dt, 2)
                read_iops = round(d_r_ios / dt, 1)
                write_iops = round(d_w_ios / dt, 1)
                discard_iops = round(d_disc_ios / dt, 1)
                flush_iops = round(d_flush_ios / dt, 1)
                avg_r_ms = round(d_r_ms / d_r_ios, 3) if d_r_ios > 0 else 0.0
                avg_w_ms = round(d_w_ms / d_w_ios, 3) if d_w_ios > 0 else 0.0
                avg_f_ms = round(d_flush_ms / d_flush_ios, 3) if d_flush_ios > 0 else 0.0
                util_pct = min(100.0, round(100.0 * d_io_ms / (dt * 1000.0), 2))

            nvme_info = self._nvme_ctrl_info(name)
            model = str(nvme_info.get("model") or read_text(bdev / "device/model"))
            sched = _active_scheduler(read_text(bdev / "queue/scheduler"))

            results.append(
                BlockDeviceMetric(
                    device=name,
                    model=model,
                    firmware=str(nvme_info.get("firmware", "")),
                    transport=str(nvme_info.get("transport", "nvme" if name.startswith("nvme") else "block")),
                    pcie_current_speed=nvme_info.get("pcie_current_speed"),  # type: ignore[arg-type]
                    pcie_current_width=nvme_info.get("pcie_current_width"),  # type: ignore[arg-type]
                    pcie_max_speed=nvme_info.get("pcie_max_speed"),  # type: ignore[arg-type]
                    pcie_max_width=nvme_info.get("pcie_max_width"),  # type: ignore[arg-type]
                    pcie_root_max_speed=nvme_info.get("pcie_root_max_speed"),  # type: ignore[arg-type]
                    pcie_slot_bottleneck=bool(nvme_info.get("pcie_slot_bottleneck", False)),
                    scheduler=sched,
                    temp_c=nvme_info.get("temp_c"),  # type: ignore[arg-type]
                    read_mb_s=read_mb_s,
                    write_mb_s=write_mb_s,
                    read_iops=read_iops,
                    write_iops=write_iops,
                    discard_iops=discard_iops,
                    flush_iops=flush_iops,
                    avg_read_latency_ms=avg_r_ms,
                    avg_write_latency_ms=avg_w_ms,
                    avg_flush_latency_ms=avg_f_ms,
                    queue_depth=fields[8],
                    util_pct=util_pct,
                    host_written_bytes_total=fields[6] * 512,
                    host_read_bytes_total=fields[2] * 512,
                )
            )
        return results
