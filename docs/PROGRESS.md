# Progress

| Slice | State |
|---|---|
| store-folders | merged |
| faketools | merged |
| trace | merged |
| claude-cli (with workspace) | merged; both live isolation tests pass on 99767c6 |
| runner-jobs | built (0b4d3e8); review round 1 running |
| cases | merged |
| rules (with bundle) | merged after two review rounds |
| grader | tests being written and checked against a throwaway reference |
| everything after | see `PLAN.md` and `SLICES.md` |

**How the lead works**
- Start the implementer only after the test writer hands back, not when its commit appears.
- At most two slices open at once.
- Worktrees: `scripts/worktree.sh <slice>`; merge an approved slice with `scripts/merge_slice.sh <slice>`.
- Score the grader with `scripts/score_grader.py`. The tuner gets held-out totals only (`--quiet-misses`).

**Known test problem**
- `test_a_timeout_leaves_no_grandchild` fails now and then. Cause, measured: macOS scans every new executable on its first run (median 1.4 s, up to 8.5 s), and the tests create many. A fixed launcher is being built. Longer time limits did not fix it.

To resume: read `DESIGN.md`, `PLAN.md`, `SAMPLES.md`, this file and `git log --all --oneline`.
