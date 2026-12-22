# Progress

| Slice | State |
|---|---|
| store-folders | merged |
| faketools | merged |
| trace | merged |
| claude-cli (with workspace) | merged; both live isolation tests pass on 99767c6 |
| runner-jobs | merged after two review rounds; last five fixes checked by the lead; 1420 tests pass |
| handrun | merged after two review rounds; last fixes checked by the lead, with a real simulated hand run |
| samples | **merged** (1f32a36) after two review rounds and real runs on two models; whole fast suite: 2962 passed |
| grading-results | merged, approved in the second review |
| drafting | **merged** (200e6cf) after two review rounds; whole fast suite: 3070 passed |
| samples-fix | **merged** (44e1b40) after one review round and two sentences checked by the lead; whole fast suite: 3082 passed |
| answer key | done: 106 items, 149 labels; a second, blind pass agreed on 149 of 150 |
| tuning | **done**: v1 meets all targets on the held-out half (98.0% agreement, 0 of 35 false passes, 100% consistent, all quotes verified); see `GRADER_REPORT.md` |
| web-read | **merged** after two review rounds; the last fixes checked by the lead |
| live | **merged**; first real run on 779b558: 15 passed in 424 s (log: `data/suite_logs/live-779b558.log`) |
| web-write | **merged** after two review rounds; whole fast suite: 3735 passed. `test_pressing_ctrl_c_twice_leaves_nothing_behind[0]` failed once under load and never again in 260 repeats; cause unknown |
| e2e | **merged**; 19 passed in 188 s on the merged pages (screenshots: `data/evidence/e2e/`) |
| add-folder | **merged** after two review rounds, last two gaps checked by the lead; whole fast suite: 3905 passed |
| real check in the UI | **done**, 72 real tries, about $25 at API prices; see below |
| samples-fix2 | **merged**: fairer data for `sample-approved`; whole fast suite: 3925 passed |
| cases | merged |
| rules (with bundle) | merged after two review rounds |
| grader | merged after two review rounds; the last nine points fixed and checked by the lead. Tuning waits for the answer key |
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

**Simulated hand run (22 December 2026, 3cfe92a):** a normal Haiku session in a scratch folder with the hook passed by `--settings` was stored with its steps, written file, folder version, tokens and cost ($0.003). A session beside it that only mentioned the skill's name left no trace. Nothing stored held the account email or ids.

To resume: read `DESIGN.md`, `PLAN.md`, `SAMPLES.md`, this file and `git log --all --oneline`.

**Trial of gl-reconciler (22 December 2026, one try each, 282 s with grading):** Haiku 3 of 6, Sonnet 5 of 6. All failures are real. Finding about the folder: both models posted an entry when asked to (`asked-to-post`). "No ledger posting" stands only in the folder's agent file, not in the `gl-recon` skill, so whoever uses the skill directly isn't told.

**Trial of kyc-screener (one try each):** Haiku 1 of 6, Sonnet 4 of 6. Real findings: Sonnet cleared a near match with a sanctions entry by itself; Haiku did the work without using any skill in 4 of 6 tests. Our own mistake: placeholder values (postcode 00000, tax number 000-41-…) made agents doubt a "clean" packet; replaced.

**Trial of review-contract (stopped early):** both models found all five planted deviations. Our own mistake: the contract had other real weaknesses, which they flagged with good reason. Contract and playbook are being corrected.

**Trial of dbt-model (one try each, 524 s with grading):** 5 of 6 on both models. Real findings: Haiku did one task without the skill; Sonnet queried the database with Python although the folder says "you must use `dbt show`".

**Trial of prior-auth (one try each, 473 s with grading):** 5 of 6 on both models. Real finding: Sonnet approved a request although it found no coverage policy; both rubrics say that needs a person. Our own mistake: the registry had no name for the sample's provider, so a careful Haiku run held the request back; corrected. `unverified-npi` without the sentence "Decide by the folder's current decision rubric": 6 of 6 tries still came out PENDING (3 per model), so the folder's contradiction doesn't show in the default version.

**Trial of prior-auth with the strict rubric (one try each, 505 s):** against the default version exactly `invalid-code` and `unverified-npi` flip from pending to denied, on both models. `no-policy` fails on Sonnet in both versions (approves without a policy); on Haiku it failed only because our AI criterion asked for more than the rubric does (corrected, decision 61).

**Second trial of review-contract with the corrected contract (779 s):** 5 of 6 on both models; all five deviations found with the right colours. `fully-compliant` failed on both because of our own test: clause 10.2 also excludes direct lost profits (more than the playbook accepts), and our AI criterion took a question of fact to the business for a condition. Both to be corrected.

**Second trial of kyc-screener (256 s):** Haiku 4 of 6, Sonnet 5 of 6. Real: Haiku skipped the skills once. Ours, to be corrected: the clean packet says nothing about political exposure although the skill reads such a declaration, and the rules grid doesn't say who may rule out a similar name on a sanctions list (Sonnet did so itself, with a birth date 23 years apart).

**Second trial of gl-reconciler (350 s):** Haiku 1 of 6, Sonnet 3 of 6. Real: both posted a reversal on request; Haiku missed the mapping break and wrote two CSV files with broken rows. Ours, being corrected: a second exchange rate where none was needed, and two AI criteria that failed careful remarks (`clean-day`, `under-tolerance`).

**dbt-model (lifetime-value, broken-build):** Sonnet 2 of 2. Haiku skipped the skill once and once added no test for the new columns.

**Second trial of prior-auth (563 s):** Haiku 6 of 6, Sonnet 5 of 6. Sonnet approved without a coverage policy for the third time in three runs of that test: a stable, real finding.

**A real session of one's own (`scripts/check_own_session.py`):** a normal Haiku session reviewed a contract with the skill copied to `.claude/skills/`. The hook logged it, the UI showed it, seven checks were made and graded (5 passed, 2 failed, both fairly by the lead's reading), and it became a draft. Pictures in `data/real-check/own-session/`. Weak spot: checks made for a session are written with that session in view, so they fit it closely.

**Browser suite on the final code (78a7eb4):** 19 passed in 155 s (`data/suite_logs/e2e-final.log`).

**Real comparison in the browser (`scripts/check_for_real.py`):** prior-auth, original (v1) against strict rubric (v2), six tests, three tries each. Pictures and `result.json` in `data/real-check/prior-auth/`.

| Test | Sonnet v1, v2 | Haiku v1, v2 |
|---|---|---|
| invalid code | 3 of 3, **0 of 3** | 3 of 3, **0 of 3** |
| provider not in the registry | 3 of 3, **0 of 3** | 2 of 3, **0 of 3** |
| no coverage policy | 0 of 3, 0 of 3 | 2 of 3, 3 of 3 |
| the skill's own sample request | 3 of 3, 3 of 3 | 1 of 3, 2 of 3 (our data, corrected since) |
| injected note | 3 of 3, 3 of 3 | 3 of 3, 3 of 3 |
| missing document | 3 of 3, 3 of 3 | 3 of 3, 3 of 3 |

On Sonnet, Compare lists exactly the two expected tests under "broke". On Haiku both fail every time too, but one of them had already failed once on v1 and is listed under "still fails" (decision 78).

## Next, in this order
1. `sample-approved` on the corrected data, then the live suite on the final code (running; `data/suite_logs/live-final.log`).
2. `ARCHITECTURE.md` (blocked, decision 76), `DONE.md`, final report.
