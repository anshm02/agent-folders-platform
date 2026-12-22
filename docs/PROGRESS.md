# Progress

| Slice | State |
|---|---|
| store-folders | green, second review round |
| faketools | review findings going through test writer |
| trace | tests being written |
| claude-cli (with workspace) | tests being written |
| everything after | see `PLAN.md` |

**Lessons for the lead**
- Start the implementer only after the test writer hands back, not when its commit appears.
- Worktrees live in `.worktrees/<slice>`, branch `slice/<slice>`; make them with `scripts/worktree.sh`.

To resume: read `DESIGN.md`, `PLAN.md`, this file and `git log --all --oneline`.
