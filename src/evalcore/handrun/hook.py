"""Claude Code runs this file after each turn of your own sessions and when a session ends.

If the session used a skill or agent of a registered folder, it copies the session to <data>/inbox/<session id>/.
Any other session leaves no trace. It never disturbs a session: it prints nothing and always succeeds, and a
failure becomes one line in <data>/handrun_errors.log.

It runs as `/usr/bin/python3 -I hook.py --data <dir>`, which is Python 3.9 without evalcore, so it stands alone.
"""

import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import sys
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from itertools import islice
from pathlib import Path

EVENTS = ("Stop", "SubagentStop", "SessionEnd")
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
# Transcripts also hold account ids and copies of whole requests, so only these rows are stored.
KEPT_ROWS = {
    "user", "assistant", "agent-setting", "cost-state", "summary", "ai-title", "custom-title",
    "system:task_notification", "attachment:queued_command", "attachment:file",
}  # fmt: skip
KEPT_AGENT_FIELDS = ("agentType", "toolUseId", "description")
WRITING_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
# Compared with the end of the path, in lower case. `*` also matches `/`.
CREDENTIAL_FILES = (
    ".env", ".env.*", "*.env", ".envrc", "*.pem", "*.key", "*.p12", "*.pfx",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "credentials", "credentials.*", ".credentials*",
    ".git-credentials", ".netrc", ".npmrc", ".pypirc", ".claude.json", ".claude/settings*.json",
    ".ssh/*", ".aws/*", ".kube/*", ".gnupg/*",
)  # fmt: skip
SKILL_BODY = "Base directory for this skill:"
COMMAND = re.compile(r"<command-name>/?(.*?)</command-name>")
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
JUNK = {".git", ".DS_Store", "__pycache__"}  # as in folders.py
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_FILES_BYTES = 50 * 1024 * 1024  # all files of a session together
ABANDONED_S = 10 * 60  # after that, a temporary folder is from a hook that was killed
# A larger folder isn't hashed, because the session waits for this script.
MAX_FOLDER_FILES = 5000
MAX_FOLDER_BYTES = 100 * 1024 * 1024


def main():
    if os.environ.get("EVALCORE_RUN"):
        return  # a test run or a grader call, not one of your sessions
    data = None
    try:
        data = Path(sys.argv[sys.argv.index("--data") + 1])
        os.umask(0o077)  # transcripts are private
        for number in STOP_SIGNALS:
            signal.signal(number, stop)
        event = json.loads(sys.stdin.buffer.read())
        if event["hook_event_name"] in EVENTS:
            record(data, event)
    except BaseException as error:  # also when it is told to stop
        log_failure(data, error)


def stop(*_):
    """Claude Code's timeout, Ctrl-C or a closed terminal: end through every `finally`."""
    ignore_stop_signals()
    raise SystemExit


def ignore_stop_signals():
    for number in STOP_SIGNALS:
        signal.signal(number, signal.SIG_IGN)


def log_failure(data, error):
    """One line that doesn't say which session it was: it may have nothing to do with a registered folder."""
    try:
        line, trace = 0, error.__traceback__
        while trace:
            if trace.tb_frame.f_code.co_filename == __file__:
                line = trace.tb_lineno
            trace = trace.tb_next
        reason = getattr(error, "strerror", None) or ""  # without the path
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017 (Python 3.9)
        with open(data / "handrun_errors.log", "a") as log:
            log.write(f"{now} {type(error).__name__} in line {line} of hook.py {reason}".strip() + "\n")
    except BaseException:
        pass  # nowhere left to report it


