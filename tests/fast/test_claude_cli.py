"""The only code that starts `claude`: what it passes on, what it reports back, what it leaves behind."""

import importlib
import json
import os
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest
from fake_programs import FAKE_CLAUDE, python_program, shell_program

MODEL = "claude-haiku-5-5"
RESETS_AT = 1797934800
ARGV_LIMIT = 128 * 1024
# For runs that are meant to time out: helpers start in well under a second, also on a busy machine.
# PROMPTLY is well before a helper would end by itself, after a minute or more.
TIMEOUT_S = 3
PROMPTLY_S = 30
GONE_WITHIN_S = 5  # a killed process is listed until the system clears it
CREDENTIALS = ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN"]
SWITCHES = {
    "EVALCORE_RUN": "1",  # tells the hook for hand runs to ignore this session
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1",
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
    "ENABLE_TOOL_SEARCH": "false",
}
BASIC = {"HOME", "USER", "LOGNAME", "SHELL", "LANG", "PATH"}
PER_RUN = {"TMPDIR", "ZDOTDIR", "CLAUDE_CODE_TMPDIR"}
# The fake is a Python program: Python, macOS and Apple's python3 launcher add these to its environment.
ADDED_BY_PYTHON = {"__CF_USER_TEXT_ENCODING", "LC_CTYPE", "SDKROOT", "CPATH", "LIBRARY_PATH", "MANPATH"}


@pytest.fixture
def cli():
    try:
        return importlib.import_module("evalcore.claude_cli")
    except ModuleNotFoundError as error:
        pytest.fail(f"not built yet: {error}")


@pytest.fixture
def leaky_parent(monkeypatch):
    """A parent process with everything that must not reach the child."""
    names = [*CREDENTIALS, "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SOMETHING_NEW", "AWS_SECRET_ACCESS_KEY"]
    for name in names:
        monkeypatch.setenv(name, "leak")
    return names


