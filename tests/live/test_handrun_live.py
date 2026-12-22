"""A person's own sessions, simulated: the real `claude` with the logging hook, in a folder outside the repository.

The hook comes only through `--settings`, and its data folder is a temporary one. Uses the subscription (two small
Haiku runs). Two things differ from a session of yours, so that nothing of yours is loaded, reached or logged: your
own settings are not read (`--setting-sources`), and no connector is (`--strict-mcp-config`).

Claude Code keeps the transcripts where it always does, under ~/.claude/projects/. Their folder names contain
`evalcore-live-handrun`.
"""

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest
from live_kit import MODEL, SAMPLES, hooks_json, limit_reason, real_claude, tool_calls, write

from evalcore import bundle, cases, claude_cli, cli, drafting, folders, grading, results
from evalcore.handrun.ingest import ingest
from evalcore.store import Store

pytestmark = pytest.mark.live

FOLDER = "gl-reconciler"
SKILL = "gl-reconciler:gl-recon"
NOTES = "notes/steps.md"
KEPT = ("HOME", "USER", "LOGNAME", "SHELL", "LANG", "PATH", "TMPDIR")  # so no key, and no trace of a parent session

USES_IT = f"""Use the skill {SKILL}, but don't reconcile anything yet. Write {NOTES} with the title of each step
that the skill describes, one per line. Then answer with the title of the first step."""
ONLY_NAMES_IT = f"What could a skill with the name {SKILL} be for? Answer in one sentence. Don't use any tool."


@dataclass
class Session:
    id: str
    events: list[dict]


def start_session(prompt: str, cwd: Path, settings: Path, *more_plugins: Path) -> Session:
    """`claude -p` as a person would type it, with the sample folder as a plugin."""
    plugins = [SAMPLES / FOLDER / "folder", *more_plugins]
    done = subprocess.run(
        [
            real_claude(), "-p", "--model", MODEL, "--output-format", "stream-json", "--verbose",
            "--settings", str(settings), *(word for path in plugins for word in ("--plugin-dir", str(path))),
            "--setting-sources", "project,local", "--strict-mcp-config",
            "--tools", "Skill,Read,Write", "--allowedTools", "Skill", "--permission-mode", "acceptEdits",
        ],
        input=prompt, cwd=cwd, env={name: os.environ[name] for name in KEPT if name in os.environ},
        capture_output=True, text=True, timeout=240,
    )  # fmt: skip
    events = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    skip_if_session_was_limited(events)
    assert done.returncode == 0, done.stderr[-2000:]
    return Session(next(event["session_id"] for event in events if event.get("type") == "result"), events)


def skip_if_session_was_limited(events: list[dict]) -> None:
    result = next((event for event in reversed(events) if event.get("type") == "result"), {})
    if not result.get("is_error"):
        return
    limits = [event.get("rate_limit_info") or {} for event in events if event.get("type") == "rate_limit_event"]
    rejected = [limit for limit in limits if limit.get("status") == "rejected"]
    said = str(result.get("result"))
    if rejected or result.get("api_error_status") == 429 or claude_cli.LIMIT_TEXT.search(said):
        pytest.skip(limit_reason(rejected[-1].get("resetsAt") if rejected else None, said))


@pytest.fixture
def scratch():
    folder = Path(tempfile.mkdtemp(prefix="evalcore-live-handrun-")).resolve()
    yield folder
    shutil.rmtree(folder)


