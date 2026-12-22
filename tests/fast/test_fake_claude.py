"""The fake `claude` that the other suites rely on. Called here directly, as a program."""

import json
import os
import subprocess
import sys
import time

import pytest
from fake_programs import FAKE_CLAUDE, LAUNCHER, fake_claude, python_program, real_program

BASE = ["--output-format", "stream-json", "--verbose"]

MCP_SERVER = '''
import json, os, sys
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    method, params = message["method"], message.get("params", {})
    if method == "initialize":
        result = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "mini", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]}
    else:
        with open(os.environ["MINI_LOG"], "a") as log:
            log.write(json.dumps(params) + "\\n")
        result = {"content": [{"type": "text", "text": "heard " + params["arguments"]["say"]}]}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
'''


class Fake:
    def __init__(self, folder):
        self.folder = folder
        self.work = folder / "work"
        self.work.mkdir()
        self.log = folder / "log.jsonl"
        self.env = {"PATH": os.environ["PATH"], "FAKE_CLAUDE_LOG": str(self.log)}

    def script(self, *rules):
        path = self.folder / "script.json"
        path.write_text(json.dumps(rules))
        self.env["FAKE_CLAUDE_SCRIPT"] = str(path)

    def __call__(self, *args, prompt="hello", stdin=""):
        head = ["-p"] if prompt is None else ["-p", prompt]
        return subprocess.run(
            [str(FAKE_CLAUDE), *head, *BASE, *args], cwd=self.work, env=self.env, input=stdin,
            capture_output=True, text=True, timeout=30,
        )

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]


@pytest.fixture
def fake(tmp_path):
    return Fake(tmp_path)


def events(done):
    return [json.loads(line) for line in done.stdout.splitlines()]


def result(done):
    return events(done)[-1]


def test_it_records_the_call_and_succeeds_without_a_script(fake):
    fake.env["EXTRA"] = "1"
    done = fake("--model", "claude-haiku-5-5", "--tools", "", "--system-prompt", "Be brief")

    assert done.returncode == 0
    assert (result(done)["type"], result(done)["result"], result(done)["is_error"]) == ("result", "ok", False)
    [call] = fake.calls()
    assert call["argv"][:2] == ["-p", "hello"]
    assert call["env"]["EXTRA"] == "1"
    assert call["cwd"] == str(fake.work.resolve())
    assert (call["model"], call["prompt"], call["system"]) == ("claude-haiku-5-5", "hello", "Be brief")


def test_the_prompt_can_come_from_stdin(fake):
    assert fake(prompt=None, stdin="long prompt").returncode == 0
    assert fake.calls()[0]["prompt"] == "long prompt"


@pytest.mark.parametrize("args", [("--no-such-flag",), ("- a list item",)])
def test_it_rejects_what_the_real_command_rejects(fake, args):
    done = fake(*args)

    assert done.returncode == 1
    assert "unknown option" in done.stderr


def test_it_accepts_the_flags_that_confine_the_file_tools(fake):
    assert fake("--restricted", "--add-dir", "/some/plugin").returncode == 0


def test_the_first_matching_rule_answers(fake):
    fake.script(
        {"when": {"model": "m2"}, "result": "by model"},
        {"when": {"prompt_contains": "ledger", "system_contains": "grader"}, "result": "by both"},
        {"when": {"prompt_contains": "ledger"}, "result": "by prompt"},
    )

    assert result(fake("--model", "m2"))["result"] == "by model"
    assert result(fake("--system-prompt", "a grader", prompt="the ledger"))["result"] == "by both"
    assert result(fake(prompt="the ledger"))["result"] == "by prompt"
    unmatched = fake(prompt="something else")
    assert unmatched.returncode == 97
    assert "no rule matches" in unmatched.stderr


def test_a_mistyped_rule_key_is_an_error(fake):
    fake.script({"reslt": "typo"})

    assert fake().returncode == 97


def test_a_rule_is_used_up_after_n_calls(fake):
    fake.script({"times": 2, "rate_limited": True, "resets_at": 1797934800}, {"result": "after"})

    first, second, third = fake(), fake(), fake()

    for limited in (first, second):
        assert limited.returncode == 1
        [event] = [e for e in events(limited) if e["type"] == "rate_limit_event"]
        assert event["rate_limit_info"]["status"] == "rejected"
        assert event["rate_limit_info"]["resetsAt"] == 1797934800
        assert result(limited)["is_error"] is True
        # Marked as an error, as the real one is, so it can't be taken for an answer.
        assert [e["error"] for e in events(limited) if e["type"] == "assistant"] == ["rate_limit"]
    assert (third.returncode, result(third)["result"]) == (0, "after")


