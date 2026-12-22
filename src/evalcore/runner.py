"""One try of one test: prepare the throwaway folder, run the agent, keep what came out, clean up."""

import json
import re
import sys
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from evalcore import claude_cli, faketools, folders, templates, trace, workspace
from evalcore.claude_cli import RateLimit, RunResult
from evalcore.store import now

DEFAULT_TIMEOUT_S = 900
# Only looked for in Claude Code's own error message, never in what the agent wrote.
NO_LOGIN = re.compile(
    r"not logged in|run /login|invalid api key|failed to authenticate|api error: 401|oauth token has",
    re.IGNORECASE,
)
SERVICE_DOWN = re.compile(r"^(API Error: (5\d\d|Connection|Request timed out)|Unable to connect)", re.IGNORECASE)


@dataclass(frozen=True)
class RunRequest:
    run_id: str
    case_doc: dict
    folder: dict
    version_dir: Path
    model: str
    dest: Path  # where everything is kept
    files: dict[str, Path] = field(default_factory=dict)  # path in the run folder → source


@dataclass(frozen=True)
class RunOutcome:
    status: str  # done, error (the agent failed) or infra_error (says nothing about the tested folder)
    error: str | None = None
    duration_ms: int | None = None
    cost_usd: float | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cli_version: str | None = None
    final_text: str | None = None
    rate_limit: RateLimit | None = None
    login_required: bool = False


class AgentRunner(Protocol):
    def run(self, request: RunRequest) -> RunOutcome: ...

    def discard(self, run_id: str) -> None:
        """Stop the run if it is going on here, and remove what is left of it."""


class Discarded(Exception):
    def __init__(self):
        super().__init__("The run was stopped before it finished")


class ClaudeCodeRunner:
    def __init__(
        self,
        claude_bin: str | None = None,
        tool_env: str | Path | None = None,
        runs_root: str | Path | None = None,
    ):
        self._claude_bin = claude_bin
        self._tool_env = Path(tool_env).absolute() if tool_env else None
        self._runs_root = workspace.real_runs_root(runs_root)
        self._lock = threading.Lock()
        self._ended: dict[str, threading.Event] = {}  # by run id, for the runs that are going on
        self._discarded: set[str] = set()

    def run(self, request: RunRequest) -> RunOutcome:
        ended = threading.Event()
        with self._lock:
            self._ended[request.run_id] = ended
        try:
            return self._run(request)
        finally:
            with self._lock:
                del self._ended[request.run_id]
            ended.set()

    def discard(self, run_id: str) -> None:
        workspace.check_plain_name(run_id)
        with self._lock:
            self._discarded.add(run_id)
            ended = self._ended.get(run_id)
        if ended:
            # Again and again, because the agent may be just about to start. `run` cleans up.
            while not ended.wait(0.1):
                claude_cli.kill_processes_in(self._runs_root / run_id)
        else:
            workspace.discard(run_id, self._runs_root)

    def _check_wanted(self, run_id: str) -> None:
        if run_id in self._discarded:
            raise Discarded

    def _run(self, request: RunRequest) -> RunOutcome:
        dest = Path(request.dest)
        dest.mkdir(parents=True, exist_ok=True)
        meta = {
            "run_id": request.run_id,
            "case": request.case_doc["id"],
            "prompt": _prompt(request.case_doc),
            "model": request.model,
            "folder": request.folder["id"],
            "folder_version": Path(request.version_dir).name,
            "left_out": workspace.left_out(request.version_dir),
            "started_at": now(),
            "argv": None,
            "exit_code": None,
            "duration_ms": None,
            "cli_version": None,
        }
        _write_meta(dest, meta)  # already now, so it is there if evalcore is killed
        try:
            outcome = self._try(request, dest, meta)
        except Exception as error:
            outcome = _infra_error(error)
        if request.run_id in self._discarded and outcome.status != "done":
            outcome = replace(outcome, status="infra_error", error=str(Discarded()))
        meta |= {"cli_version": outcome.cli_version, "status": outcome.status, "error": outcome.error}
        _write_meta(dest, meta)
        return outcome

    def _try(self, request: RunRequest, dest: Path, meta: dict) -> RunOutcome:
        timeout_s = (request.case_doc.get("run") or {}).get("timeout_s", DEFAULT_TIMEOUT_S)
        ws = self._prepare(request)
        try:
            before = workspace.snapshot(ws)
            self._check_wanted(request.run_id)
            done = claude_cli.run(
                meta["prompt"], model=request.model, cwd=ws.work, env=ws.env, args=ws.args, timeout_s=timeout_s,
                stdout_path=dest / "raw.jsonl", claude_bin=self._claude_bin,
            )  # fmt: skip
            meta |= {"argv": done.argv, "exit_code": done.exit_code, "duration_ms": done.duration_ms}
            outcome = _judge(done, dest, timeout_s)
            try:
                workspace.collect(ws, before, dest)
            except Exception as error:
                if outcome.status != "infra_error":  # without its files, a run can't be graded fairly
                    reason = f"The run's files could not be kept: {error}"
                    outcome = replace(outcome, status="infra_error", error=reason)
            return outcome
        finally:
            try:
                workspace.cleanup(ws)
            except Exception as error:  # no reason to lose the run
                meta["cleanup_error"] = str(error)

    def _prepare(self, request: RunRequest) -> workspace.Workspace:
        doc, config = request.case_doc, request.folder.get("config") or {}
        env = {name: str(value) for name, value in (config.get("env") or {}).items()}
        template = None
        if doc.get("workspace"):
            template = templates.find(
                request.folder, doc["workspace"], runs_root=self._runs_root, env=env, tool_env=self._tool_env,
                check_stop=lambda: self._check_wanted(request.run_id),
            )  # fmt: skip
        ws = workspace.prepare(
            request.run_id,
            request.version_dir,
            _plugin_name(request),
            files=request.files,
            template=template,
            mcp_servers=dict.fromkeys(config.get("tools") or {}, {}),  # filled in below: they need the folder
            env={**env, "EVALCORE_RUN": "1"},  # tells the hook for hand runs to ignore this one
            tool_env=self._tool_env,
            runs_root=self._runs_root,
        )
        try:
            log = ws.root / workspace.TOOL_LOG
            servers = faketools.build_configs(config, doc.get("tools") or {}, ws.root, log, sys.executable)
            ws.mcp_path.write_text(json.dumps(servers, indent=1))
        except BaseException:
            workspace.cleanup(ws)
            raise
        return ws