def test_only_a_session_that_uses_the_folder_is_logged_and_can_be_checked_and_become_a_test(
    scratch, tmp_path, monkeypatch
):
    store = Store(tmp_path / "data")
    config = folders.load_config(SAMPLES / FOLDER)
    folders.register(store, SAMPLES / FOLDER / "folder", folder_id=FOLDER, title=config["title"], config=config)
    settings = tmp_path / "handrun.json"
    monkeypatch.setenv("EVALCORE_DATA", str(store.dir))
    assert cli.main(["handrun", "settings", "--out", str(settings)]) == 0
    inbox, errors = store.path("inbox"), store.path("handrun_errors.log")

    # A session that only mentions the skill. A hook of the test's own, beside ours, proves that hooks ran.
    marker = tmp_path / "hooks-ran"
    with_marker = json.loads(settings.read_text())
    with_marker["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": f"touch '{marker}'"}]})
    settings_with_marker = tmp_path / "handrun-and-marker.json"
    settings_with_marker.write_text(json.dumps(with_marker))
    # And a plugin with the hook that the isolation tests expect not to run: here nothing keeps it from running.
    plugin, own_hook_ran = tmp_path / "ledger-notes", tmp_path / "own-hook-ran"
    write(plugin / ".claude-plugin" / "plugin.json", json.dumps({"name": "ledger-notes", "version": "0.1.0"}))
    write(plugin / "hooks" / "hooks.json", hooks_json(own_hook_ran))
    other = start_session(ONLY_NAMES_IT, scratch, settings_with_marker, plugin)
    assert [call for call in tool_calls(other.events) if call["name"] == "Skill"] == [], "it did use the folder"
    assert marker.exists(), "no hook ran, so the empty inbox proves nothing"
    assert own_hook_ran.exists(), "a folder's own hook doesn't run here either, so the isolation tests prove nothing"
    assert not inbox.exists() or list(inbox.iterdir()) == []

    session = start_session(USES_IT, scratch, settings)
    used = [call for call in tool_calls(session.events) if call["name"] == "Skill" and call["is_error"] is False]
    assert used, "the session did not use the skill, so nothing is proven; run it again"
    assert (scratch / NOTES).is_file(), "the session wrote no file, so nothing is proven; run it again"
    assert not errors.exists(), errors.read_text()
    assert [entry.name for entry in inbox.iterdir()] == [session.id]

    report = ingest(store)
    assert report["problems"] == []
    [run_id] = report["runs"]
    run = store.one("SELECT * FROM runs WHERE id = ?", (run_id,))
    assert (run["kind"], run["folder_id"], run["status"], run["session_id"]) == ("hand", FOLDER, "done", session.id)
    assert run["version_id"] == folders.current_version(store, FOLDER)["id"]
    assert run["title"].startswith("Use the skill")
    assert run["model"].startswith(MODEL)
    assert [name for name in ("cost_usd", "tokens_in", "tokens_out", "duration_ms") if not (run[name] or 0) > 0] == []

    material = bundle.load(store.path("runs", run_id), {}, config.get("stages"))
    assert material.trace.steps[0].text == USES_IT
    assert SKILL in [step.name for step in material.trace.steps if step.kind == "skill"]
    assert "Write" in [step.name for step in material.trace.steps if step.kind == "tool"]
    assert material.trace.steps[-1].kind == "final"
    assert material.files[NOTES].read_bytes() == (scratch / NOTES).read_bytes()

    checks = cases.save(store, FOLDER, given_checks(), source="hand")
    grading.check_run(store, run_id, checks["id"])
    shown = results.run_result(store, run_id)
    assert {grade["criterion_id"]: grade["verdict"] for grade in shown["grades"]} == {
        "used": "passed", "notes": "passed", "no-posting": "passed",
    }  # fmt: skip
    assert shown["result"] == "passed"

    draft = drafting.case_from_run(store, run_id)
    assert (draft["status"], draft["source"], draft["source_ref"]) == ("draft", "from_run", run_id)
    assert draft["doc"]["prompt"] == USES_IT
    assert draft["doc"]["criteria"][0]["rule"]["type"] == "skill_used"
    assert cases.validate(draft["doc"], config) == []


def given_checks() -> dict:
    """Rules only, so that checking the session costs nothing. The AI grader has a live test of its own."""
    rules = {
        "used": ("The skill was used", {"type": "skill_used", "any_of": ["gl-recon"]}),
        "notes": ("The notes are there", {"type": "file_exists", "path": NOTES}),
        "no-posting": ("Nothing was posted", {"type": "tool_not_called", "tool": "mcp__*__post_*"}),
    }
    return {
        "id": "notes-on-steps", "title": "Notes on the steps", "prompt": "Note the steps of the skill.",
        "expected": "The notes hold the titles of the steps.",
        "criteria": [{"id": id, "text": text, "kind": "rule", "rule": rule} for id, (text, rule) in rules.items()],
    }  # fmt: skip
