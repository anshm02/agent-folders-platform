# Agent folder platform

Turns a folder with an agent's skills into tests that people have read and approved. Then it runs them with Claude Code, in a sealed throwaway folder with practice copies of the agent's tools, and says when the agent is ready to use.

## You need
- macOS, [uv](https://docs.astral.sh/uv/), and Claude Code logged in with your subscription. No API key is used.

## Start
```
scripts/setup.sh          # once
uv run evalcore serve     # then open http://127.0.0.1:8300
```
Drop in a folder with skills. `examples/invoice-review` is one to try. The app leads you from there: generate 20 tests, review them, run them. Nothing runs before you approve it. What the app does and why: [V1](docs/V1.md).

## The technical pages
```
uv run evalcore samples             # once: adds the five sample folders, their tests as drafts
uv run evalcore serve --workbench   # runs, grades, versions and the grader's quality
```
Both show the same data. The rest of this page is about the technical side.

## Add your own folder
```
uv run evalcore folder add path/to/folder
uv run evalcore folder list
```
The folder is only read, never changed. Each version is stored as a full copy in `data/`. After you changed the folder, press **Look for changes** on its page. If it needs tools, describe fake ones in a setup file and add `--setup setup.yaml`; `samples/gl-reconciler/folder.yaml` is an example. Folders with your login or sessions, such as `~/.claude` or your home folder, are refused.

Costs in the UI are what the same tokens would cost through the API. On a subscription you aren't billed for them, but they count toward your usage limits.

## Test suites
| Suite | Command | Uses your subscription |
|---|---|---|
| Fast | `uv run pytest -n auto` | no |
| Live | `uv run pytest tests/live -m live -rs` | yes: 11 Haiku runs and 8 to 14 short Sonnet calls; about 7 minutes |
| Grader | `uv run python scripts/score_grader.py --version <version> --set held_out --repeats 3 --check` | yes |
| UI | `uv run pytest tests/e2e -m e2e` | no |

Run the live suite without `-n`. A skipped live test proves nothing: `-rs` shows why it was skipped, and for a usage limit when it resets. It leaves two short transcripts under `~/.claude/projects/`, in a folder whose name contains `evalcore-live-handrun`.

## Log your own sessions
```
uv run evalcore handrun install      # adds three hooks to ~/.claude/settings.json, after a backup
uv run evalcore handrun status
uv run evalcore handrun uninstall    # takes out exactly those hooks
```
After that, work in Claude Code as usual. A session is logged only if it used a skill or agent from a folder you registered; it then shows under **Runs → Your own**. Logs stay in `data/` on your laptop. They include what you typed and the files the session wrote.

To use a folder in your own session: `claude --plugin-dir <folder>` for a plugin; copy a bare skill to `.claude/skills/<name>/` in your project.

To try the logging without touching your settings:
```
uv run evalcore handrun settings --out /tmp/handrun.json
claude --settings /tmp/handrun.json
```

Install from this checkout, not from a copy under `.worktrees/`: the hook runs from where it was installed. It uses `/usr/bin/python3`, which comes with Apple's command line tools.

**What the log doesn't catch**
- Passwords or keys that appear inside a conversation are stored with it. Rows with your account details are left out, and so are files that look like credentials.
- Files made by a shell command are not copied, only those Claude wrote or edited itself.
- If the folder changed right after it was used, the version shows as unknown.
- A session that used two registered folders shows as one run, under one of them.
- Agents (not skills) of a folder that isn't a plugin are not recognised.

## Good to know
- **What a test run can reach:** its own folder, the fake tools, and Claude. Not your files, the internet or your real connectors.
- **What is left out:** a folder's own hooks, language servers, monitors and MCP servers don't run in tests, because they would run outside the sandbox. The UI says when that applies.
- **Don't open a terminal inside a run's temp folder:** when the run ends, everything still working in there is stopped.
- **"Draft for me" sends the folder's text to Claude.** Hidden files (`.env`, `.mcp.json`) are only named to it, but a secret in an ordinary file, such as `config/credentials.json`, is sent. For a skill under `.claude/`, scripts and tables next to it are only named too.
- **A deleted sample draft comes back** if you run `evalcore samples` again.
- **After closing `serve`:** tries that were waiting go on at the next start. Drafting and regrading don't; start those again yourself.
- **"Choose another runs root":** your shell's `TMPDIR` points into Claude Code's shared temp folder. Start from a normal terminal.
- **`data/` isn't in git.** Back it up if you want to keep runs, labels and the grader's answer-key runs.

## More
- [Architecture](docs/ARCHITECTURE.md) · [Decisions](docs/DECISIONS.md) · [Design](docs/DESIGN.md) · [Answer key](docs/ANSWER_KEY.md)
- Sample folders are exact copies of public ones; `samples/*/SOURCE.md` gives the source and licence. The prior-auth folder isn't openly licensed, so it is fetched for local use and never committed.
