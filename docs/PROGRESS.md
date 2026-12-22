# Progress

| Slice | State |
|---|---|
| store-folders | merged |
| faketools | merged |
| trace | merged |
| claude-cli (with workspace) | merged; both live isolation tests pass on 99767c6 |
| runner-jobs | tests for the open behaviours being added, then implementer |
| cases | merged |
| rules (with bundle) | 10 findings fixed (100087b), module split (120b95b), 1242 tests pass; review round 2 running |
| everything after | see `PLAN.md` and `SLICES.md` |

**How the lead works**
- Start the implementer only after the test writer hands back, not when its commit appears.
- At most two slices open at once.
- Worktrees: `scripts/worktree.sh <slice>`; merge an approved slice with `scripts/merge_slice.sh <slice>`.
- Score the grader with `scripts/score_grader.py`. The tuner gets held-out totals only (`--quiet-misses`).

To resume: read `DESIGN.md`, `PLAN.md`, `SAMPLES.md`, this file and `git log --all --oneline`.
