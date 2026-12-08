#!/usr/bin/env bash
# Runs a tool from the project virtualenv (.venv). Used by the pre-commit hooks.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
  echo "Project virtualenv not found: run 'make lab7-setup' first (or commit with --no-verify)." >&2
  exit 1
fi
tool="$1"; shift
exec "$ROOT/.venv/bin/$tool" "$@"
