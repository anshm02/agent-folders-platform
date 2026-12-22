# Acceptance criteria for the remaining slices

Shared: work in the slice's worktree; tests first; fast tests use `tests/fixtures/fake_claude.py` through `EVALCORE_CLAUDE_BIN`; see `DESIGN.md`.

## handrun (`evalcore/handrun/`)
- `hook.py`: standard library, runs on `/usr/bin/python3 -I`, reads the hook JSON on stdin, `--data <dir>` names the data folder. Always exits 0, prints nothing, takes under 1 s on a 20 MB transcript. Any failure is appended to `data/handrun_errors.log`, never shown.
- Reads `data/registry.json`: `[{folder_id, path, plugin_name, skills, agents, skill_hashes}]`, written atomically by `registry.write(store)` whenever a folder is registered or scanned.
- A session matches a folder when it used one of the folder's skills or agents: `plugin:skill` or `plugin:agent` names, or a skill whose base directory is the registered path or whose SKILL.md content hash is known. Just mentioning the name in text isn't use. No match → writes nothing at all.
- On a match, `data/inbox/<session_id>/` gets `raw.jsonl` (allow-listed row types only, the rest counted; see decision 11), `subagents/`, `after/` (files the session wrote or edited, from the tool calls, up to 5 MB each, keeping relative paths; files outside the cwd go under `after/_outside/`), and `meta.json` (session id, cwd, matched folders, base directories, version hash of the folder at that time, times). Written to a temp name and renamed. A second event for the same session replaces it.
- Eval runs and grader calls never match: they carry `EVALCORE_RUN=1`, and the hook exits at once.
- `install(settings_path, data_dir)` and `uninstall(settings_path)`: merge into existing JSON, keep everything else (other hooks, key order), back up to `<name>.evalcore-backup` once, atomic write, running install twice changes nothing, uninstall removes only our entries and empty containers we made, a missing file is created and uninstall leaves `{}` or the original bytes when nothing else changed, invalid JSON is refused untouched, symlinked settings files are written through. Hooks: `Stop`, `SubagentStop`, `SessionEnd` (timeout 30).
- `evalcore handrun install|uninstall|status [--settings PATH]`; the default is `~/.claude/settings.json`; `evalcore handrun settings --out FILE` writes a stand-alone file for `claude --settings`.
- `ingest(store)`: turns each inbox entry into a `runs` row (kind `hand`, title = first prompt, model, tokens, cost, matching folder version, registering the version if the contents are new and available) and `data/runs/<id>/`; the same session again updates the same run; a bad entry is reported once and skipped.

