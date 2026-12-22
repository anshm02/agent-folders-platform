#!/bin/bash
# One-time setup: product packages, the programs eval runs may use (.eval-env),
# the public sample folders, and the browser for the UI tests. Everything stays in
# this folder except that browser, which Playwright keeps in your user cache.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TOOL_ENV="${EVALCORE_TOOL_ENV:-$ROOT/.eval-env}"
cd "$ROOT"
if [ "${1:-}" != "--tool-env-only" ]; then
  uv sync
  uv run playwright install chromium
  scripts/fetch_samples.sh
fi
[ -x "$TOOL_ENV/bin/python" ] || uv venv --python 3.12 "$TOOL_ENV"
uv pip install --python "$TOOL_ENV/bin/python" -r scripts/eval-env.txt
"$TOOL_ENV/bin/dbt" --version > /dev/null && echo "ready"