def record(data, event):
    registry = json.loads((data / "registry.json").read_bytes())
    transcript = Path(event["transcript_path"])
    started = time.time_ns()
    content = transcript.read_bytes()
    dropped, left_out = Counter(), []
    logs = {"raw.jsonl": read_log(content, dropped)}
    abouts = {}  # what is known about each subagent
    for path in sorted((transcript.with_suffix("") / "subagents").glob("agent-*.jsonl")):
        agent_content, problem = read_file(path)
        if problem:
            left_out.append({"path": str(path), "reason": problem})
            continue
        logs[f"subagents/{path.name}"] = read_log(agent_content, dropped)
        about = read_json(path.with_suffix(".meta.json"))
        abouts[f"subagents/{path.stem}.meta.json"] = {key: about[key] for key in KEPT_AGENT_FIELDS if key in about}

    uses, written = [], []
    for rows, _ in logs.values():
        read_session(rows, uses, written)
    folders = match_folders(registry, uses)
    if not folders:
        return
    if not SAFE_ID.fullmatch(event["session_id"]):
        raise ValueError("The session id can't be used as a file name")

    rows = logs["raw.jsonl"][0]
    times = [row["timestamp"] for row in rows if row.get("timestamp")]
    meta = {
        "session_id": event["session_id"],
        "progress": [len(content), started],  # the event with the higher one is the newer one
        # Where the session started. The event has the current folder, which the agent may have changed.
        "cwd": next((row["cwd"] for row in rows if row.get("cwd")), event.get("cwd")),
        "started_at": times[0] if times else None,
        "ended_at": times[-1] if times else None,
        "folders": folders,
        "dropped_rows": dropped,
        "left_out": left_out,
    }
    inbox = data / "inbox"
    inbox.mkdir(exist_ok=True)
    work = inbox / f".tmp-{uuid.uuid4().hex}"
    try:
        for name, (_, lines) in logs.items():
            write(work / "new" / name, b"".join(line + b"\n" for line in lines))
        for name, about in abouts.items():
            write(work / "new" / name, json.dumps(about).encode())
        left_out += copy_files(written, meta["cwd"], work / "new" / "after")
        with locked(inbox):
            put_in_inbox(inbox, work, meta)
    finally:
        ignore_stop_signals()
        shutil.rmtree(work, ignore_errors=True)


# --- the inbox (ingest.py uses these too) ----------------------------------


@contextmanager
def locked(inbox):
    """Hooks and ingest change the inbox one at a time. They hold the lock only to rename, never to copy."""
    folder = os.open(inbox, os.O_RDONLY)
    try:
        fcntl.flock(folder, fcntl.LOCK_EX)
        yield
    finally:
        os.close(folder)  # also unlocks


def put_in_inbox(inbox, work, meta):
    """Makes work/new the session's entry, unless a newer event was faster."""
    clean_up(inbox)
    entry = inbox / meta["session_id"]
    before = read_json(entry / "meta.json")
    if progress_of(before) > progress_of(meta):
        return
    keep_versions(meta, before)
    write(work / "new" / "meta.json", json.dumps(meta, indent=1).encode())
    ignore_stop_signals()  # from here on, stopping would lose the entry
    if os.path.lexists(entry):
        entry.rename(work / "old-entry")
    (work / "new").rename(entry)


def clean_up(inbox):
    """Removes what killed hooks left. An entry that one had just moved away goes back, unless there is a newer one."""
    for work in inbox.glob(".tmp-*"):
        try:
            age = time.time() - work.stat().st_mtime
        except FileNotFoundError:
            continue  # its hook is done
        if age < ABANDONED_S:
            continue
        for old in work.glob("old-*"):
            id = read_json(old / "meta.json").get("session_id")
            if id and not os.path.lexists(inbox / id):
                old.rename(inbox / id)
        shutil.rmtree(work, ignore_errors=True)


def progress_of(meta):
    return meta.get("progress") or [0, 0]


def keep_versions(meta, before):
    """Sets which versions the session used. `before` is the description from an earlier event.

    The hook sees only the folder as it is now, which is right for a use since the last event. For an earlier use,
    what an earlier event saw counts.
    """
    earlier = {folder["folder_id"]: folder["version_at_use"] for folder in before.get("folders", [])}
    for folder in meta["folders"]:
        at_use = {**folder["version_at_use"], **earlier.get(folder["folder_id"], {})}
        hashes = [at_use[number] for number in sorted(at_use, key=int)]
        folder["version_at_use"] = at_use
        folder["version_hash"] = hashes[-1]
        folder["versions_used"] = list(dict.fromkeys(digest for digest in hashes if digest))


# --- reading the session ---------------------------------------------------


