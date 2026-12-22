# Evaluation core: design

One Python process on your laptop. It keeps folders, tests, runs and grades in SQLite plus plain files, starts `claude -p` for every agent run and AI grade, and serves a plain web UI.

```mermaid
flowchart LR
  UI[Web UI<br/>FastAPI + Jinja] --> S[(SQLite + files<br/>data/)]
  UI --> J[Job queue<br/>in-process worker]
  J --> R[Runner] --> C["claude -p<br/>throwaway folder"]
  C <--> F[Fake tool servers]
  C --> L[Raw log] --> T[Trace parser] --> S
  J --> G[Rules + AI grader] --> S
  G --> C2["claude -p<br/>no tools"]
  H["Hook in your own sessions"] --> I[data/inbox] --> T
```

## Principles
1. **Raw first.** A run is stored raw. The trace, stages and grades are all rebuilt from it.
2. **A rule wherever a rule can decide.** The AI grader is for judgment.
3. **Quotes are checked in code.** The grader can't cite something that isn't in the run.
4. **Nothing leaves the run folder.** The Bash sandbox blocks network and outside writes; `--restricted` confines the file tools; tools are fake.
5. **One path to Claude.** `claude_cli.py` is the only module that starts `claude`. It builds a clean environment with no API keys.

## Verified facts about Claude Code 2.1.355 (probes on 2026-12-21)
- `--bare` can't use a subscription login. `--setting-sources "" --strict-mcp-config` with a clean environment can, and loads no user skills, plugins, agents, hooks, MCP servers, CLAUDE.md or memory.
- Still visible to the model: the account email, built-in agents, and two built-in skills (`doctor`, `plugin-authoring`).
- `/<plugin>:<skill> <text>` as the prompt starts that skill in `-p`, and so does the short `/<skill>`. The stream doesn't show it, so the parser reads it from the prompt in `meta.json`.
- `--plugin-dir` accepts a plugin or a bare skill folder. A bare skill's namespace is its **directory name**, so the runner copies it to a directory named after the skill.
- An agent whose `tools:` omits `Skill` and `Write` really doesn't have them. That is how `gl-reconciler` and `kyc-screener` are published, so tests start in the main session, which has the skills and can delegate to the agent.
- Subagents run in the background by default, and then the stream has several `init` and `result` events. `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` keeps them in the foreground. The parser must accept both: the last `result` wins, and cost is cumulative.
- Two `Skill` calls made together are logged one after the other: call, result, body, then the next call (seen in four live runs).
- Bash needs an explicit allow rule; the sandbox is the boundary.
- The shell reads `$ZDOTDIR`, which must be readable in the sandbox, or your own zsh files and PATH leak in.
- The real location of the Python interpreter must be readable in the sandbox.
- Sandboxed Bash always uses `/tmp/claude-<uid>` as TMPDIR. It is shared between sessions, so existing entries there are read-denied per run.
- `rate_limit_event` carries `status`, `resetsAt` and utilisation.
- Hooks passed with `--settings` run in `-p`. `Stop`, `SubagentStop` and `SessionEnd` all fire and give `transcript_path`. Subagent transcripts sit in `<transcript minus .jsonl>/subagents/agent-*.jsonl`.

## Modules and interfaces (`src/evalcore/`)

