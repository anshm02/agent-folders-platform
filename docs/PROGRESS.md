# Progress

| Slice | State |
|---|---|
| store-folders | merged |
| faketools | merged |
| trace | merged |
| claude-cli (with workspace) | both live isolation tests pass; three points from review round 2 being tested and fixed, then the lead checks and merges |
| cases | merged |
| rules (with bundle) | built (e0a4755, 1003 tests pass); review round 1 running |
| everything after | see `PLAN.md` and `SLICES.md` |

**How the lead works**
- Start the implementer only after the test writer hands back, not when its commit appears.
- At most two slices open at once.
- Worktrees: `scripts/worktree.sh <slice>`; merge an approved slice with `scripts/merge_slice.sh <slice>`.
- Score the grader with `scripts/score_grader.py`. The tuner gets held-out totals only (`--quiet-misses`).

To resume: read `DESIGN.md`, `PLAN.md`, `SAMPLES.md`, this file and `git log --all --oneline`.
