#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
echo "Installing Bottleneck Inspector from: $REPO_DIR"

if ! command -v uv >/dev/null 2>&1; then
  echo "ERROR: uv is required (https://docs.astral.sh/uv/)" >&2
  exit 1
fi

cd "$REPO_DIR"
if [ ! -d ".venv" ]; then
  uv venv .venv --python 3.13 || uv venv .venv
fi
uv pip install --python .venv/bin/python -e ".[dev]"

echo "Installing optional system NVMe SMART tools (nvme-cli, smartmontools) if sudo is available..."
if command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
  sudo apt-get update -qq
  sudo apt-get install -y nvme-cli smartmontools
fi

mkdir -p "$HOME/.config/systemd/user"
sed "s|__REPO_DIR__|$REPO_DIR|g" "$REPO_DIR/deploy/bottleneck-inspector.service" > "$HOME/.config/systemd/user/bottleneck-inspector.service"

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload || true
  echo "Run: systemctl --user enable --now bottleneck-inspector.service"
fi

echo "Done! Launch manually via: $REPO_DIR/.venv/bin/inspector serve"
