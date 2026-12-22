# Progress

| Slice | State |
|---|---|
| store-folders | merged |
| faketools | merged |
| trace | review round 1 findings: tests being added |
| claude-cli (with workspace) | being implemented |
| cases | being implemented |
| rules (with bundle) | tests being written; its branch contains `slice/trace` |
| everything after | see `PLAN.md` |

**How the lead works**
- Start the implementer only after the test writer hands back, not when its commit appears.
- At most two slices open at once.
- Worktrees: `scripts/worktree.sh <slice>`; merge an approved slice with `scripts/merge_slice.sh <slice>`.
- Score the grader with `scripts/score_grader.py`. The tuner gets held-out totals only (`--quiet-misses`).

To resume: read `DESIGN.md`, `PLAN.md`, `SAMPLES.md`, this file and `git log --all --oneline`.
