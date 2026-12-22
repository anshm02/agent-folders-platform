# Progress

| Slice | State |
|---|---|
| store-folders | merged |
| faketools | merged |
| trace | merged |
| claude-cli (with workspace) | merged; both live isolation tests pass on 99767c6 |
| runner-jobs | merged after two review rounds; last five fixes checked by the lead; 1420 tests pass |
| handrun | built (3ac1c1f); review round 1 running. One test failed now and then because of Apple's python launcher, not the hook; being fixed |
| cases | merged |
| rules (with bundle) | merged after two review rounds |
| grader | round-1 tests committed (ec976b4); fixes being written. The reviewer must look at the 29 deliberate breaks that were not tried |
| everything after | see `PLAN.md` and `SLICES.md` |

**How the lead works**
- Start the implementer only after the test writer hands back, not when its commit appears.
- At most two slices open at once.
- Worktrees: `scripts/worktree.sh <slice>`; merge an approved slice with `scripts/merge_slice.sh <slice>`.
- Score the grader with `scripts/score_grader.py`. The tuner gets held-out totals only (`--quiet-misses`).

**Fixed test problem**
- Some timeout tests failed now and then because macOS scans every new executable on its first run (1.5 to 8.5 s). Fake programs in tests are now symlinks to one committed launcher (`tests/fixtures/launcher`), and a guard fails a test that starts an executable it made. The fast suite dropped from about 47 s to 22 s.

**First real runs through the queue (22 December 2026, `slice/runner-jobs` at 65f944d)**
- `gl-reconciler`, Haiku, 2 tries at once: 13 s in total, about $0.005 each (API-equivalent). Both found exactly the two planted breaks; output, tool calls and trace were stored, and a rule judged them.
- Haiku used the `gl-recon` skill in one try and not in the other, so sample tests must not assume a skill is always used.

**All five real folders start in the merged runner (f924abd):** one tiny Haiku run each, 7 s in all. Each session lists only its own folder's skills and Claude's built-in `plugin-authoring`, none of the owner's skills.

To resume: read `DESIGN.md`, `PLAN.md`, `SAMPLES.md`, this file and `git log --all --oneline`.