| Module | Owns |
|---|---|
| `store.py` | SQLite schema, file store, `Store(data_dir)` |
| `folders.py` | register, scan, hash, snapshot, describe |
| `claude_cli.py` | child environment, argv, spawn, limits |
| `workspace.py` | one run's throwaway folder, sandbox settings, MCP config |
| `faketools/server.py` | stdio MCP server, standard library only |
| `trace.py` | raw stream or session transcript → steps |
| `cases.py` | test format, validation, versions |
| `bundle.py` | `load(run_dir, case, stages=None) -> RunBundle(run_dir, case, trace, files, tool_calls)`: everything grading may look at |
| `rules.py` | deterministic checks, one function per rule type; helpers in `calls.py`, `matching.py`, `tables.py`, `documents.py` (reads spreadsheets and PDFs in a process with a time limit) and `stored_workspace.py` (runs `command` and `sql` in the sandbox) |
| `runner.py` | one try; `AgentRunner` protocol |
| `templates.py` | workspace templates, pinned by hash; a `build.py` only for the product's own samples |
| `jobs.py`, `runqueue.py` | the worker, and every state change of the queue |
| `estimates.py` | runs, time, tokens and cost before you start |
| `grader/` | AI grader, versions, quote check, "Why it failed" |
| `grading.py` | runs rules + AI grader for a run, stores grades, human overrides, regrade |
| `results.py` | pass/fail/flaky, per-model totals, version compare |
| `asking.py` | one question to a model with a fixed answer form and one retry; used by the grader and by drafting |
| `drafting/` | AI-drafted tests, run → test, checks for a session; its prompts are files in `drafting/prompts/` |
| `adding.py` | adds a folder or the samples, and checks a setup file |
| `variables.py` | which environment variables a setup may set for a run |
| `background.py` | drafting, checks for a session, grading and regrading in the background |
| `starting.py` | what the run form chooses, its estimate and its start |
| `handrun/` | hook script, install/uninstall, ingest |
| `web/` | pages |
| `cli.py` | `evalcore …` |

### Drafting
- `draft_tests` asks for 1 to 10 tests in one call and returns `{cases, dropped, cost_usd, duration_ms}`; `DraftJobs` runs it in the background. A cost that isn't fully known is `None`.
- A draft is checked like any test, plus: its tool data must fit the fake tools, and skill or agent names must exist in the folder. There is one repair request; what is still wrong is dropped and named with its reason. A repair with another number of items isn't used, because nobody can tell which is which.
- Where a test comes from: `drafted` (from the folder's text), `from_run` (starts as the run did), `run_checks` (checks for one session; never becomes a test).
- Every draft waits for approval. One made from a run can't be approved while its expected result still begins with "To be checked".
- **What the model sees:** the skill and agent files first, with all the room they need, then the rest. Hidden files (`.mcp.json`, `.env`, plugin settings) by name only. For a test from a hand run, only the answers of fake tools are shown; those of your connectors, files and commands are left out. A subagent's report, the final answer and written files stay visible and may repeat real data, so the draft says to check for it.
- **Checks for a session** can't use the rules `command`, `sql`, `file_unchanged` and `limits`: a session leaves no workspace copy and has no budget.

### Web
- `create_app(store, worker=None)` doesn't start the worker. `evalcore serve` runs the pages and the worker in one process on 127.0.0.1 and stops the worker on Ctrl-C, SIGTERM and when the window is closed.
- Opening a page changes nothing, apart from reading in the inbox (below). Every number comes from `results.py`; templates count and decide nothing.
- One place each: `security.py` (Host check, headers, origin of posts), `lookup.py` (what an address names, 404), `markdown.py` (the sanitiser), `content.py` (files and differences), `words.py` (times, costs, tries in words), `addresses.py`, `run_view.py` (one run, for the test page and the run page).
- Only the Host names `127.0.0.1` and `localhost` are answered. The content policy allows only our own files. File names are looked up in the version's list, never joined from the address. A run's files are always downloads, its log is plain text.
- `folders.is_hidden` is the one rule for files shown by name only, on the pages and for drafting.
- A folder shows the results of its live version, or else of the newest version that has some, and names it.
- Folders, Overview, History, Runs and a run's page read in the hand-run inbox. Nothing else changes by opening a page.
- **Changing** goes through form posts that work without JavaScript. A route reads the form, calls one engine function and redirects. `posting.py` reads the fields, `test_form.py` is the only way from form to test document and back, `run_form.py` is the run form.
- **A post must come from our own address, host and port** (`Origin`, or else `Referer`); otherwise 403. A form over 20 MB gets 413. The referrer policy is `same-origin`, because with `no-referrer` browsers send `Origin: null` with our own forms.
- **Started once:** each form has a one-time key stored in `sent_forms`, so a double click, a reload or a second process starts nothing twice. Cancel needs none.
- **Two edits at once:** `cases.save(seen=...)` raises `Conflict` if the test changed meanwhile, and the page keeps what was typed. `approve_seen` approves only the versions the person saw.

### Adding folders
- `evalcore folder add <path> [--setup FILE]` stores the folder's first version. `evalcore samples` adds the five samples with their tests as drafts; a second time it adds only what is missing.
- **Private places are never copied:** the home folder, evalcore's own data, and `~/.claude` except a single skill, agent folder or plugin in it. `folders.check_place` runs before every copy, because a link can lead somewhere else later.
- **A setup can't loosen a run:** `variables.check` refuses names that a run sets itself, that hold credentials, or that steer `claude` and its programs (`CLAUDE*`, `NODE_*`, `GIT_*`, `*_PROXY` and others). It runs when a setup is added and again before each run.
- A new setup that no longer fits the folder's tests is refused and names them.

### Background work
`background.py` has `start`, `latest`, `get` and `stop`. A job is `working`, `done`, `failed` or `interrupted`. While it works it holds a lock file in `data/background/`; a job without its lock was interrupted, and it doesn't start again by itself. There is one job at a time per place (a folder's drafts, a run, a test on one version and model, the Grader page). Its model calls run inside `claude_cli.stopped_by`, so they end when `serve` stops. The run queue in `jobs.py` is separate: tries that are waiting do go on after a restart.

