"""The only module that starts `claude`.

Every child gets an environment built from nothing, so it uses the subscription login and never an
API key, and none of your own Claude Code settings.
"""

import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

SYSTEM_PATH = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
SWITCHES = {
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1",
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
    "ENABLE_TOOL_SEARCH": "false",
}
# API keys, tokens and other providers: anything that would replace the subscription login.
CREDENTIAL = re.compile(r"ANTHROPIC_.*|CLAUDE_CODE_(API_KEY|OAUTH|USE)_.*")
LIMIT_TEXT = re.compile(r"\b(rate|usage|session|weekly) limit", re.IGNORECASE)
STDERR_TAIL_BYTES = 8_000
STOP_GRACE_S = 5


@dataclass(frozen=True)
class RateLimit:
    resets_at: int | None = None  # seconds since 1970
    kind: str | None = None  # such as "five_hour"


@dataclass(frozen=True)
class RunResult:
    exit_code: int
    timed_out: bool
    duration_ms: int
    result: dict | None  # the last `result` event
    rate_limit: RateLimit | None
    stderr_tail: str


@dataclass(frozen=True)
class Answer:
    text: str | None
    data: dict | None  # only with a schema
    cost_usd: float
    tokens_in: int  # including what was read from and written to the cache
    tokens_out: int
    error: str | None
    rate_limit: RateLimit | None


def child_env(
    tmp: str | Path | None, zdot: str | Path | None, path_dirs: list[str], extra: dict[str, str] | None
) -> dict[str, str]:
    """The whole environment of a child. `extra` can add variables but not replace ours."""
    _refuse_credentials(extra or {})
    user = pwd.getpwuid(os.getuid()).pw_name
    env = {
        "HOME": os.path.expanduser("~"),  # the login is found through it
        "USER": user,
        "LOGNAME": user,
        "SHELL": "/bin/zsh",  # the shell that reads ZDOTDIR
        "LANG": "en_US.UTF-8",
        "PATH": ":".join([*map(str, path_dirs), *SYSTEM_PATH]),
        **SWITCHES,
    }
    if tmp:
        env |= {"TMPDIR": str(tmp), "CLAUDE_CODE_TMPDIR": str(tmp)}
    if zdot:
        env["ZDOTDIR"] = str(zdot)
    return {**(extra or {}), **env}


def _refuse_credentials(env: dict[str, str]) -> None:
    names = sorted(name for name in env if CREDENTIAL.fullmatch(name))
    if names:
        raise ValueError(f"Runs use the subscription login only, so these can't be passed on: {', '.join(names)}")


