"""Kernel telemetry collectors package."""

from inspector.collectors.accelerators import AcceleratorCollector
from inspector.collectors.cpu import CpuCollector
from inspector.collectors.firmware import collect_firmware_audit
from inspector.collectors.memory import MemoryCollector
from inspector.collectors.network import NetworkCollector
from inspector.collectors.nvme_health import NvmeHealthCollector
from inspector.collectors.processes import ProcessCollector
from inspector.collectors.psi import PsiCollector
from inspector.collectors.storage import StorageCollector
from inspector.collectors.thermals import ThermalCollector

__all__ = [
    "AcceleratorCollector",
    "CpuCollector",
    "MemoryCollector",
    "NetworkCollector",
    "NvmeHealthCollector",
    "ProcessCollector",
    "PsiCollector",
    "StorageCollector",
    "ThermalCollector",
    "collect_firmware_audit",
]