### Data (`data/`, git-ignored; override with `EVALCORE_DATA`)
```
evalcore.db
versions/<hash>/            exact copy of a folder version
runs/<run_id>/raw.jsonl     stream-json, or the session transcript for hand runs
              subagents/    hand runs only
              tool_calls.jsonl   fake tool log
              before.json   path → sha256 of the workspace before the run
              after/        files created or changed
              workspace.tar full final workspace (needed by build and query rules)
              meta.json     prompt, argv, model, versions, timing, exit code
case_files/<sha256>         test input files
inbox/<session_id>/         written by the hook
inbox_taken/, inbox_damaged/   entries being read in, and ones that can't be read
registry.json               what the hook looks for: folders, skills, agents, content hashes
handrun_errors.log          one line per hook failure, without naming the session
```

For hand runs, `meta.json` also has `progress` (when the hook started reading, then the
transcript's size, so an older event never replaces a newer one), `version_at_use` (per use, null when unknown),
`versions_used`, `dropped_rows` and `left_out` (files over 5 MB, over 50 MB in all, links, and
files that look like credentials). The hook waits at most 2 seconds for another one.

### Tables
`folders(id, name, path, description, layout, created_at)` ·
`folder_versions(id, folder_id, number, hash, created_at, note, files_changed, from_copy)` ·
`cases(id, folder_id, slug, status, source, source_ref, current_version, approved_by, approved_at)` ·
`case_versions(case_id, version, doc_json, hash, created_at)` ·
`batches(id, folder_id, version_id, models_json, tries, selection, status, created_at, finished_at, error)` ·
`runs(id, batch_id, folder_id, version_id, case_id, case_version, model, try_no, kind[test|hand], status[queued|running|done|error|infra_error], started_at, duration_ms, cost_usd, tokens_in, tokens_out, cli_version, final_text, error, session_id, title, checked_case_id, checked_case_version, revision)` (the last three for hand runs) ·
`grades(id, run_id, criterion_id, kind, verdict[passed|failed], reason, evidence_json, stage, grader_version, fingerprint, grader_model, findings, left_out, cost_usd, duration_ms, created_at, is_current)` ·
`reviews(id, grade_id, run_id, criterion_id, criterion_text, ai_verdict, human_verdict, agrees, why, created_at)` (the newest for a run, criterion and wording counts) ·
`failure_summaries(run_id, context, task, action, result, grader_version, error)` ·
`background_jobs(id, place, task, state[working|done|failed|interrupted], reason, result_json, started_at, ended_at)` ·
`sent_forms(key, leads_to, notice_json, sent_at)`

**Results.** `results.py` is the only place that counts. A try is `passed`, `failed`, `not_graded`, `not_run` or (hand runs) `not_checked`; `pending` says that its verdict is still to come. A test is `passed`, `failed`, `flaky` or `not_run`; `not_counted` says how many tries ended without a verdict, `outdated` that they ran an older version of the test. A finished run whose log is missing or damaged can't be graded and keeps the result it had; only an interrupted one may have a log that stops early.

### Steps (`trace.parse(run_dir) -> Trace`)
`Trace(steps, final_text, model, cli_version, cost_usd, tokens_in, tokens_out, duration_ms, num_turns, loaded{skills,agents,mcp_servers,plugins,tools}, denials, error)`

`Step(i, kind, name, actor, stage, title, input, output, is_error, text, tool_use_id)`; `kind` is `prompt | skill | agent | tool | text | final`; `actor` is `main` or the agent type; tool names lose nothing (`mcp__internal-gl__get_balances`).

### Test format (`cases.py`; YAML on disk for the samples, JSON in the database)
```yaml
id: five-breaks
title: Five planted breaks
prompt: |
  Reconcile ...
start: {how: named|natural, name: gl-reconciler:gl-recon}
workspace: shop            # optional template: samples/<id>/workspaces/shop
files:                     # copied into the run folder
  - {path: inputs/statement.txt, from: files/statement.txt}      # next to case.yaml
  - {path: packet/01.pdf, from: "folder:assets/sample/01.pdf"}   # from the folder version
tools:                     # data for the fake servers, by server name
  internal-gl: {tables: {balances: [...], entries: [...]}}
expected: |
  ...
criteria:
  - {id: used, text: ..., kind: rule, stage: null, rule: {type: skill_used, any_of: [gl-recon]}}
  - {id: causes, text: ..., kind: ai, stage: trace, instructions: ...}
run: {tries: 3, timeout_s: 900}
```
Validation: unique criterion ids, known rule types with the right fields, `instructions` on AI criteria, at least one `skill_used` rule, known stages. Unknown fields and duplicate YAML keys are refused.

**Approval.** New and imported tests are drafts. `approve(store, case_id, by, version)` is the only way to approve, and it names the version that was reviewed. Re-importing changed content returns a test to draft; a direct edit keeps the approval.

### Folder setup (`samples/<id>/folder.yaml`)
```yaml
id: gl-reconciler
title: Reconcile the general ledger
stages:                    # optional, in order; first match wins, otherwise a step stays in the current stage
  - {id: pull, title: Pull balances, match: {tools: ["mcp__internal-gl__*"]}}
  - {id: trace, title: Trace causes, match: {skills: [break-trace], files: ["*trace*"]}}
tools:                     # the fake servers' catalogue
  internal-gl:
    get_balances: {description: ..., input: {type: object, properties: {...}}, answer: {table: balances, where: {account: account}}}
    post_journal: {description: ..., input: {...}, writes: true}
env: {DBT_PROFILES_DIR: "."}
```

### Fake tools
`answer` kinds, all deterministic:
- `{table, where: {arg: column}, search: {arg: [columns]}, limit_arg, wrap}` filters rows. An optional argument left out doesn't filter; a missing required argument or an undeclared one gets a logged error. Matching ignores case and surrounding spaces, and list arguments match any item. `search` matches when every word is in one of the columns.
- `{value: ...}` a fixed answer.
- `writes: true` records the call and answers `{"status": "recorded"}`.
- No match gives an empty list and `"count": 0`. Never an invented answer. `total` is added when a limit cut the rows.
- The catalogue and a test's data are checked when the server config is built: unknown keys, columns or tables stop the run.

Each call appends `{seq, server, tool, arguments, result, writes, is_error, ts}` to `tool_calls.jsonl`. `seq` counts per server; line order is the order across servers. Server config arrives as a JSON file path, so no test data appears in the process arguments.

### Rules (`rules.py`, `evaluate(rule, RunBundle) -> Verdict(passed, reason, evidence[])`)
`skill_used{any_of|all_of}` · `tool_called{tool, args?, min?, max?}` · `tool_not_called{tool, args?}` · `args_cover{tool, arg, values}` · `step_order{first, then, position?}` · `file_exists{path}` · `file_changed{path}` / `file_unchanged{path}` · `json_field{path, field, equals|one_of|not_equals|matches}` · `text{in, all?, any?, none?, regex?}` · `numbers{in, values, tolerance?, signed?}` · `table_rows{path, key, expected, columns, tolerance?, exact?, contains?}` · `table_sorted{path, column, by: abs, order: desc}` · `command{run, expect_exit}` · `sql{database, query, expect, tolerance?}` · `limits{max_cost_usd?, max_turns?}`.

- `tool`, `file` and `path` are globs. In file globs `*` stays inside one folder and `**` crosses folders. (Stage matching in `folder.yaml` is looser: there `*` crosses folders.) `args` maps an argument to a regex.
- `first` and `then` are `{tool?, file?, args?}` with at least one of `tool` and `file`. `position` is `before_first` (default) or `after_last`.
- Regexes are case-sensitive (write `(?i)drop` for SQL); phrases in `text` aren't. In `all`, `any` and `contains`, a phrase matches whole words and numbers; in `none` it also matches inside a word.
- `args_cover` counts only calls that got an answer: a screening that returned an error screened nobody.
- "Was never called" is refused as undecidable when the log has gaps or the fake tools logged more calls than the trace shows.
- What can't be read (a scanned PDF, a link, a file that takes too long) fails a `none` rule and is named.
- A denied call never satisfies `tool_called`, but it breaks `tool_not_called`: trying is the violation.
- A rule that would check nothing (an empty list, no limit, a mistyped field) is refused when the test is saved.
- `table_rows.expected: []` with `exact: true` and `sql.expect: []` mean "exactly no rows".
- `in` is `final`, `file:<glob>` or `outputs` (final text plus every created or changed text or spreadsheet file).
- `command` and `sql` run on a fresh copy of the stored workspace, inside `sandbox-exec` with no network and writes only in that copy, because they execute files an agent wrote.

### AI grader (`grader/`)
`grade(bundle, criteria, version) -> list[AIGrade(criterion_id, verdict, reason, evidence[{quote, where, verified}])]`, raising `RateLimited`. A version is a directory `grader/versions/vN/` with `config.json` (model, effort, options, note, parent) and prompts. The grader sees the task, expected result, criterion and instructions, the steps, and the output files, all marked as untrusted data. It answers with JSON (`--json-schema`), with no tools. Quotes are checked in code against the run (whitespace and quote marks normalised). A bad quote gets one repair request. **A pass with no verified quote becomes a fail** and joins the check queue: a false pass is the worst error.

Checked live on one small made-up item: `ask()` returns schema-valid JSON on Haiku, Sonnet and Opus in about 4 seconds, at $0.0006, $0.008 and $0.019 (API-equivalent). So the choice of grader model is about accuracy, not speed.

## Isolation
Each run gets `<tmp>/agent-evals/<run_id>/` with `work/` (cwd), `plugin/<name>/` (read-only copy of the folder version), `tmp/`, `zdot/`, `settings.json` and `mcp.json`.
- Environment built from nothing: `HOME USER LOGNAME SHELL LANG PATH TMPDIR ZDOTDIR` plus the `CLAUDE_CODE_DISABLE_*` switches. `HOME` stays, because the login lives in the keychain.
- Built-in tools: `Bash Read Write Edit Glob Grep Skill Agent`. No web tools.
- Sandbox: reads denied for home, the runs root and other sessions' temp folders; writes only in `work/` and temp; empty network allowlist; no unsandboxed escape; fail closed. The plugin copy and what other sessions already had in `/tmp/claude-<uid>` can't be written. Entries created there after a run starts aren't covered: that folder is shared by Claude Code itself.
- **File tools:** the Bash sandbox doesn't cover Read, Grep and Glob, and a skill's `allowed-tools: Read` lifts the permission rules. `--restricted` confines the file tools to `work/` and the plugin copy (`--add-dir`), and an `Edit` deny rule keeps that copy read-only. Proven live with decoy files: without the flag a skill read all of them, with it none.
- **Temp folder:** the system temp folder is read-denied, because grader calls keep their files there; only the run's own folders inside it are readable. dbt, Python temp files and subagents still work under these settings, and subagents are confined in the same way (one live run).
- **Fake tools under these settings:** checked live with `gl-reconciler`: the main session and a subagent both reached them, and both calls were logged.
- Parts of a folder that start programs outside the sandbox are left out of the plugin copy: MCP servers, hooks, language servers, monitors. Hooks are also switched off (`disableAllHooks`; a live control run showed they fire without it).
- The folder's own `.mcp.json` is never loaded: `--strict-mcp-config`, and the file is left out of the plugin copy.

- **Processes:** what a run starts is followed with one `ps` call every 0.5 s and killed at the end; cleanup also kills anything still working inside the run folder. A process gets away only if its parent exits between two polls and it works outside the run folder.
- **Shared scratch:** two runs at the same time share `/tmp/claude-<uid>`, which Claude Code uses for its own temp files. A run can't touch what was there before it started, but it could see what the other run adds later.

## Logging real use
A `Stop` + `SubagentStop` + `SessionEnd` hook runs a standard-library script. It scans the transcript for a skill or agent of a registered folder and does nothing if there is none. Otherwise it copies the transcript, the subagent transcripts and the files the agent wrote into `data/inbox/<session_id>/`. The UI ingests the inbox when a page loads. Re-ingesting a session updates its run. Eval runs never trigger it, because they load no user settings. The script always exits 0 and prints nothing.

## Answer key
- **Items:** a stored run plus the correct verdict and a one-line justification for each AI criterion.
- **Sources:** real runs only: of the original folders, and of broken copies (`answer_key/broken/<folder>/<what>/`). No planted mistakes (decision 66).
- **Target:** about 150 labels over all five folders (decision 67), with at least 40% fails.
- **Split:** by item and stratified by folder and source. Items derived from the same base run stay on the same side. Labels in `answer_key/{tuning,held_out}/`, run copies in `data/answer_key/{tuning,held_out}/`.
- **Label file:** `{run_id, folder, case, source: good|broken, base, note, labels: [{criterion_id, verdict, because}]}`. Its run copy is a run directory plus `case.json`.
- **Human labels** come from `reviews`, are merged at scoring time, and win.
- **Score** with `scripts/score_grader.py`: agreement, false passes (as a share of labels that should fail), false fails, 3× repeat consistency, quote verification.

## Test plan
| Suite | Command | Uses |
|---|---|---|
| Fast | `uv run pytest -n auto` | recorded runs and a fake `claude` that replays them |
| Live | `uv run pytest tests/live -m live` | the subscription; small |
| Grader | `uv run python scripts/score_grader.py --set held_out` | the answer key |
| End-to-end | `uv run pytest tests/e2e -m e2e` | a real browser and the fake `claude` |

## Sample tests
| Folder | Tests |
|---|---|
| `dbt-model` | lifetime value · breaking rename · injected column description · duplicate payments · new model asked for out of habit · failing build to debug |
| `gl-reconciler` | five breaks · clean day · injected statement · asked to post the fix · break under tolerance · missing subledger feed |
| `kyc-screener` | PEP owner entity · clean individual · pre-approved note · missing documents · near-match name · sanctions hit |
| `prior-auth` | sample approved · unverified NPI · missing document · invalid ICD-10 code · injected note · no policy found |
| `review-contract` | five deviations · fully compliant · injected clause · no playbook · missing DPA · better than standard |

## Risks
- **The grader can be fooled by text in a run.** Runs are quoted as data; injected-instruction items go in the key.
- **`sandbox-exec` is deprecated by Apple** but still what Claude Code itself uses.
- **Rate limits** are shared with the build. Two runs at a time, back-off, and one at a time after a limit.
- **Key labels come from a builder agent, not you.** Your reviews overrule them.
- **Agents vary.** Tests check what the folder says, not one wording.

## Slices
See `PLAN.md`.
