"""Builds hand-run sessions the way Claude Code records them, and keeps every test away from the real ~/.claude.

Three layers protect it: HOME is a temporary folder, child processes run in a sandbox that denies the real
folder, and code in the test's own process gets an error when it opens anything there. A last check compares
the real settings file's time and size, never its contents.
"""

import fcntl
import json
import os
import pwd
import re
import resource
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sample_folder import load, write

import evalcore
from evalcore import folders

HOOK = Path(evalcore.__file__).parent / "handrun" / "hook.py"
RECORDED = Path(__file__).parents[1] / "fixtures" / "recordings" / "transcript"
RECORDED_CWD = "/work/scratch/hand2/w"
RECORDED_PLUGIN = "/work/scratch/repos/fin/plugins/agent-plugins/gl-reconciler"
RECORDED_ID = "ce9fe0e8-0aaa-4da4-89f2-0b8a26e3d14c"
EVENTS = ("Stop", "SubagentStop", "SessionEnd")
LOG = "handrun_errors.log"

# --- the real ~/.claude is out of bounds -----------------------------------

REAL_CLAUDE = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".claude"  # not $HOME, which tests change
OUT_OF_BOUNDS = sorted({str(REAL_CLAUDE), os.path.realpath(REAL_CLAUDE)})
SEALED = [
    "/usr/bin/sandbox-exec", "-p",
    "(version 1)(allow default)" + "".join(f"(deny file* (subpath {json.dumps(p)}))" for p in OUT_OF_BOUNDS),
]  # fmt: skip
FILE_EVENTS = ("open", "os.", "shutil.")
guarding = False


def refuse_real_claude(event, args):
    if guarding and event.startswith(FILE_EVENTS):
        for arg in args:
            if isinstance(arg, (str, bytes, os.PathLike)):
                path = os.path.abspath(os.fsdecode(arg))
                if any(path == p or path.startswith(p + "/") for p in OUT_OF_BOUNDS):
                    raise PermissionError(f"a test touched the real ~/.claude ({event})")


sys.addaudithook(refuse_real_claude)


def fingerprint(path):
    try:
        found = os.stat(path)
    except FileNotFoundError:
        return None
    return found.st_mtime_ns, found.st_size