class Fake:
    """Points the fake `claude` at a script of rules and reads back what it was given."""

    def __init__(self, folder):
        self.folder = folder
        self.log = folder / "calls.jsonl"
        self.extra = {"FAKE_CLAUDE_LOG": str(self.log)}

    def script(self, *rules):
        path = self.folder / "script.json"
        path.write_text(json.dumps(rules))
        self.extra["FAKE_CLAUDE_SCRIPT"] = str(path)

    def stream(self, *events, **rule):
        (self.folder / "stream.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events))
        self.script({"stream": "stream.jsonl", **rule})

    def call(self):
        [line] = self.log.read_text().splitlines()
        return json.loads(line)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    folder = tmp_path / "fake"
    folder.mkdir()
    monkeypatch.setenv("EVALCORE_CLAUDE_BIN", str(FAKE_CLAUDE))
    return Fake(folder)


@pytest.fixture
def run(cli, fake, tmp_path):
    work = tmp_path / "work"
    work.mkdir()

    def start(prompt="hello", **changes):
        options = {
            "model": MODEL, "cwd": work, "env": cli.child_env(None, None, [], fake.extra), "args": [],
            "timeout_s": 30, "stdout_path": tmp_path / "raw.jsonl", **changes,
        }
        return cli.run(prompt, **options)

    return start


def option(argv, name):
    assert argv.count(name) == 1, f"{name} should be passed once: {argv}"
    return argv[argv.index(name) + 1]


# --- child_env ----------------------------------------------------------------------------


def test_the_child_environment_is_built_from_nothing(cli, leaky_parent, tmp_path):
    env = cli.child_env(tmp_path / "tmp", tmp_path / "zdot", ["/opt/tools/bin"], {"FAKE_CLAUDE_LOG": "/x"})

    assert set(env) == BASIC | PER_RUN | set(SWITCHES) | {"FAKE_CLAUDE_LOG"}
    assert {name: env[name] for name in SWITCHES} == SWITCHES
    assert env["HOME"] == os.environ["HOME"]
    assert env["TMPDIR"] == env["CLAUDE_CODE_TMPDIR"] == str(tmp_path / "tmp")
    assert env["ZDOTDIR"] == str(tmp_path / "zdot")
    assert env["FAKE_CLAUDE_LOG"] == "/x"
    assert "leak" not in env.values()


def test_the_path_is_the_given_folders_then_the_system(cli, monkeypatch):
    monkeypatch.setenv("PATH", f"/parent/only/bin:{os.environ['PATH']}")
    path = cli.child_env(None, None, ["/opt/b/bin", "/opt/a/bin"], None)["PATH"].split(":")

    assert path[:2] == ["/opt/b/bin", "/opt/a/bin"]
    assert {"/usr/bin", "/bin"} <= set(path)
    assert "/parent/only/bin" not in path


def test_run_folders_are_optional(cli, leaky_parent):
    env = cli.child_env(None, None, [], None)

    assert BASIC | set(SWITCHES) <= set(env) <= BASIC | set(SWITCHES) | {"TMPDIR"}
    assert all(isinstance(value, str) for value in env.values())


@pytest.mark.parametrize("name", CREDENTIALS)
def test_a_credential_cannot_be_passed_as_an_extra(cli, name):
    with pytest.raises(ValueError, match=name):
        cli.child_env(None, None, [], {name: "secret"})


# --- run: what claude is given ------------------------------------------------------------


def test_run_starts_claude_with_the_isolation_flags(run, fake, tmp_path):
    run("Reconcile the ledger", args=["--effort", "low"])

    call = fake.call()
    argv = call["argv"]
    assert option(argv, "--model") == MODEL
    assert option(argv, "--output-format") == "stream-json"
    assert option(argv, "--setting-sources") == ""
    assert option(argv, "--effort") == "low"
    assert {"-p", "--verbose", "--strict-mcp-config", "--no-session-persistence"} <= set(argv)
    assert call["prompt"] == "Reconcile the ledger"
    assert call["cwd"] == str((tmp_path / "work").resolve())


def test_run_passes_exactly_the_given_environment(cli, run, fake, leaky_parent):
    env = cli.child_env(None, None, [], fake.extra)
    run(env=env)

    seen = fake.call()["env"]
    assert {name: value for name, value in seen.items() if name not in ADDED_BY_PYTHON} == env


def test_run_does_not_share_our_stdin(run, fake):
    """`claude -p` adds whatever is on stdin to the prompt."""
    ours, (reader, writer) = os.dup(0), os.pipe()
    try:
        os.write(writer, b"typed by accident")
        os.dup2(reader, 0)
        run("hello")
    finally:
        os.dup2(ours, 0)
        for fd in (ours, reader, writer):
            os.close(fd)

    assert fake.call()["prompt"] == "hello"


def test_a_prompt_that_starts_with_a_dash_arrives_whole(run, fake):
    """The real command reads such an argument as an unknown option and exits."""
    prompt = "- check cash\n- check receivables"
    result = run(prompt)

    assert result.exit_code == 0, result.stderr_tail
    assert fake.call()["prompt"] == prompt


def test_claude_is_found_on_the_path_or_given(cli, run, fake, tmp_path, monkeypatch):
    on_path = tmp_path / "bin"
    on_path.mkdir()
    (on_path / "claude").symlink_to(FAKE_CLAUDE)
    monkeypatch.setenv("PATH", f"{on_path}:{os.environ['PATH']}")
    monkeypatch.delenv("EVALCORE_CLAUDE_BIN")
    assert run().result["result"] == "ok"

    monkeypatch.setenv("EVALCORE_CLAUDE_BIN", "/nowhere/claude")
    assert run(claude_bin=str(FAKE_CLAUDE)).result["result"] == "ok"


# --- run: what comes back -----------------------------------------------------------------


def test_run_keeps_the_raw_stream_and_returns_the_last_result(run, fake, tmp_path):
    events = [
        {"type": "system", "subtype": "init"},
        {"type": "result", "subtype": "success", "is_error": False, "result": "first"},
        {"type": "result", "subtype": "success", "is_error": False, "result": "last é"},
    ]
    fake.stream(*events)
    result = run()

    assert (tmp_path / "raw.jsonl").read_bytes() == (fake.folder / "stream.jsonl").read_bytes()
    assert result.result == events[-1]
    assert (result.exit_code, result.timed_out, result.rate_limit) == (0, False, None)


def test_a_line_that_is_not_json_does_not_lose_the_result(run, fake, tmp_path):
    (fake.folder / "odd.jsonl").write_text('warning: something\n[1]\n{"type":"result","is_error":false,"result":"fine"}\n')
    fake.script({"stream": "odd.jsonl"})

    assert run().result["result"] == "fine"
    assert "warning: something" in (tmp_path / "raw.jsonl").read_text()


def test_the_stream_is_written_while_claude_is_still_running(run, fake, tmp_path):
    fake.script({"sleep_s": 3})
    raw = tmp_path / "raw.jsonl"
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    deadline = time.monotonic() + 20
    while worker.is_alive() and time.monotonic() < deadline:
        if raw.exists() and '"init"' in raw.read_text():
            break
        time.sleep(0.02)
    seen_while_running = worker.is_alive() and raw.exists() and '"init"' in raw.read_text()
    worker.join(timeout=20)

    assert seen_while_running
    assert '"type": "result"' in raw.read_text()


def test_a_failure_is_returned_with_its_exit_code_and_the_end_of_stderr(run, fake):
    """More than a pipe holds, so an undrained stderr would hang the run."""
    fake.script({"exit_code": 3, "stderr": "noise\n" * 50_000 + "the real reason"})
    result = run()

    assert (result.exit_code, result.timed_out, result.result) == (3, False, None)
    assert result.stderr_tail.endswith("the real reason")
    assert len(result.stderr_tail) < 100_000


def test_a_timeout_stops_the_run_and_keeps_what_was_written(run, fake, tmp_path):
    fake.script({"sleep_s": 60})
    started = time.monotonic()
    result = run(timeout_s=TIMEOUT_S)

    assert result.timed_out is True
    assert result.result is None
    assert TIMEOUT_S * 1000 <= result.duration_ms < PROMPTLY_S * 1000
    assert time.monotonic() - started < PROMPTLY_S
    assert '"init"' in (tmp_path / "raw.jsonl").read_text()


def is_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_timeout_leaves_no_grandchild(cli, run, tmp_path):
    """Claude's Bash tool starts processes of its own; this one also ignores a polite request to stop."""
    pid_file = tmp_path / "grandchild.pid"
    program = shell_program(
        tmp_path / "spawner", '(trap "" TERM; exec sleep 120) &\necho $! > "$PID_FILE"\nsleep 120\n'
    )
    env = cli.child_env(None, None, [], {"PID_FILE": str(pid_file)})

    started = time.monotonic()
    result = run(claude_bin=str(program), env=env, timeout_s=TIMEOUT_S)
    elapsed = time.monotonic() - started
    pid = int(pid_file.read_text())
    try:
        deadline = time.monotonic() + GONE_WITHIN_S
        while is_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not is_alive(pid)
    finally:
        if is_alive(pid):
            os.kill(pid, signal.SIGKILL)
    assert result.timed_out is True
    assert elapsed < PROMPTLY_S


# Starts a process in a session of its own, as a daemon does, so stopping claude's group misses it.
SPAWNER = """
import os, subprocess, sys, time

def detach():
    child = subprocess.Popen(["/bin/sleep", "120"], start_new_session=True)
    with open(os.environ["PID_FILE"], "w") as file:
        file.write(str(child.pid))

if os.environ["PARENT"] == "exits first":
    if os.fork() == 0:
        detach()
        time.sleep(1)  # long enough to be seen on a busy machine
        os._exit(0)
    os.wait()
else:
    detach()
time.sleep(float(os.environ["THEN_SLEEP"]))
"""


@pytest.fixture
def unrelated():
    """Processes of ours that claude didn't start: one in our group, one in its own session."""
    ours = [subprocess.Popen(["/bin/sleep", "120"], start_new_session=own) for own in (False, True)]
    yield ours
    for process in ours:
        process.kill()
        process.wait()


@pytest.mark.parametrize("end", ["normal end", "timeout"])
@pytest.mark.parametrize("parent", ["lives", "exits first"])
def test_no_detached_process_survives_a_run(cli, run, tmp_path, unrelated, parent, end):
    pid_file = tmp_path / "detached.pid"
    program = python_program(tmp_path / "spawner", SPAWNER)
    seconds = {"normal end": "1", "timeout": "60"}[end]
    env = cli.child_env(None, None, [], {"PID_FILE": str(pid_file), "PARENT": parent, "THEN_SLEEP": seconds})

    result = run(claude_bin=str(program), env=env, timeout_s={"normal end": 30, "timeout": TIMEOUT_S}[end])
    pid = int(pid_file.read_text())
    try:
        deadline = time.monotonic() + GONE_WITHIN_S
        while is_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not is_alive(pid)
    finally:
        if is_alive(pid):
            os.kill(pid, signal.SIGKILL)
    assert result.timed_out is (end == "timeout")
    assert [process.poll() for process in unrelated] == [None, None]


def test_a_reused_process_id_is_not_killed(cli, unrelated):
    """The id was recorded for a process that has ended, and now belongs to another one."""
    process, _ = unrelated
    start_of_another = cli.process_start(1)
    assert start_of_another not in (None, cli.process_start(process.pid))

    cli.kill_processes({process.pid: start_of_another})
    time.sleep(0.3)
    assert process.poll() is None

    cli.kill_processes({process.pid: cli.process_start(process.pid)})
    assert process.wait(timeout=5) == -signal.SIGKILL
    cli.kill_processes({process.pid: start_of_another})  # already gone: nothing to do


def test_claude_runs_in_its_own_process_group(run, fake):
    run()

    call = fake.call()
    assert call["pgid"] == call["pid"]


# --- rate limits --------------------------------------------------------------------------


def limit_event(status, kind="five_hour"):
    return {
        "type": "rate_limit_event",
        "rate_limit_info": {"status": status, "resetsAt": RESETS_AT, "rateLimitType": kind},
    }


def result_event(text, is_error):
    return {"type": "result", "subtype": "success", "is_error": is_error, "result": text}


def said(text, **extra):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}, **extra}


