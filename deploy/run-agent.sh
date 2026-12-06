#!/usr/bin/env bash
# Startet Recherche-/Scraper-/LLM-Agenten isoliert auf CCD 1 mit gedeckelter Prio & MemoryHigh.
# Falls /mnt/agent-scratch gemountet ist, wird TMPDIR automatisch auf die dedizierte Scratch-SSD gelegt.
set -euo pipefail

if [ $# -eq 0 ]; then
  echo "Usage: $0 <command> [args...]" >&2
  exit 2
fi

CCD0_CPUS="$(cat /sys/devices/system/cpu/cpu0/cache/index3/shared_cpu_list 2>/dev/null || echo '0-7,16-23')"
CCD1_CPUS="$(python3 -c '
def parse(s):
    out = set()
    for p in s.strip().split(","):
        if "-" in p:
            a, b = map(int, p.split("-", 1))
            out.update(range(a, b + 1))
        elif p:
            out.add(int(p))
    return out
c0 = parse(open("/sys/devices/system/cpu/cpu0/cache/index3/shared_cpu_list").read())
all_c = parse(open("/sys/devices/system/cpu/online").read())
rest = sorted(all_c - c0)
print(",".join(str(x) for x in (rest or sorted(c0))))
' 2>/dev/null || echo '8-15,24-31')"

if [ -d /mnt/agent-scratch ] && [ -w /mnt/agent-scratch ]; then
  export TMPDIR="/mnt/agent-scratch/tmp"
  mkdir -p "$TMPDIR"
fi

if command -v systemd-run >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
  if command -v taskset >/dev/null 2>&1; then
    exec systemd-run --user --scope \
      -p CPUWeight=50 \
      -p IOWeight=50 \
      -p MemoryHigh=24G \
      -p "AllowedCPUs=$CCD1_CPUS" \
      --description="Research-Agents (CCD1)" \
      -- taskset -c "$CCD1_CPUS" "$@"
  fi
  exec systemd-run --user --scope \
    -p CPUWeight=50 \
    -p IOWeight=50 \
    -p MemoryHigh=24G \
    -p "AllowedCPUs=$CCD1_CPUS" \
    --description="Research-Agents (CCD1)" \
    -- "$@"
elif command -v taskset >/dev/null 2>&1; then
  exec taskset -c "$CCD1_CPUS" "$@"
else
  exec "$@"
fi
