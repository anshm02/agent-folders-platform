# Done, with evidence

Checked on 2026-12-22 on branch `eval-core` at 7bb5ce7. The logs and pictures under `data/` are only on this laptop, not in git.

## The four suites
| Suite | Command | Result | Log |
|---|---|---|---|
| Fast | `uv run pytest -n auto` | 3925 passed in 122 s | `data/suite_logs/fast-final.log` |
| Live, with the real Claude | `uv run pytest tests/live -m live -rs` | 15 passed, none skipped, in 372 s | `data/suite_logs/live-final.log` |
| Grader | `uv run python scripts/score_grader.py --version v1 --set held_out --repeats 3 --check` | "all targets met", from stored grades of the same grader code | `data/suite_logs/grader-final.log` |
| Browser, with a fake Claude | `uv run pytest tests/e2e -m e2e` | 19 passed in 157 s | `data/suite_logs/e2e-final.log` |

## The grader on the held-out half
98.0% agreement (target 90%), 0 of 35 false passes (target at most 5%), 100% the same in three tries (target 95%), all 1,348 quotes found in the runs. It needed no tuning round. What these numbers don't show is in [GRADER_REPORT.md](GRADER_REPORT.md).

## In the UI
Tests are in `tests/e2e/`, pictures in `data/evidence/e2e/`.

| You can | Test | Picture |
|---|---|---|
| open each of the five folders | `test_reading.py::test_1_open_a_folder` (five times) | `1_open_a_folder_*.png` |
| draft and approve tests | `test_writing_tests.py::test_2_draft_and_approve_tests` | `2_draft_and_approve_tests.png` |
| run them on two models with 3 tries | `test_running_tests.py::test_3_run_on_two_models` | `3_run_on_two_models.png` |
| open a failed test, see which stage failed and why | `test_reading.py::test_4_open_a_failed_test` | `4_open_a_failed_test.png` |
| compare two versions of prior-auth: exactly the two expected tests break | `test_versions.py::test_5_compare_two_versions` | `5_compare_two_versions.png` |
| mark a grade wrong and see the Grader page change | `test_grades.py::test_6_correct_a_grade` | `6_correct_a_grade.png`, `6_grader_page.png` |

**The comparison with the real Claude**, also in the browser (`scripts/check_for_real.py`, 72 tries, `data/real-check/prior-auth/`): on Sonnet exactly the two expected tests broke, from 3 of 3 to 0 of 3. On Haiku both also fell to 0 of 3, but Haiku is less steady: one of them had already failed once, so Compare lists it under "still fails", and one shaky test appears as "fixed". The table is in [PROGRESS.md](PROGRESS.md).

## A hand run
| Proof | Where |
|---|---|
| A real session with the hook from `claude --settings`: only a session that used the folder is logged, with steps, files, tokens and cost; it can be graded and becomes a test | `tests/live/test_handrun_live.py` |
| The same in the browser with a real contract review: 7 checks made and graded, then a draft | `scripts/check_own_session.py`; pictures in `data/real-check/own-session/` |
| From a recorded session to an approved test that runs, in the browser | `tests/e2e/test_own_sessions.py::test_7_from_a_session_to_a_test`; `7_own_session.png`, `7_from_a_session_to_a_test.png` |

## Install and uninstall
`uv run pytest tests/fast/test_handrun_install.py`: 77 passed, all against temporary settings files. Among them `test_install_then_uninstall_gives_back_the_same_bytes`, `test_install_keeps_everything_else_as_it_was` and `test_edits_made_in_between_are_kept`. The commands were never run on the real `~/.claude/settings.json`.

## Not finished, though not on the list above
- **`ARCHITECTURE.md` is four updates behind** and still calls itself a draft; the edit was refused by the harness (decision 76). `README.md` carries a "draft" line too, although its commands were all used in this check, except the install on your real settings.
- One test failed a single time under load and never again in more than 260 repeats: `test_pressing_ctrl_c_twice_leaves_nothing_behind[0]`. The cause is unknown.
