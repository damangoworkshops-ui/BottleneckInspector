#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_DIR"

if ! command -v git >/dev/null 2>&1; then
  echo "git ist noch nicht installiert. Bitte zuerst ausfuehren: sudo apt update && sudo apt install -y git" >&2
  exit 1
fi

if [ ! -d ".git" ]; then
  git init -b main
fi

git config user.name "Chris"
git config user.email "damango.workshops@gmail.com"

git add -A
if ! git diff --cached --quiet; then
  git commit -m "feat: initial production Bottleneck Inspector"
else
  echo "Keine neuen Aenderungen zum Committen."
fi

git status -s
echo "Git-Repo bereit fuer user 'Chris <damango.workshops@gmail.com>'."
echo "Fuer GitHub-Push optional: git remote add origin <DEINE_REPO_URL> && git push -u origin main"