@pytest.fixture(autouse=True)
def away_from_real_claude(tmp_path, monkeypatch):
    global guarding
    before = fingerprint(REAL_CLAUDE / "settings.json")
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("EVALCORE_RUN", "EVALCORE_DATA", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    guarding = True
    yield
    guarding = False
    assert fingerprint(REAL_CLAUDE / "settings.json") == before, "the real ~/.claude/settings.json changed"


# --- processes -------------------------------------------------------------


def child_env(home, **extra):
    scratch = Path(home).parent / "scratch-tmp"
    scratch.mkdir(exist_ok=True)
    return {
        "HOME": str(home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": str(scratch),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(Path(evalcore.__file__).parents[1]), **extra,
    }  # fmt: skip


def system_python():
    """The program that /usr/bin/python3 starts. That one goes through xcrun, which may first write a cache of any size."""
    command = ["/usr/bin/python3", "-I", "-c", "import sys; print(sys.executable)"]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


def at_most(file_bytes):
    """For preexec_fn: a write that makes a file larger fails, as on a full disk."""
    return lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (file_bytes, file_bytes))


def checkout(folder):
    """A copy of the package. The tests may run in a folder under .worktrees/, where install refuses to work."""
    if not folder.exists():
        source = Path(evalcore.__file__).parent
        shutil.copytree(source, folder / "evalcore", ignore=shutil.ignore_patterns("__pycache__"))
    return folder


def cli(home, *args, env=None, cwd=None, path=None):
    """`evalcore <args>` as the installed command runs it, from the copy of the package in `path`."""
    load("evalcore.cli")
    extra = {**(env or {}), "PYTHONPATH": str(path or checkout(Path(home).parent / "checkout"))}
    code = "import sys; from evalcore.cli import main; sys.exit(main())"
    command = [*SEALED, sys.executable, "-c", code, *map(str, args)]
    return subprocess.run(
        command, env=child_env(home, **extra), cwd=cwd or home, capture_output=True, text=True, timeout=60
    )


def tree(root, ignore=()):
    """Every path below `root` with its contents."""
    found = {}
    for path in sorted(Path(root).rglob("*")):
        rel = path.relative_to(root).as_posix()
        if any(rel == skip or rel.startswith(skip + "/") for skip in ignore):
            continue
        if path.is_symlink():
            found[rel] = ("link", os.readlink(path))
        elif path.is_file():
            found[rel] = ("file", path.read_bytes())
        else:
            found[rel] = ("other", None)
    return found


def killed_hook(inbox, moved_away, minutes, name=".tmp-killed"):
    """What a killed hook leaves: a half-written new entry and, if it got that far, the old one in `old-0`."""
    work = inbox / name
    write(work / "new" / "raw.jsonl", '{"type": "user", "mess')
    if moved_away:
        moved_away.rename(work / "old-0")
    then = time.time() - minutes * 60
    for path in [*work.rglob("*"), work]:
        os.utime(path, (then, then))
    return work


@contextmanager
def lock_held(inbox):
    """The lock that hooks and ingest take before they change the inbox."""
    inbox.mkdir(exist_ok=True)
    folder = os.open(inbox, os.O_RDONLY)
    try:
        fcntl.flock(folder, fcntl.LOCK_EX)
        yield
    finally:
        os.close(folder)


def rows_of(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


# --- folders ---------------------------------------------------------------


def skill_text(name="gl-recon", body="Match first, then classify each break."):
    return f"---\nname: {name}\ndescription: Reconcile the ledger.\n---\n{body}\n"


def make_plugin(path, name="gl-reconciler", skills=("gl-recon",), agents=("gl-reconciler",), body="Match first."):
    write(path / ".claude-plugin" / "plugin.json", json.dumps({"name": name, "version": "0.1.0"}))
    for skill in skills:
        write(path / "skills" / skill / "SKILL.md", skill_text(skill, body))
    for agent in agents:
        write(path / "agents" / f"{agent}.md", f"---\nname: {agent}\ndescription: Reconciles.\n---\nPull balances.\n")
    return path


def make_skill(path, name="gl-recon", body="Match first."):
    write(path / "SKILL.md", skill_text(name, body))
    write(path / "references" / "rules.md", "Tolerance: 0.50\n")
    return path


# --- sessions --------------------------------------------------------------


def stamp(time):
    return time.strftime("%Y-%m-%dT%H:%M:%S.") + f"{time.microsecond // 1000:03}Z"


def a_moment_later():
    """Rows have whole milliseconds, files have finer times. What was written before this is clearly older."""
    time.sleep(0.003)


def moved_to_now(rows):
    """Recorded rows (as text) with their times moved, so that the first is just after now."""
    times = re.compile(r'(?<="timestamp": ")[^"]+')
    move = datetime.now(UTC) + timedelta(seconds=1) - datetime.fromisoformat(times.search(rows)[0])
    return times.sub(lambda found: stamp(datetime.fromisoformat(found[0]) + move), rows)


class Session:
    """One transcript. Each method adds the rows that Claude Code writes for that event."""

    def __init__(self, hand, id, cwd):
        self.hand, self.id, self.cwd = hand, id, Path(cwd)
        self.rows, self.agents = [], {}
        self.count = 0
        self.attribution = {}  # after a slash command, the agent's rows name the skill
        self.transcript = hand.home / ".claude" / "projects" / "-project" / f"{re.sub('[^a-z0-9-]', '_', id)}_.jsonl"

    def row(self, type, /, **fields):
        self.count += 1
        row = {
            "type": type, "isSidechain": False, "uuid": f"u{self.count}", "sessionId": self.id, "cwd": str(self.cwd),
            "version": "2.1.355", "timestamp": stamp(datetime.now(UTC)), **fields,
        }  # fmt: skip
        self.rows.append(row)
        return self

    def user(self, content, **fields):
        return self.row("user", message={"role": "user", "content": content}, **fields)

    def say(self, text):
        return self.assistant({"type": "text", "text": text})

    def assistant(self, block):
        usage = {"input_tokens": 10, "output_tokens": 5}
        message = {
            "id": f"msg_{self.count}", "role": "assistant", "model": "claude-haiku-5-5", "content": [block],
            "usage": usage,
        }  # fmt: skip
        return self.row("assistant", message=message, **self.attribution)

    def call(self, tool, /, output="ok", is_error=False, **given):
        id = f"toolu_{self.count}"
        self.assistant({"type": "tool_use", "id": id, "name": tool, "input": given})
        self.last_call = id
        return self.user([{"type": "tool_result", "tool_use_id": id, "content": output, "is_error": is_error}])

    def loaded(self, base, body="Match first.", **fields):
        """The row with a skill's instructions, which follows the call or the slash command."""
        text = f"Base directory for this skill: {base}\n\n{body}"
        return self.user([{"type": "text", "text": text}], isMeta=True, turnCompanion=True, **fields)

    def skill(self, name, base):
        a_moment_later()
        self.call("Skill", output=f"Launching skill: {name}", skill=name)
        return self.loaded(base, sourceToolUseID=self.last_call)

    def slash(self, name, base, args="Reconcile November"):
        a_moment_later()
        self.user(
            f"<command-message>{name}</command-message>\n<command-name>/{name}</command-name>\n"
            f"<command-args>{args}</command-args>"
        )
        plugin, _, skill = name.rpartition(":")
        self.attribution = {"attributionSkill": skill, **({"attributionPlugin": plugin} if plugin else {})}
        return self.loaded(base)

    def started_as(self, agent):
        """`claude --agent <agent>`."""
        self.rows.append({"type": "agent-setting", "agentSetting": agent})
        return self

    def agent(self, type, inside=None, id="a1"):
        """`inside` adds the subagent's own rows to the session it is given."""
        a_moment_later()
        self.call("Agent", output="Done", subagent_type=type, description="Hand over", prompt="Go")
        sub = Session(self.hand, self.id, self.cwd)
        sub.count = self.count + 100
        sub.user("Go")
        if inside:
            inside(sub)
        sub.say("Done")
        for row in sub.rows:
            row |= {"isSidechain": True, "agentId": id}
        self.agents[id] = ({"agentType": type, "toolUseId": self.last_call}, sub.rows)
        return self

    def write(self, path, content="Two breaks.\n", tool="Write"):
        """Really writes the file. A relative path is taken from the session's folder."""
        target = Path(os.path.normpath(self.cwd / path))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode())
        return self.wrote(path if str(path).startswith("..") else self.cwd / path, tool)

    def wrote(self, path, tool="Write"):
        """Only the record of a write."""
        key = "notebook_path" if tool == "NotebookEdit" else "file_path"
        return self.call(tool, output="File created successfully", **{key: str(path)}, content="...")

    def cost(self, usd=0.25):
        self.rows.append({"type": "cost-state", "sessionId": self.id, "totalCostUSD": usd, "totalDuration": 9000})
        return self

    def save(self):
        write(self.transcript, "".join(json.dumps(row) + "\n" for row in self.rows))
        subagents = self.transcript.with_suffix("") / "subagents"
        for id, (meta, rows) in self.agents.items():
            write(subagents / f"agent-{id}.jsonl", "".join(json.dumps(row) + "\n" for row in rows))
            write(subagents / f"agent-{id}.meta.json", json.dumps(meta))
        return self


class Hand:
    """A machine with a temporary home, a project, a data folder and one registered plugin."""

    def __init__(self, tmp_path, store):
        self.registry = load("evalcore.handrun.registry")
        self.tmp, self.store, self.data = tmp_path, store, store.dir
        self.home = tmp_path / "home"
        self.project = tmp_path / "project"
        self.project.mkdir()
        self.inbox = self.data / "inbox"
        self.folder = make_plugin(tmp_path / "repos" / "gl-reconciler")
        self.skill_dir = self.folder / "skills" / "gl-recon"
        self.register(self.folder, "gl-reconciler")

    def register(self, path, folder_id):
        folder = folders.register(self.store, path, folder_id=folder_id, title=f"The {folder_id} folder")
        self.registry.write(self.store)
        return folder

    def session(self, id="5b0c7d7e-1111-4222-8333-944455556666", cwd=None):
        return Session(self, id, cwd or self.project)

    def used(self, **where):
        """A session that used the registered folder."""
        return self.session(**where).user("Reconcile November.").skill("gl-reconciler:gl-recon", self.skill_dir)

    def recorded(self, base=None):
        """The session recorded with the real Claude Code, moved to this machine's project folder."""
        transcript = self.home / ".claude" / "projects" / "-project" / f"{RECORDED_ID}.jsonl"
        text = (RECORDED / "raw.jsonl").read_text().replace(RECORDED_PLUGIN, str(base or self.folder))
        write(transcript, moved_to_now(text.replace(RECORDED_CWD, str(self.project))))
        shutil.copytree(RECORDED / "subagents", transcript.with_suffix("") / "subagents", dirs_exist_ok=True)
        write(self.project / "notes" / "answer.md", "The first workflow step is **Pull balances**.\n")
        return self.event(RECORDED_ID, transcript)

    def event(self, session_id, transcript, name="Stop", cwd=None):
        return {
            "session_id": session_id, "transcript_path": str(transcript), "cwd": str(cwd or self.project),
            "permission_mode": "default", "hook_event_name": name, "stop_hook_active": False,
        }  # fmt: skip

    def event_of(self, session, name="Stop"):
        return self.event(session.id, session.transcript, name, session.cwd)

    def command(self, data=None, python="/usr/bin/python3"):
        return [*SEALED, python, "-I", str(HOOK), "--data", str(data or self.data)]

    def run_hook(self, stdin, data=None, env=None, limit=None, timeout=30):
        """The hook as a real process. It must always succeed in silence."""
        if not isinstance(stdin, (str, bytes)):
            stdin = json.dumps(stdin)
        python = system_python() if limit else "/usr/bin/python3"  # the limit is for the hook only
        done = subprocess.run(
            self.command(data, python), input=stdin.encode() if isinstance(stdin, str) else stdin, capture_output=True,
            env=child_env(self.home, **(env or {})), cwd=self.project, timeout=timeout,
            preexec_fn=at_most(limit) if limit else None,
        )  # fmt: skip
        result = (done.returncode, done.stdout, done.stderr)
        assert result == (0, b"", b""), f"the hook's exit code, stdout and stderr: {result}"

    def start_hook(self, session, data=None):
        """The hook in the background."""
        stdin = write(self.tmp / "event.json", json.dumps(self.event_of(session)))
        with open(stdin) as opened:
            return subprocess.Popen(
                self.command(data), stdin=opened, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env=child_env(self.home),
            )  # fmt: skip

    def fire(self, session, name="Stop", **options):
        session.save()
        self.run_hook(self.event_of(session, name), **options)
        return self.inbox / session.id

    def errors(self):
        log = self.data / LOG
        return log.read_text().splitlines() if log.exists() else []

    def meta(self, entry):
        assert entry.is_dir(), f"nothing was stored; the hook's log says: {self.errors()}"
        return json.loads((entry / "meta.json").read_text())

    def matched(self, entry):
        return {folder["folder_id"]: folder["certain"] for folder in self.meta(entry)["folders"]}


@pytest.fixture
def hand(tmp_path, store):
    return Hand(tmp_path, store)
