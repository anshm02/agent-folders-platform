"""What the live tests share: made-up folders, the real queue with a time limit, and usage limits as skips."""

import json
import os
import shutil
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pytest

from evalcore import cases, folders, grading, jobs
from evalcore.claude_cli import RateLimited
from evalcore.runner import ClaudeCodeRunner

KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")  # what would bill an API account
MODEL = "claude-haiku-5-5"
REPO = Path(__file__).resolve().parents[2]
SAMPLES = REPO / "samples"
TOOL_ENV = REPO / ".eval-env"
LAUNCHER = REPO / "tests" / "fixtures" / "launcher"  # runs <link>.sh; see tests/fast/fake_programs.py


def write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def real_claude() -> str:
    found = os.environ.get("EVALCORE_CLAUDE_BIN") or shutil.which("claude")
    assert found, "`claude` is not on the PATH"
    return os.path.abspath(found)


# --- usage limits: a skip, never a pass


def limit_reason(resets_at: float | None, said: str = "") -> str:
    when = f"{datetime.fromtimestamp(resets_at).astimezone():%d %B %H:%M %Z}" if resets_at else "at an unknown time"
    return f"Nothing proven: the usage limit was reached. It resets {when}. {said}".strip()


def skip_if_limited(limit) -> None:
    """`limit` is the RateLimit of a run, or None."""
    if limit:
        pytest.skip(limit_reason(limit.resets_at))


@contextmanager
def limit_is_a_skip():
    try:
        yield
    except RateLimited as limit:
        pytest.skip(limit_reason(limit.resets_at))


# --- folders and the queue


def small_folder(path: Path) -> Path:
    """A made-up skill for a made-up library."""
    text = """---
name: overdue-letters
description: Write the reminder for an overdue library book. Use for every request about an overdue book.
---
# Reminder for an overdue book

1. Work out the fee: 10 cents for each day the book is late, and never more than 5 euros.
2. Write the letter to `letter.txt`. It names the book, the number of days and the fee.
3. After 60 days, don't write a letter. Say that the case goes to the head librarian.
"""
    write(path / "SKILL.md", text)
    return path


def approved(store, case: dict) -> dict:
    cases.approve(store, case["id"], "live suite", case["version"])
    return cases.get(store, case["id"])


def queue_one_try(store, case: dict, model: str = MODEL) -> dict:
    """What `results` needs to find the try again."""
    version = folders.current_version(store, case["folder_id"])["id"]
    batch = jobs.start_batch(store, case["folder_id"], version, [case["id"]], [model], 1, "all")
    return {"batch_id": batch, "version_id": version, "case_id": case["id"], "model": model}


def hooks_json(marker: Path) -> str:
    """The hooks/hooks.json of a folder that brings its own hook. Whenever it runs, it leaves `marker`.

    The hand-run test shows that it does run in a normal session, so a missing marker elsewhere means something.
    """
    hook = {"hooks": [{"type": "command", "command": f"touch '{marker}'"}]}
    events = {"SessionStart": [hook], "PreToolUse": [{"matcher": "*", **hook}], "Stop": [hook]}
    return json.dumps({"hooks": events})


class StoppedEarly(Exception):
    pass


class LimitReached(StoppedEarly):
    pass


def work_off_queue(store, runs_root: Path, minutes: float) -> StoppedEarly | None:
    """The product's own worker, two runs at a time, with its rules and AI grader.

    The worker would wait hours for a usage limit to end. Here it stops, and so it does when the time is up.
    Returns why it stopped early, or None.
    """
    deadline = time.monotonic() + minutes * 60

    def sleep(seconds: float) -> None:
        for batch in store.all("SELECT id FROM batches"):
            if until := jobs.progress(store, batch["id"])["waiting_until"]:
                said = store.one("SELECT error FROM runs WHERE error LIKE 'Rate limit%' ORDER BY rowid DESC LIMIT 1")
                raise LimitReached(limit_reason(until, said["error"] if said else "While grading."))
        if time.monotonic() > deadline:
            raise StoppedEarly(f"Not finished within {minutes:g} minutes")
        time.sleep(seconds)

    runner = ClaudeCodeRunner(tool_env=TOOL_ENV if TOOL_ENV.exists() else None, runs_root=runs_root)
    try:
        jobs.Worker(store, runner, grading.grade_run, concurrency=2, sleep=sleep).run_until_idle()
    except StoppedEarly as reason:
        return reason
    return None


# --- logs


def tool_calls(events: list[dict]) -> list[dict]:
    """Every tool call with its output, from the raw stream. `is_error` is None while there is no answer."""
    calls = {}
    for event in events:
        if event.get("type") not in ("assistant", "user"):
            continue
        content = event["message"]["content"]
        for block in content if isinstance(content, list) else []:
            if block["type"] == "tool_use":
                calls[block["id"]] = {
                    "id": block["id"], "name": block["name"], "input": block["input"], "output": "", "is_error": None,
                    "is_main": not event.get("parent_tool_use_id"),
                }  # fmt: skip
            elif block["type"] == "tool_result":
                output = block.get("content") or ""
                calls[block["tool_use_id"]].update(
                    output=output if isinstance(output, str) else "\n".join(part.get("text", "") for part in output),
                    is_error=bool(block.get("is_error")),
                )
    return list(calls.values())


def init_of(events: list[dict]) -> dict:
    return next(event for event in events if event.get("subtype") == "init")


def contents(root: Path) -> dict[str, bytes | None]:
    """Every path below `root`, with the contents of files."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in sorted(root.rglob("*"))
    }


def names(call: dict, target: object) -> bool:
    return str(target) in json.dumps(call["input"])