def run(
    prompt: str,
    *,
    model: str,
    cwd: str | Path,
    env: dict[str, str],
    args: list[str],
    timeout_s: float,
    stdout_path: str | Path,
    claude_bin: str | None = None,
) -> RunResult:
    """Run `claude -p` to its end or the timeout. The raw stream goes straight to `stdout_path`."""
    _refuse_credentials(env)
    binary = _find_claude(claude_bin)
    command = [
        binary, "-p", "--model", model, "--output-format", "stream-json", "--verbose",
        "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence", *args,
    ]  # fmt: skip
    # Files instead of pipes: nothing to drain, so nothing can hang. The prompt goes through stdin
    # because an argument can't start with a dash or be very long.
    with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as stderr, open(stdout_path, "wb") as stdout:
        stdin.write(prompt.encode())
        stdin.seek(0)
        started = time.monotonic()
        process = subprocess.Popen(
            command, cwd=cwd, env=_with_node(env, binary), stdin=stdin, stdout=stdout, stderr=stderr,
            start_new_session=True,
        )  # fmt: skip
        timed_out = False
        try:
            process.wait(timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            _stop_group(process)
        duration_ms = round((time.monotonic() - started) * 1000)
        stderr.seek(max(0, stderr.seek(0, os.SEEK_END) - STDERR_TAIL_BYTES))
        stderr_tail = stderr.read().decode(errors="replace")

    result, rate_limit = _read_outcome(Path(stdout_path))
    return RunResult(process.returncode, timed_out, duration_ms, result, rate_limit, stderr_tail)


def _find_claude(given: str | None) -> str:
    found = given or os.environ.get("EVALCORE_CLAUDE_BIN") or shutil.which("claude")
    if not found:
        raise FileNotFoundError("`claude` is not on the PATH. Install Claude Code, or set EVALCORE_CLAUDE_BIN.")
    return os.path.abspath(found)


def _with_node(env: dict[str, str], binary: str) -> dict[str, str]:
    """Some installs of `claude` are a node script, with `node` in the same folder."""
    with open(binary, "rb") as file:
        first_line = file.readline(200)
    if first_line.startswith(b"#!") and b"node" in first_line:
        return {**env, "PATH": f"{env['PATH']}:{os.path.dirname(binary)}"}
    return env


def _stop_group(process: subprocess.Popen) -> None:
    """Stop claude and what it started. It is asked first, so it can stop its own shells."""
    if process.poll() is None:
        _signal_group(process.pid, signal.SIGTERM)
        try:
            process.wait(STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            pass
    _signal_group(process.pid, signal.SIGKILL)
    process.wait()


def _signal_group(group: int, number: signal.Signals) -> None:
    try:
        os.killpg(group, number)
    except (ProcessLookupError, PermissionError):  # macOS answers "not permitted" when only a zombie is left
        pass


def _events(path: Path) -> Iterator[dict]:
    with open(path, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue  # a warning, or a line cut off by a timeout
            if isinstance(event, dict):
                yield event


def _read_outcome(path: Path) -> tuple[dict | None, RateLimit | None]:
    """The last result, and the rate limit if that is what stopped the run."""
    result = rejected = None
    retrying = False
    for event in _events(path):
        kind = event.get("type")
        if kind == "result":
            result = event
        elif kind == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            if info.get("status") == "rejected":
                rejected = RateLimit(info.get("resetsAt"), info.get("rateLimitType"))
        elif kind == "system" and event.get("subtype") == "api_retry":
            retrying = event.get("error") == "rate_limit"
        elif kind == "user":
            retrying = False  # a tool ran, so a retry had worked

    if result and not result.get("is_error"):
        return result, None
    text = str((result or {}).get("result") or "")
    if (result or {}).get("api_error_status") == 429 or LIMIT_TEXT.search(text) or retrying:
        rejected = rejected or RateLimit()
    return result, rejected


def ask(
    prompt: str,
    *,
    system: str,
    schema: dict | None,
    model: str,
    effort: str | None = None,
    timeout_s: float = 300,
    extra_env: dict[str, str] | None = None,
) -> Answer:
    """One question to Claude without tools, in an empty folder. Failures come back in `error`."""
    with tempfile.TemporaryDirectory(prefix="evalcore-ask-") as name:
        folder = Path(name)
        work, tmp, system_file = folder / "work", folder / "tmp", folder / "system.txt"
        work.mkdir()
        tmp.mkdir()
        system_file.write_text(system, encoding="utf-8")
        args = ["--tools", "", "--system-prompt-file", str(system_file)]
        if schema is not None:
            args += ["--json-schema", json.dumps(schema)]
        if effort:
            args += ["--effort", effort]
        done = run(
            prompt, model=model, cwd=work, env=child_env(tmp, None, [], extra_env), args=args,
            timeout_s=timeout_s, stdout_path=folder / "raw.jsonl",
        )  # fmt: skip

    result = done.result or {}
    usage = result.get("usage") or {}
    data = result.get("structured_output")
    return Answer(
        text=result.get("result"),
        data=data,
        cost_usd=result.get("total_cost_usd") or 0.0,
        tokens_in=sum(
            usage.get(name) or 0
            for name in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        ),
        tokens_out=usage.get("output_tokens") or 0,
        error=_error(done, timeout_s, answered=schema is None or data is not None),
        rate_limit=done.rate_limit,
    )


def _error(done: RunResult, timeout_s: float, *, answered: bool) -> str | None:
    if done.timed_out:
        return f"No answer within {timeout_s:g} seconds"
    result = done.result or {}
    if done.result is None or result.get("is_error") or done.exit_code != 0:
        details = result.get("result") or done.stderr_tail.strip() or result.get("subtype")
        return str(details or f"claude exited with code {done.exit_code}")
    return None if answered else "The answer did not follow the schema"
