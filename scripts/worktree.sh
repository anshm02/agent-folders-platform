#!/bin/bash
# Lead-only: make an isolated worktree for one slice. Usage: scripts/worktree.sh <slice>
set -euo pipefail
cd "$(dirname "$0")/.."; ROOT="$PWD"; WT="$ROOT/.worktrees/$1"
[ -d "$WT" ] || git worktree add -q -b "slice/$1" "$WT" eval-core
ln -sfn "$ROOT/.eval-env" "$WT/.eval-env"
[ -e "$WT/samples/prior-auth/folder" ] || ln -s "$ROOT/samples/prior-auth/folder" "$WT/samples/prior-auth/folder"
(cd "$WT" && uv sync -q); echo "$WT"
