#!/usr/bin/env bash
# Portable entry point for the isolated Runtime HTTP hook checks.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if command -v python3 >/dev/null 2>&1; then
  exec python3 -B tests/test_ci.py "$@"
fi
exec python -B tests/test_ci.py "$@"
