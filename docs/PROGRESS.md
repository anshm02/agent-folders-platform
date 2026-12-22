# Progress

| Slice | State |
|---|---|
| store-folders | merged |
| faketools | merged |
| trace | merged |
| claude-cli (with workspace) | merged; both live isolation tests pass on 99767c6 |
| runner-jobs | tests ready (6b4b499); implementer next |
| cases | merged |
| rules (with bundle) | fixing review round 1 (tests a5e3cd9), then splitting the module, then review round 2 |
| everything after | see `PLAN.md` and `SLICES.md` |

**How the lead works**
- Start the implementer only after the test writer hands back, not when its commit appears.
- At most two slices open at once.
- Worktrees: `scripts/worktree.sh <slice>`; merge an approved slice with `scripts/merge_slice.sh <slice>`.
- Score the grader with `scripts/score_grader.py`. The tuner gets held-out totals only (`--quiet-misses`).

To resume: read `DESIGN.md`, `PLAN.md`, `SAMPLES.md`, this file and `git log --all --oneline`.
