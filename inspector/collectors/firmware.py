"""System BIOS, PCIe kernel drivers, GPU/NIC/NVMe firmware & AMD RAID-remapping audit."""

from __future__ import annotations

import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from inspector.collectors.utils import read_int, read_text


def _ethtool_info(iface: str) -> dict[str, str]:
    ethtool_bin = shutil.which("ethtool")
    if not ethtool_bin:
        return {}
    try:
        res = subprocess.run(
            [ethtool_bin, "-i", iface],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if res.returncode != 0:
            return {}
        out: dict[str, str] = {}
        for line in res.stdout.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                out[k.strip()] = v.strip()
        return out
    except (OSError, subprocess.SubprocessError):
        return {}


def collect_firmware_audit() -> dict[str, Any]:
    """Collect BIOS/DMI, Kernel, NVMe firmware/PCI IDs, GPU VBIOS/FW, and NIC driver/FW."""
    dmi = Path("/sys/class/dmi/id")
    system_info = {
        "kernel": platform.release(),
        "vendor": read_text(dmi / "board_vendor") or read_text(dmi / "sys_vendor"),
        "product": read_text(dmi / "product_name"),
        "board": read_text(dmi / "board_name"),
        "bios_version": read_text(dmi / "bios_version"),
        "bios_date": read_text(dmi / "bios_date"),
        "fwupdmgr_available": bool(shutil.which("fwupdmgr")),
    }

    # NVMe controllers + firmware + PCI ID check (detect AMD RAID remapping 0x1022:0xb000)
    nvme_items: list[dict[str, Any]] = []
    nvme_root = Path("/sys/class/nvme")
    if nvme_root.exists():
        for ctrl in sorted(nvme_root.glob("nvme*")):
            if not re.match(r"^nvme\d+$", ctrl.name):
                continue
            dev_dir = ctrl / "device"
            vendor_id = read_text(dev_dir / "vendor").lower()
            device_id = read_text(dev_dir / "device").lower()
            driver = ""
            drv_link = dev_dir / "driver"
            if drv_link.exists():
                driver = drv_link.resolve().name
            amd_raid_remapped = vendor_id == "0x1022" and device_id == "0xb000"
            nvme_items.append(
                {
                    "device": ctrl.name,
                    "model": read_text(ctrl / "model"),
                    "firmware": read_text(ctrl / "firmware_rev"),
                    "transport": read_text(ctrl / "transport"),
                    "driver": driver or "nvme",
                    "pci_id": f"{vendor_id}:{device_id}" if vendor_id else "",
                    "pcie_current": f"{read_text(dev_dir / 'current_link_speed')} x{read_int(dev_dir / 'current_link_width') or '?'}",
                    "pcie_max": f"{read_text(dev_dir / 'max_link_speed')} x{read_int(dev_dir / 'max_link_width') or '?'}",
                    "amd_raid_remapped": amd_raid_remapped,
                    "note": (
                        "PCI-ID 0x1022:0xb000 (AMD RAID Bottom Device) erkannt: "
                        "fwupd/Samsung-Magician sehen ggf. AMD statt Samsung als Vendor."
                        if amd_raid_remapped
                        else "Nativer NVMe-Controller"
                    ),
                }
            )

    # GPU VBIOS & firmware
    gpu_items: list[dict[str, Any]] = []
    drm_root = Path("/sys/class/drm")
    if drm_root.exists():
        for card in sorted(drm_root.glob("card[0-9]*")):
            if "-" in card.name:
                continue
            dev_dir = card / "device"
            if not dev_dir.exists():
                continue
            driver = (dev_dir / "driver").resolve().name if (dev_dir / "driver").exists() else ""
            fw_dir = dev_dir / "fw_version"
            fw_versions: dict[str, str] = {}
            if fw_dir.exists():
                for f in sorted(fw_dir.glob("*_fw_version")):
                    fw_versions[f.name.replace("_fw_version", "")] = read_text(f)
            gpu_items.append(
                {
                    "device": card.name,
                    "driver": driver,
                    "pci_id": f"{read_text(dev_dir / 'vendor')}:{read_text(dev_dir / 'device')}",
                    "vbios_version": read_text(dev_dir / "vbios_version"),
                    "vbios_build": read_text(dev_dir / "vbios_build"),
                    "fw_versions": fw_versions,
                }
            )

    # Network interfaces + ethtool -i firmware
    nic_items: list[dict[str, Any]] = []
    net_root = Path("/sys/class/net")
    if net_root.exists():
        for iface_dir in sorted(net_root.iterdir()):
            name = iface_dir.name
            if name == "lo" or not (iface_dir / "device").exists():
                continue
            dev_dir = iface_dir / "device"
            driver = (dev_dir / "driver").resolve().name if (dev_dir / "driver").exists() else ""
            et = _ethtool_info(name)
            nic_items.append(
                {
                    "interface": name,
                    "driver": et.get("driver", driver),
                    "driver_version": et.get("version", ""),
                    "firmware_version": et.get("firmware-version", ""),
                    "bus_info": et.get("bus-info", ""),
                    "pci_id": f"{read_text(dev_dir / 'vendor')}:{read_text(dev_dir / 'device')}",
                    "pcie_link": f"{read_text(dev_dir / 'current_link_speed')} x{read_int(dev_dir / 'current_link_width') or '?'}",
                    "operstate": read_text(iface_dir / "operstate"),
                }
            )

    return {
        "system": system_info,
        "nvme": nvme_items,
        "gpus": gpu_items,
        "nics": nic_items,
    }
