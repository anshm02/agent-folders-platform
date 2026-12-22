# The web UI, page by page

Plain server-rendered pages (Jinja) with a little JavaScript. The mockups in `mockups/draft-4` give flow and wording; colours and polish don't matter. Built in two slices: **web-read** (everything you look at) and **web-write** (everything you change or start).

**Everywhere**
- Binds `127.0.0.1` only. Posts need the same origin, and the `Host` header must be localhost, so that no website can drive the app.
- Everything from a run or a folder is untrusted: escaped, Markdown sanitised, no remote images, a strict content security policy. File paths in URLs can't leave their folder.
- Works without JavaScript, except the live estimate, opening steps and the progress refresh.
- Costs say "estimate, at API prices". Unknown is shown as "unknown", never as 0.
- No page starts an agent or calls a model just by being opened.
- Plain words: "try", "test", "rule", "AI grader", "fake tool". No internal ids, no field names, no JSON unless a person opens it.
- Every number comes from `results.py`; templates don't count.

## Reading (web-read)
| Address | Shows |
|---|---|
| `/` | Folders: title, description, live version, "N of M passed" per model for the latest results, last run, new hand runs |
| `/folders/{id}` | **Overview:** live version, tests, real use, source and licence, its skills and agents, fake tools, what test runs leave out and why, recent changes |
| `/folders/{id}/files/{path}` | **Files:** tree; rendered Markdown with its front matter as a small table; other text as code; read-only; a version can be chosen |
| `/folders/{id}/tests` | **Tests:** version and time; per model "17 of 20 passed · $0.46 per run · 1m 38s on average", plus the tests that weren't run and why; per model failed first ("Failed 2 of 3 tries"), then flaky, passed, not run; drafts waiting; "People checked 26 AI grades and agreed with 24"; progress of a running batch |
| `/folders/{id}/tests/{case}?model=&version=&try=` | **Test:** result, counts, model, version, time, cost; other models' results; "Why it failed" (Context, Task, Action, Result); Expected and Got; criteria by stage with verdict, who graded (rule or AI grader and version), reason, evidence with its place and surroundings; "What happened" for Try 1/2/3, stage by stage, every tool call with input and answer, fake tools marked, subagents marked; full log; test setup (prompt, files, fake tool data, criteria, run settings); what was left out of the run |
| `/folders/{id}/runs?show=all|hand|tests|errors` | **Runs:** what was asked, who (you or a test), when, time, cost, result |
| `/runs/{id}` | One run, with the same detail as a test's try. For a hand run also: the folder version used or "unknown", files written, "Not checked yet" |
| `/folders/{id}/history` | **History:** versions with date, note, files changed, "N of M passed" per model |
| `/folders/{id}/compare?base=&new=&model=` | **Compare:** the files' differences; tests that got fixed, broke, still fail, still pass, can't be compared and why, each with its counts and a link to both sides |
| `/grader` | **Grader:** how grading works in a few lines; version in use, its model, all versions with their change and scores on the answer key; "24 of 26 checked grades were right", by version; grades to check; where people corrected the grader |

A result that ran an older version of the test says "The test changed since this ran". A quote that isn't in the run says so. Runs with a `left_out` note say what the grader didn't see.

## Changing (web-write)
| Action | Where | Behaviour |
|---|---|---|
| Run tests | dialog on Tests and Test | version, models, all or failed only or one test, tries; a live estimate of runs, minutes, tokens and cost, with its basis and "grading comes on top"; starts a batch and returns to Tests, which shows progress, waiting for a limit, and Cancel |
| Compare with | in the same dialog | "Also run on version …", so both sides exist; then a link to Compare |
| Draft tests | Add tests | "Draft for me" (how many; uses Claude), "Write one", "From a run"; drafting runs in the background and shows its state |
| Drafts | `/folders/{id}/drafts` | table (test, expected result, checks); approve one, approve all, approve all and run, delete |
| Edit a test | `/folders/{id}/tests/{case}/edit` | title, prompt, files, fake tool data, expected result, criteria (text, rule or AI, stage, instructions or rule settings), run settings; mistakes are shown beside the field and nothing typed is lost; saving makes a new version of the test |
| Grade is wrong? | each criterion | your grade, why, save; the result, the counts and the Grader page follow at once |
| Check grades | Grader page | Right or Wrong with a reason; the next one follows |
| Check run | hand run | against a test of the folder, or "make checks from this run" |
| Turn into a test | any run | a draft with its prompt, files and the fake tools' answers |
| Regrade | Test, Grader page | with a chosen grader version; never reruns the agent |
| New version | Overview | "Look for changes": scans the folder and records a version if its contents changed |

**Two edits at once:** every form carries the version it was opened with; saving over a newer one is refused with both shown.

**What the reviews of drafting and of the reading pages ask of web-write**
- The first post brings the same-origin check with it (`Guard` in `web/security.py`): `Origin` (or `Referer`) must be our own address, a missing one is refused.
- "Draft for me" offers 1 to 5 tests. One `DraftJobs` instance belongs to the app, not to a request.
- Drafting checks for a session takes about a minute, so it runs in the background too, with a state on the run's page. Pressing twice starts it once.
- "Approve all" approves what it can and names the drafts that still need work, with the reason (an expected result that is still "To be checked"). Checks for a session are never listed among the drafts.
- The Drafts page says which files the drafting model saw by name only (hidden files), so that you know what a draft can't cover.
- Grading, regrading and "Check run" call a model, so they run in the background as well. A usage limit or an error is shown on the page where it was started.
- Every button that uses your subscription says so, with an estimate where there's a basis for one.
- `serve` stops cleanly when the window is closed, and drafting or grading that was under way is then shown as interrupted, never as done.