def retry_event(error):
    return {"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 10, "error": error}


def test_a_rejected_rate_limit_event_says_when_to_try_again(run, fake):
    fake.stream(limit_event("allowed"), limit_event("rejected"), result_event("Stopped", True), exit_code=1)
    limit = run().rate_limit

    assert (limit.resets_at, limit.kind) == (RESETS_AT, "five_hour")


@pytest.mark.parametrize(
    "between",
    [
        pytest.param(limit_event("allowed", "seven_day"), id="another window is fine"),
        pytest.param(said("You've hit your limit", error="rate_limit"), id="only an error message"),
    ],
)
def test_a_rejection_that_was_not_lifted_is_a_limit(run, fake, between):
    fake.stream(limit_event("rejected"), between, result_event("Stopped", True), exit_code=1)
    limit = run().rate_limit

    assert (limit.resets_at, limit.kind) == (RESETS_AT, "five_hour")


@pytest.mark.parametrize(
    "events",
    [
        pytest.param([result_event("You've hit your limit · resets 3pm", True)], id="hit your limit"),
        pytest.param([result_event("You've hit your Opus limit", True)], id="hit your Opus limit"),
        pytest.param([result_event("5-hour limit reached", True)], id="5-hour limit reached"),
        pytest.param([result_event("Claude AI usage limit reached", True)], id="usage limit text"),
        pytest.param([result_event("API Error: Rate limit exceeded", True)], id="rate limit text"),
        pytest.param([retry_event("rate_limit"), result_event("Gave up", True)], id="retries, then an error"),
        pytest.param([retry_event("rate_limit")], id="retries, then no result"),
    ],
)
def test_a_limit_without_a_reset_time_is_still_a_limit(run, fake, events):
    fake.stream(*events, exit_code=1)
    limit = run().rate_limit

    assert limit is not None
    assert limit.resets_at is None


@pytest.mark.parametrize(
    ("events", "exit_code"),
    [
        pytest.param([limit_event("allowed"), result_event("Done", False)], 0, id="allowed"),
        pytest.param([limit_event("allowed_warning"), result_event("Done", False)], 0, id="warning"),
        pytest.param([result_event("The API has a rate limit of 10", False)], 0, id="an answer about limits"),
        pytest.param([retry_event("rate_limit"), result_event("Done", False)], 0, id="a retry that worked"),
        pytest.param([retry_event("server_error"), result_event("Overloaded", True)], 1, id="another error"),
        pytest.param([result_event("The credit limit reached 5000", False)], 0, id="an answer with 'limit reached'"),
        pytest.param(
            [limit_event("rejected"), limit_event("allowed"), result_event("Invalid model", True)], 1,
            id="rejected, then lifted",
        ),
        pytest.param(
            [limit_event("rejected"), said("Next, cash."), result_event("Invalid model", True)], 1,
            id="rejected, then progress",
        ),
        pytest.param(
            [retry_event("rate_limit"), said("Next, cash."), result_event("Invalid model", True)], 1,
            id="a retry that worked, then another error",
        ),
        pytest.param([limit_event("allowed"), result_event("Invalid model", True)], 1, id="allowed, other error"),
    ],
)
def test_these_are_not_rate_limits(run, fake, events, exit_code):
    fake.stream(*events, exit_code=exit_code)
    result = run()

    assert result.result == events[-1]
    assert result.rate_limit is None


# --- a second turn, as when a background agent reports back ---------------------------------

INIT = {"type": "system", "subtype": "init"}


@pytest.mark.parametrize("last", ["rejected", "timeout", "end of stream"])
def test_an_unfinished_second_turn_is_not_a_success(run, fake, last):
    events = [INIT, result_event("Waiting for the agent", False), INIT]
    if last == "rejected":
        events.append(limit_event("rejected"))
    fake.stream(*events, linger_s=60 if last == "timeout" else 0)
    result = run(timeout_s=TIMEOUT_S if last == "timeout" else 30)

    assert result.result is None
    assert result.timed_out is (last == "timeout")
    assert (result.rate_limit and result.rate_limit.resets_at) == (RESETS_AT if last == "rejected" else None)


def test_a_finished_second_turn_gives_the_result(run, fake):
    fake.stream(INIT, result_event("Waiting for the agent", False), INIT, result_event("All done", False))

    assert run().result["result"] == "All done"


# --- ask ----------------------------------------------------------------------------------

SCHEMA = {"type": "object", "properties": {"verdict": {"type": "string"}}, "required": ["verdict"]}


@pytest.fixture
def ask(cli, fake, tmp_path, monkeypatch):
    """Asks through the fake. `ask.scratch` is where temporary folders are made."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    def start(prompt="Grade this", **changes):
        options = {"system": "You are a grader", "schema": None, "model": MODEL, "extra_env": fake.extra, **changes}
        return cli.ask(prompt, **options)

    start.scratch = scratch
    return start


def assert_nothing_left(ask, call):
    assert not Path(call["cwd"]).exists()
    assert [path for path in ask.scratch.rglob("*") if not path.is_dir()] == []


def test_ask_returns_the_structured_answer_and_its_cost(ask, fake):
    fake.script({"structured": {"verdict": "failed"}})
    answer = ask(schema=SCHEMA)

    assert answer.data == {"verdict": "failed"}
    assert answer.cost_usd == pytest.approx(0.0125)
    # Input counts what was read from and written to the cache, as in the trace.
    assert (answer.tokens_in, answer.tokens_out) == (10 + 200 + 3000, 45)
    assert (answer.error, answer.rate_limit) == (None, None)


def test_ask_tells_the_hook_for_hand_runs_to_ignore_it(ask, fake):
    ask(extra_env={**fake.extra, "EVALCORE_RUN": "0"})

    assert fake.call()["env"]["EVALCORE_RUN"] == "1"


def test_ask_returns_plain_text_without_a_schema(ask, fake):
    fake.script({"result": "Looks right"})
    answer = ask()

    assert (answer.text, answer.data, answer.error) == ("Looks right", None, None)
    assert "--json-schema" not in fake.call()["argv"]
    assert "--effort" not in fake.call()["argv"]


def test_ask_gives_claude_no_tools_and_an_empty_folder_that_is_removed(ask, fake, leaky_parent):
    fake.script({"structured": {"verdict": "passed"}})
    ask(schema=SCHEMA, effort="low")

    call = fake.call()
    argv = call["argv"]
    assert option(argv, "--tools") == ""
    assert option(argv, "--setting-sources") == ""
    assert "--strict-mcp-config" in argv
    assert json.loads(option(argv, "--json-schema")) == SCHEMA
    assert option(argv, "--effort") == "low"
    assert (call["system"], call["prompt"], call["model"]) == ("You are a grader", "Grade this", MODEL)
    assert not set(leaky_parent) & set(call["env"])
    assert call["cwd_files"] == []
    assert_nothing_left(ask, call)


@pytest.mark.parametrize("long", ["prompt", "system"])
def test_long_text_is_not_passed_as_an_argument(ask, fake, long):
    """macOS refuses to start a program with about 1 MB of arguments."""
    text = "- a line of a long run é\n" * 45_000
    texts = {"prompt": "Grade this", "system": "You are a grader", long: text}
    answer = ask(texts["prompt"], system=texts["system"])

    call = fake.call()
    assert answer.error is None
    assert (call["prompt"], call["system"]) == (texts["prompt"], texts["system"])
    assert max(len(arg.encode()) for arg in call["argv"]) < ARGV_LIMIT
    assert_nothing_left(ask, call)


def test_ask_reports_a_failure(ask, fake):
    fake.script({"exit_code": 1, "stderr": "Invalid model name"})
    answer = ask(schema=SCHEMA)

    assert "Invalid model name" in answer.error
    assert answer.data is None
    assert_nothing_left(ask, fake.call())


def test_ask_reports_an_error_result(ask, fake):
    fake.stream(result_event("Prompt is too long", True), exit_code=1)

    assert "Prompt is too long" in ask().error


def test_ask_reports_a_rate_limit(ask, fake):
    fake.script({"rate_limited": True, "resets_at": RESETS_AT})
    answer = ask()

    assert answer.rate_limit.resets_at == RESETS_AT
    assert answer.error


def test_ask_reports_a_timeout(ask, fake):
    fake.script({"sleep_s": 60})
    answer = ask(timeout_s=TIMEOUT_S)

    assert answer.error
    assert_nothing_left(ask, fake.call())