def test_a_recording_is_replayed_unchanged(fake):
    recording = '{"type":"system","subtype":"init"}\nnot json\n{"type":"result","result":"é"}\n'
    (fake.folder / "rec.jsonl").write_text(recording, encoding="utf-8")
    fake.script({"stream": "rec.jsonl"})

    assert fake().stdout == recording


def test_structured_output_needs_a_schema(fake):
    fake.script({"structured": {"verdict": "passed"}})

    assert result(fake("--json-schema", "{}"))["structured_output"] == {"verdict": "passed"}
    assert "structured_output" not in result(fake())


def test_files_are_written_in_the_working_directory(fake):
    fake.script({"files": {"out/report.md": "# Done\n"}})
    fake()

    assert (fake.work / "out" / "report.md").read_text() == "# Done\n"


def test_tool_calls_reach_the_configured_server(fake):
    server, heard = fake.folder / "mini.py", fake.folder / "heard.jsonl"
    server.write_text(MCP_SERVER)
    config = fake.folder / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {
        "mini": {"command": sys.executable, "args": [str(server)], "env": {"MINI_LOG": str(heard)}},
    }}))
    fake.script({"tool_calls": [
        {"server": "mini", "tool": "echo", "arguments": {"say": "one"}},
        {"server": "mini", "tool": "echo", "arguments": {"say": "two"}},
    ]})

    done = fake("--mcp-config", str(config))

    assert done.returncode == 0, done.stderr
    assert [json.loads(line)["arguments"]["say"] for line in heard.read_text().splitlines()] == ["one", "two"]
    blocks = [e["message"]["content"][0] for e in events(done) if e["type"] in ("assistant", "user")]
    assert [b["name"] for b in blocks if b["type"] == "tool_use"] == ["mcp__mini__echo"] * 2
    assert [b["content"][0]["text"] for b in blocks if b["type"] == "tool_result"] == ["heard one", "heard two"]


def test_a_failure_has_its_exit_code_and_stderr_but_no_result(fake):
    fake.script({"exit_code": 3, "stderr": "boom"})
    done = fake()

    assert (done.returncode, done.stderr) == (3, "boom")
    assert [e["type"] for e in events(done)] == ["system"]


@pytest.mark.parametrize("pause", ["sleep_s", "linger_s"])
def test_it_pauses_after_the_first_or_the_last_event(fake, pause):
    fake.script({pause: 0.5})
    started = time.monotonic()
    fake()

    assert time.monotonic() - started >= 0.5


# --- fake_programs.py ---------------------------------------------------------------------


def test_a_made_up_program_gets_its_arguments_and_never_runs_a_new_executable(tmp_path):
    program = python_program(tmp_path / "with space" / "tool", "import sys\nprint(sys.argv[1:])\nsys.exit(4)\n")
    done = subprocess.run([str(program), "a b", "", "$HOME"], capture_output=True, text=True, timeout=30)

    assert (done.returncode, done.stdout.strip()) == (4, "['a b', '', '$HOME']")
    assert real_program(str(program), None) == LAUNCHER
    assert [path.name for path in program.parent.iterdir() if path.stat().st_mode & 0o111] == ["tool"]


def test_a_fake_claude_keeps_its_rules_and_log_beside_it(tmp_path):
    """Its environment can be empty, as when the code under test builds one from nothing."""
    program = fake_claude(tmp_path / "fake claude")
    command = [str(program), "-p", "hello", *BASE]

    def call():
        return subprocess.run(command, env={}, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)

    assert result(call())["result"] == "ok"
    (program.parent / "script.json").write_text(json.dumps([{"result": "from the rules"}]))
    assert result(call())["result"] == "from the rules"
    assert len((program.parent / "calls.jsonl").read_text().splitlines()) == 2


def test_the_guard_sees_a_new_executable_through_a_link(tmp_path):
    new = tmp_path / "new"
    new.write_text("#!/bin/sh\n")
    (tmp_path / "link").symlink_to(new)

    assert real_program("./new", tmp_path) == new.resolve()
    assert real_program(str(tmp_path / "link"), None) == new.resolve()
    assert real_program("sh", None) is None
    assert real_program(str(tmp_path / "missing"), None) is None
