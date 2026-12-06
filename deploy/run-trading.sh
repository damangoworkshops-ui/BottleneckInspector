#!/usr/bin/env bash
# Startet Trading-Core-Workloads isoliert auf L3-Cache-Domaene CCD 0 mit hoher CPU/IO-Prioritaet.
set -euo pipefail

if [ $# -eq 0 ]; then
  echo "Usage: $0 <command> [args...]" >&2
  exit 2
fi

CCD0_CPUS="$(cat /sys/devices/system/cpu/cpu0/cache/index3/shared_cpu_list 2>/dev/null || echo '0-7,16-23')"

if command -v systemd-run >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
  if command -v taskset >/dev/null 2>&1; then
    exec systemd-run --user --scope \
      -p CPUWeight=500 \
      -p IOWeight=500 \
      -p "AllowedCPUs=$CCD0_CPUS" \
      --description="Trading-Core (CCD0)" \
      -- taskset -c "$CCD0_CPUS" "$@"
  fi
  exec systemd-run --user --scope \
    -p CPUWeight=500 \
    -p IOWeight=500 \
    -p "AllowedCPUs=$CCD0_CPUS" \
    --description="Trading-Core (CCD0)" \
    -- "$@"
elif command -v taskset >/dev/null 2>&1; then
  exec taskset -c "$CCD0_CPUS" "$@"
else
  exec "$@"
fi