## runner-jobs (`runner.py`, `jobs.py`)
- Two runs at once never see each other's files (fast: settings; live: one pair with decoys).
- `AgentRunner` protocol: `run(RunRequest) -> RunOutcome`; `ClaudeCodeRunner(claude_bin=None, tool_env=None, runs_root=None)` is the only one. `RunRequest(run_id, case_doc, folder, version_dir, model, dest)`.
- One try: prepare workspace (template from the folder's `workspaces/<name>`, built on demand by an optional `build.py` there and cached by content), fake tools, run, collect, `meta.json`, clean up, even when something fails. Status `done`, `error` (the agent failed or timed out), or `infra_error` (rate limit, no start, sandbox missing). Infrastructure errors are retried once and never count as failed tests.
- `jobs.estimate(store, folder_id, version_id, case_ids, models, tries) -> {runs, minutes, tokens, cost_usd, basis}`: from past runs of the same case and model, then the same folder and model, then defaults per model; basis says which.
- `jobs.start_batch(store, folder_id, version_id, case_ids, models, tries, selection) -> batch_id`: queues runs; only approved tests (ValueError otherwise). `Worker(store, runner, grade=callable, concurrency=2)`: runs the queue in threads, grades each finished run, survives one run crashing.
- `run_id` is new for every attempt, retries included; `meta.json` stores the prompt, argv, model, versions, timing, exit code and `left_out`.
- The prompt starts with the skill's name only when the test says `start: {how: named}`; otherwise it is the plain request.
- Child processes carry `EVALCORE_RUN=1`, so the hand-run hook ignores them.
- An agent that times out keeps its partial log and files, and is graded as failed, with the timeout as the reason.
- Rate limit: the run goes back to the queue, everything waits (until `resets_at` when known, else 60 s doubling to 15 min), concurrency drops to 1 for the rest of the batch; the batch shows `waiting` with the time.
- `cancel(batch_id)` stops queued runs and kills running ones. On start, runs left `running` by a dead process go back to the queue.
- "Failed only" = approved tests that failed or were flaky in their own latest batch for that version and model, or whose tries there didn't all get a verdict. It counts exactly as the results page does.

## grader (`evalcore/grader/`)
- `grade(bundle, criteria, version=None)`, `summarise_failure(bundle, grades, version=None) -> {context, task, action, result}`, `RateLimited`, `versions()`, `current()`, `new_version(parent, note)`; version directories as in DESIGN.
- `render_run(bundle, limits)`: numbered steps with actor, stage, input, output; long outputs cut in the middle with a visible marker and the count of characters left out; output files in full up to a limit; everything inside clearly marked data blocks whose closing tag can't be forged by run content.
- Each AI criterion is graded in isolation from the others' results. The schema puts reasoning before the verdict.
- `check_quotes`: exact match after normalising whitespace, quote marks, dashes and markdown emphasis, against steps, final text and output files; returns where it was found; fragments joined with `...` must each match, in order; quotes under 8 characters don't count unless they are the whole value of a field or cell.
- One repair request for unverifiable quotes; after that a pass with no verified quote becomes a fail whose reason says so. A fail for something missing may have no quote, but must say what was looked for.
- The prompt never says how a rule graded, which version of the folder or which model ran, or whether other tries passed: each could sway the grader.
- When the run is too long for one prompt, what was cut is visible to the grader and to you, and the grader is told that a cut part isn't evidence of absence.
- Every grade records the grader version, its model, cost and time.
- A malformed answer is retried once, then raises `GraderError`; never a silent pass.

## grading-results (`grading.py`, `results.py`)
- `grade_run(store, run_id, grader_version=None)`: rule and AI grades stored with stage, reason, evidence and grader version; older grades kept with `is_current=0`; a failed try gets its failure summary. A run with status `error` is graded too (its missing outputs fail). `infra_error` runs aren't graded.
- `regrade(store, run_ids, version)` never starts an agent.
- `review(store, grade_id, right: bool, why)`: stores the review; a wrong grade flips the effective verdict everywhere. The review survives a regrade: it applies to the same run and criterion.
- `results.batch_summary`, `results.test_result(store, version_id, case_id, model) -> passed|failed|flaky|not_run` over the latest batch's tries, with counts; "N of M passed" counts only tests that passed all tries; cost and time per run averages; failed first, then flaky.
- `results.compare(store, base_version, new_version, model) -> {fixed, broke, still_fails, still_passes, not_comparable}`; tests whose case version differs between the two are `not_comparable` with the reason.
- Tests whose workspace template differs between the two runs (hash in `meta.json`) are `not_comparable` too.
- Grading the same run twice, for example after a crash between storing grades and marking the run graded, leaves one current set of grades.
- A refused account, unavailable grader model or missing login while grading is an infrastructure problem: the run is kept and marked "not graded" with the reason, and it can be regraded. It is never a failed test.
- `check_run(store, run_id, case_id)` grades a hand run against the criteria of a test of the same folder, with the hand run's own prompt as the task. Hand runs never count in test results.
- `test_result` says when the tries ran an older version of the test (`outdated`).
- `results.grader_stats(store)`: checked, agreed, by version; `results.to_check(store, n)`: unverified or random ungraded AI grades, stable order until answered; `results.corrections(store)`.

## samples (`samples/<id>/`)
- As specified in `SAMPLES.md`; every test imports and validates.
- Every tool name or glob in a rule matches a tool in the folder's catalogue or a built-in one. A misspelt name in `tool_not_called` would always pass, so `cases.validate` refuses it.
- For each rule, a hand-made good output passes and a hand-made bad output fails, before any live run.

## drafting (`drafting.py`)
- `draft_tests(store, folder_id, n, model) -> [case rows]` (status draft, source `drafted`): the prompt holds the folder's files, stages, tool catalogue and test format; every draft is validated; invalid ones get one repair request and are then dropped with a note. A `skill_used` rule is added when missing.
- `case_from_run(store, run_id) -> case row` (draft, source `from_run`): prompt, expected result from the run's final text, tool data from the logged fake-tool answers, input files when stored, criteria: `skill_used` plus AI-drafted ones when asked.

## web (`evalcore/web/`)
- `create_app(data_dir, start_worker=True)`; `evalcore serve [--port 8300]` binds 127.0.0.1 only and prints the address; posts need a same-origin check; all run content is escaped, Markdown sanitised.
- Pages: folders; per folder Overview, Files (tree, rendered Markdown and code view, read-only), Tests (results per model, failed first; drafts; add tests), Runs (All, People → "By hand", Tests, Errors), History (versions, compare); test page (expected/got, why it failed, criteria with reason, evidence, "Grade is wrong?", tries, steps by stage, full log); draft page and editor; Run dialog with live estimate; Grader page.
- When a folder has hooks, language servers, monitors or its own MCP servers, its Overview and every test page say in one line that they are left out of test runs, and which. `workspace.left_out(version_dir) -> list[str]` is the single source; `meta.json` stores the list for each run.
- Works without JavaScript except the live estimate, step toggles and progress refresh.

## live (`tests/live/`)
- The isolation test, extended: a tested folder with a `hooks/hooks.json` that writes a marker file; the marker must not exist after the run.
- One real run per sample folder on Haiku, one try, graded by its rules; a rate limit is a skip with its reason, never a pass.
- The simulated hand run uses its own settings file, never an eval run's (`disableAllHooks` would switch the logging hook off).

The pages in full: `UI.md`. The web part is two slices, **web-read** and **web-write**.