def read_log(content, dropped):
    """The rows to keep, and their lines. Counts the others in `dropped`."""
    rows, lines = [], []
    for line in content.split(b"\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        kind = kind_of(row) if isinstance(row, dict) else "unreadable"
        if kind not in KEPT_ROWS:
            dropped[kind] += 1
            continue
        if row.pop("rendered", None) is not None:  # an attachment's copy of what was sent to the model
            line = json.dumps(row).encode()
        rows.append(row)
        lines.append(line)
    return rows, lines


def kind_of(row):
    kind = row.get("type")
    if kind == "system":
        return f"system:{row.get('subtype') or 'unknown'}"
    if kind == "attachment":
        attachment = row.get("attachment")
        return f"attachment:{(attachment.get('type') if isinstance(attachment, dict) else None) or 'unknown'}"
    return kind if isinstance(kind, str) else "unknown"


def read_session(rows, uses, written):
    """Adds to `uses` what the session really used, as (kind, name, base directory), and to `written` its files.

    A name in someone's text is not use. Proof is a tool call that worked, or the instructions that Claude Code
    adds when a skill starts.
    """
    calls, skills = {}, {}
    command = None  # the slash command typed just before
    for number, row in enumerate(rows):
        if row["type"] == "agent-setting":  # `claude --agent <name>`
            uses.append(("agents", row.get("agentSetting"), None))
        elif row["type"] == "assistant":
            command = None
            calls.update((block.get("id"), block) for block in blocks_of(row) if block.get("type") == "tool_use")
        elif row["type"] == "user":
            for block in blocks_of(row):
                if block.get("type") == "text":
                    text = block.get("text") or ""
                    if not row.get("isMeta"):
                        typed = COMMAND.search(text)
                        command = typed and typed[1]
                    elif text.startswith(SKILL_BODY):
                        base = text.split("\n", 1)[0][len(SKILL_BODY) :].strip()
                        call = row.get("sourceToolUseID")
                        name = input_of(calls.get(call)).get("skill") or command or os.path.basename(base)
                        skills[call or number] = ("skills", name, base)
                elif block.get("type") == "tool_result" and not block.get("is_error"):
                    id = block.get("tool_use_id")
                    tool, given = calls.get(id, {}).get("name"), input_of(calls.get(id))
                    if tool == "Skill":
                        skills[id] = ("skills", given.get("skill"), None)  # its instructions follow
                    elif tool in ("Agent", "Task"):
                        uses.append(("agents", given.get("subagent_type"), None))
                    elif tool in WRITING_TOOLS:
                        path = given.get("file_path") or given.get("notebook_path")
                        if path:
                            written.append(path)
    uses += skills.values()


def blocks_of(row):
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [block for block in content or [] if isinstance(block, dict)]


def input_of(call):
    given = (call or {}).get("input")
    return given if isinstance(given, dict) else {}


# --- which folders it used -------------------------------------------------


def match_folders(registry, uses):
    """The registered folders that were used. Not `certain`: another folder fits just as well."""
    matches = [(find_folders(registry, *use), use[2]) for use in uses]
    certain = {fitting[0]["folder_id"] for fitting, _ in matches if len(fitting) == 1}
    found, uses_of = {}, Counter()
    for fitting, base in matches:
        # If the rest of the session shows which of them it was, it was that one here too.
        for entry in [e for e in fitting if e["folder_id"] in certain] or fitting:
            id = entry["folder_id"]
            uses_of[id] += 1
            folder = found.setdefault(id, {"folder_id": id, "certain": id in certain, "base_dirs": []})
            if base and base not in folder["base_dirs"]:
                folder["base_dirs"].append(base)
    for entry in registry:
        folder = found.get(entry["folder_id"])
        if folder:
            root = find_root(entry, folder)
            folder["root"] = str(root) if root else None
            # The version now, by the number of the last use. keep_versions() adds those of earlier uses.
            folder["version_at_use"] = {str(uses_of[entry["folder_id"]]): hash_folder(root) if root else None}
    return sorted(found.values(), key=lambda folder: not folder["certain"])


def find_folders(registry, kind, name, base):
    """The best evidence decides: the skill's place, then its contents, then the plugin's name."""
    plugin, _, short = str(name or "").rpartition(":")
    if base:
        roots = possible_roots(base)
        by_place = [entry for entry in registry if Path(entry["path"]).resolve() in roots]
        if by_place:
            return by_place
        digest = hash_file(Path(base, "SKILL.md"))
        by_content = [entry for entry in registry if any(digest in known for known in entry["skill_hashes"].values())]
        if by_content:
            return [entry for entry in by_content if plugin and entry["plugin_name"] == plugin] or by_content
        # `/gl-recon` is short for `/gl-reconciler:gl-recon`. The files around the skill still say whose it is.
        plugin = plugin or next(filter(None, map(plugin_name, roots)), None)
    return [entry for entry in registry if plugin and entry["plugin_name"] == plugin and short in entry[kind]]


def possible_roots(base):
    """The folders that this skill can be part of: itself, x of x/skills/<skill>, x of x/.claude/skills/<skill>."""
    skill = Path(base).resolve()
    roots = [skill]
    if skill.parent.name == "skills":
        roots.append(skill.parents[1])
        if skill.parents[1].name == ".claude":
            roots.append(skill.parents[2])
    return roots


def hash_file(path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def find_root(entry, folder):
    """The copy of the registered folder that was used, or None if that is unclear."""
    roots = {root_of(entry, base) for base in folder["base_dirs"]} if folder["certain"] else set()
    return roots.pop() if len(roots) == 1 else None


def root_of(entry, base):
    """The whole folder around a skill, or None if the skill was installed by itself."""
    roots, registered = possible_roots(base), Path(entry["path"]).resolve()
    if registered in roots:
        return registered
    if entry["plugin_name"]:
        return next((root for root in roots if plugin_name(root) == entry["plugin_name"]), None)
    return roots[0] if (registered / "SKILL.md").is_file() else None


def plugin_name(root):
    return read_json(root / ".claude-plugin" / "plugin.json").get("name")


def hash_folder(root):
    """The same hash as folders.hash_folder, or None if the folder is too large or can't be read."""
    try:
        paths = list(islice(walk(root, [root]), MAX_FOLDER_FILES + 1))
        if len(paths) > MAX_FOLDER_FILES or sum(path.stat().st_size for path in paths) > MAX_FOLDER_BYTES:
            return None
        total = hashlib.sha256()
        for rel, path in sorted((path.relative_to(root).as_posix(), path) for path in paths):
            executable = bool(path.stat().st_mode & stat.S_IXUSR)
            total.update(os.fsencode(rel) + b"\0" + hashlib.sha256(path.read_bytes()).digest() + bytes([executable]))
        return total.hexdigest()
    except OSError:
        return None


def walk(directory, parents):
    """As in folders.py: no junk, no links that leave the folder. `parents` are the real paths down to here."""
    root = parents[0]
    for path in directory.iterdir():
        if path.is_symlink() and not path.exists():
            continue
        real = path.resolve()
        if path.name in JUNK or not real.is_relative_to(root) or JUNK & set(real.relative_to(root).parts):
            continue
        mode = real.stat().st_mode
        if stat.S_ISREG(mode):
            yield path
        elif stat.S_ISDIR(mode) and real not in parents:
            yield from walk(path, [*parents, real])


# --- files -----------------------------------------------------------------


def copy_files(paths, cwd, target):
    """Copies what the session wrote, as it is now. Returns what was left out and why."""
    project = os.path.realpath(cwd)
    left_out, room = [], MAX_FILES_BYTES
    for path in dict.fromkeys(os.path.normpath(os.path.join(cwd, path)) for path in paths):
        folder, name = os.path.split(path)
        real = os.path.join(os.path.realpath(folder), name)
        if holds_credentials(path) or holds_credentials(real):
            content, problem = None, "credentials"
        else:
            content, problem = read_file(path, min(MAX_FILE_BYTES, room))
        if problem:
            left_out.append({"path": path, "reason": problem})
            continue
        room -= len(content)
        inside = real.startswith(project + os.sep)
        write(target / (os.path.relpath(real, project) if inside else "_outside" + real), content)
    return left_out


def holds_credentials(path):
    return any(fnmatchcase(path.lower(), f"*/{pattern}") for pattern in CREDENTIAL_FILES)


def read_file(path, limit=None):
    """(contents, None), or (None, the reason why not). Doesn't follow a link or wait for a pipe."""
    try:
        file = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(file)
            if not stat.S_ISREG(info.st_mode):
                return None, "not_a_file"
            if limit is not None and info.st_size > limit:
                return None, "too_large"
            with open(file, "rb", closefd=False) as opened:
                return opened.read(), None
        finally:
            os.close(file)
    except OSError as error:
        reasons = {errno.ENOENT: "missing", errno.ENOTDIR: "missing", errno.ELOOP: "link"}
        return None, reasons.get(error.errno, "unreadable")


def read_json(path):
    """An object from a file, or an empty one if the file is missing or damaged."""
    try:
        found = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


if __name__ == "__main__":
    main()
