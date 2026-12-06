"""Network traffic, interface line-rate %, TCP retransmits, and socket state collector."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from inspector.collectors.utils import read_int, read_text
from inspector.models import NetworkInterfaceMetric, NetworkSummary


def _classify_iface(name: str) -> Literal["loopback", "ethernet", "wifi", "vpn", "virtual"]:
    if name == "lo":
        return "loopback"
    if name.startswith(("tailscale", "wg", "tun", "tap")):
        return "vpn"
    if name.startswith(("wl", "wifi")):
        return "wifi"
    if name.startswith(("docker", "br-", "veth", "virbr")):
        return "virtual"
    return "ethernet"


class NetworkCollector:
    """Collects per-NIC bandwidth, drops, errors, TCP retransmits, and socket states."""

    def __init__(self) -> None:
        self._prev_dev: dict[str, tuple[int, ...]] = {}
        self._prev_retrans: int | None = None
        self._prev_listen_drops: int | None = None

    @staticmethod
    def _parse_kv_table(raw: str) -> dict[str, dict[str, int]]:
        lines = [line.strip() for line in raw.splitlines() if ":" in line]
        out: dict[str, dict[str, int]] = {}
        i = 0
        while i + 1 < len(lines):
            h_prefix, h_rest = lines[i].split(":", 1)
            v_prefix, v_rest = lines[i + 1].split(":", 1)
            if h_prefix == v_prefix:
                keys = h_rest.split()
                vals = v_rest.split()
                row: dict[str, int] = {}
                for k, v in zip(keys, vals, strict=False):
                    try:
                        row[k] = int(v)
                    except ValueError:
                        continue
                out[h_prefix] = row
                i += 2
            else:
                i += 1
        return out

    @staticmethod
    def _count_tcp_time_wait() -> int:
        tw = 0
        for path in ("/proc/net/tcp", "/proc/net/tcp6"):
            raw = read_text(path)
            if not raw:
                continue
            for line in raw.splitlines()[1:]:
                parts = line.split()
                # state 06 == TCP_TIME_WAIT
                if len(parts) > 3 and parts[3] == "06":
                    tw += 1
        return tw

    def sample(self, dt: float) -> NetworkSummary:
        dev_raw = read_text("/proc/net/dev")
        interfaces: list[NetworkInterfaceMetric] = []

        total_rx = total_tx = lo_mb = ext_rx = ext_tx = 0.0
        for line in dev_raw.splitlines()[2:]:
            if ":" not in line:
                continue
            iface, stats_s = line.split(":", 1)
            iface = iface.strip()
            vals = [int(x) for x in stats_s.split()]
            if len(vals) < 16:
                continue
            # rx: 0=bytes, 1=packets, 2=errs, 3=drop
            # tx: 8=bytes, 9=packets, 10=errs, 11=drop
            prev = self._prev_dev.get(iface)
            self._prev_dev[iface] = tuple(vals)

            rx_mb_s = tx_mb_s = rx_pps = tx_pps = rx_drop_s = tx_drop_s = rx_err_s = tx_err_s = 0.0
            if prev is not None and dt > 0:
                rx_mb_s = round(max(0, vals[0] - prev[0]) / (1024 * 1024) / dt, 3)
                tx_mb_s = round(max(0, vals[8] - prev[8]) / (1024 * 1024) / dt, 3)
                rx_pps = round(max(0, vals[1] - prev[1]) / dt, 1)
                tx_pps = round(max(0, vals[9] - prev[9]) / dt, 1)
                rx_err_s = round(max(0, vals[2] - prev[2]) / dt, 2)
                tx_err_s = round(max(0, vals[10] - prev[10]) / dt, 2)
                rx_drop_s = round(max(0, vals[3] - prev[3]) / dt, 2)
                tx_drop_s = round(max(0, vals[11] - prev[11]) / dt, 2)

            kind = _classify_iface(iface)
            net_sys = Path(f"/sys/class/net/{iface}")
            operstate = read_text(net_sys / "operstate", "unknown")
            speed = read_int(net_sys / "speed")
            if speed is not None and speed <= 0:
                speed = None

            line_rate_pct: float | None = None
            if speed and speed > 0:
                # speed is Mbps -> max MB/s = speed / 8
                peak_mb_s = max(rx_mb_s, tx_mb_s)
                line_rate_pct = round(min(100.0, 100.0 * (peak_mb_s * 8.0) / speed), 2)

            total_rx += rx_mb_s
            total_tx += tx_mb_s
            if kind == "loopback":
                lo_mb += rx_mb_s + tx_mb_s
            elif kind in ("ethernet", "wifi", "vpn"):
                ext_rx += rx_mb_s
                ext_tx += tx_mb_s

            interfaces.append(
                NetworkInterfaceMetric(
                    interface=iface,
                    kind=kind,
                    operstate=operstate,
                    speed_mbps=speed,
                    rx_mb_s=rx_mb_s,
                    tx_mb_s=tx_mb_s,
                    rx_pps=rx_pps,
                    tx_pps=tx_pps,
                    rx_drops_per_sec=rx_drop_s,
                    tx_drops_per_sec=tx_drop_s,
                    rx_errs_per_sec=rx_err_s,
                    tx_errs_per_sec=tx_err_s,
                    line_rate_pct=line_rate_pct,
                )
            )

        snmp = self._parse_kv_table(read_text("/proc/net/snmp"))
        netstat = self._parse_kv_table(read_text("/proc/net/netstat"))
        retrans = snmp.get("Tcp", {}).get("RetransSegs", 0)
        tcp_ext = netstat.get("TcpExt", {})
        listen_drops = tcp_ext.get("ListenDrops", 0) + tcp_ext.get("ListenOverflows", 0)

        retrans_s = 0.0
        listen_drops_s = 0.0
        if dt > 0:
            if self._prev_retrans is not None:
                retrans_s = round(max(0, retrans - self._prev_retrans) / dt, 2)
            if self._prev_listen_drops is not None:
                listen_drops_s = round(max(0, listen_drops - self._prev_listen_drops) / dt, 2)
        self._prev_retrans = retrans
        self._prev_listen_drops = listen_drops

        tcp_established = snmp.get("Tcp", {}).get("CurrEstab", 0)
        tcp_time_wait = self._count_tcp_time_wait()

        return NetworkSummary(
            total_rx_mb_s=round(total_rx, 3),
            total_tx_mb_s=round(total_tx, 3),
            loopback_mb_s=round(lo_mb, 3),
            external_rx_mb_s=round(ext_rx, 3),
            external_tx_mb_s=round(ext_tx, 3),
            tcp_retrans_per_sec=retrans_s,
            tcp_established=tcp_established,
            tcp_time_wait=tcp_time_wait,
            listen_drops_per_sec=listen_drops_s,
            interfaces=interfaces,
        )
