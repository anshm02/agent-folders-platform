#!/bin/bash
# Lead-only: merge an approved slice into eval-core and run the whole fast suite. Usage: scripts/merge_slice.sh <slice>
set -euo pipefail
cd "$(dirname "$0")/.."
[ "$(git branch --show-current)" = eval-core ] || { echo "not on eval-core"; exit 1; }
git merge -q --no-ff "slice/$1" -m "merge: $1

Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
mkdir -p data/suite_logs   # full output, so a rare failure can be named later
uv run pytest -n auto -q -ra 2>&1 | tee "data/suite_logs/$(date +%Y%m%dT%H%M%S)-$1.log" | tail -5