def _prompt(doc: dict) -> str:
    start = doc.get("start") or {}
    return f"/{start['name']} {doc['prompt']}" if start.get("how") == "named" else doc["prompt"]


def _plugin_name(request: RunRequest) -> str:
    """What Claude calls the folder's skills by. A stored version's own directory is named after its hash."""
    name = folders.describe(request.version_dir)["name"]
    return request.folder["id"] if name == Path(request.version_dir).name else name


def _write_meta(dest: Path, meta: dict) -> None:
    (dest / "meta.json").write_text(json.dumps(meta, indent=1))


def _infra_error(error: Exception) -> RunOutcome:
    return RunOutcome("infra_error", str(error) or type(error).__name__)


def _judge(done: RunResult, dest: Path, timeout_s: float) -> RunOutcome:
    """Whose fault a failure is. An infrastructure problem must never look like a failed test."""
    rows, _ = trace.read_rows(dest / "raw.jsonl")
    parsed = trace.parse(dest)
    outcome = RunOutcome(
        "done",
        duration_ms=done.duration_ms,
        cost_usd=parsed.cost_usd,
        tokens_in=parsed.tokens_in,
        tokens_out=parsed.tokens_out,
        cli_version=parsed.cli_version,
        final_text=parsed.final_text,
    )

    def failed(status: str, error: str, **changes) -> RunOutcome:
        return replace(outcome, status=status, error=error, **changes)

    result = done.result or {}
    started = any(row.get("type") == "system" and row.get("subtype") == "init" for row in rows)
    stderr = done.stderr_tail.strip()
    reported = str(result.get("result") or "") if result.get("is_error") else "" if started else stderr
    api_status = result.get("api_error_status") or 0

    if done.rate_limit:
        return failed("infra_error", f"Rate limit: {reported or 'no answer'}", rate_limit=done.rate_limit)
    if api_status == 401 or NO_LOGIN.search(reported):
        advice = f"Claude Code has no valid login. Start `claude` in a terminal and log in. ({reported})"
        return failed("infra_error", advice, login_required=True)
    if api_status >= 500 or SERVICE_DOWN.search(reported):
        return failed("infra_error", f"Claude could not be reached: {reported}")
    if not started:
        reason = stderr or reported or f"exit code {done.exit_code}, without a message"
        return failed("infra_error", f"claude did not start: {reason}")
    if parsed.error is None:
        return outcome
    if done.timed_out and rows[-1].get("subtype") == "api_retry":
        return failed("infra_error", f"Claude could not be reached: still retrying after {timeout_s:g} s")
    if done.timed_out:
        return failed("error", f"Timeout: the agent did not finish within {timeout_s:g} s")
    if reported:
        return failed("error", reported)
    return failed("error", f"{parsed.error} (exit code {done.exit_code}) {stderr}".strip())
