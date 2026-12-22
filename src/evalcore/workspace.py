"""One run's throwaway folder: what the agent gets, what it may touch, and what is kept.

    <runs_root>/<run_id>/
      work/              the agent's working folder
      plugin/<name>/     a copy of the folder version under test
      tmp/  zdot/        temporary files, shell start-up files
      settings.json      sandbox and permission rules
      mcp.json           the fake tool servers
      tool_calls.jsonl   written by the fake tools

The agent can read the four folders. The files next to them are for us only.
"""

import hashlib
import json
import os
import shlex
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from evalcore import claude_cli

BUILT_IN_TOOLS = ["Bash", "Read", "Write", "Edit", "Glob", "Grep", "Skill", "Agent"]
MAX_KEPT_BYTES = 20 * 1024 * 1024
TOOL_LOG = "tool_calls.jsonl"


@dataclass(frozen=True)
class Workspace:
    runs_root: Path
    root: Path
    work: Path
    plugin: Path
    tmp: Path
    settings_path: Path
    mcp_path: Path
    env: dict[str, str]
    args: list[str]


def prepare(
    run_id: str,
    version_dir: str | Path,
    name: str,
    *,
    files: dict[str, str | Path],
    template: str | Path | None,
    mcp_servers: dict[str, dict],
    env: dict[str, str],
    tool_env: str | Path | None,
    runs_root: str | Path | None = None,
) -> Workspace:
    """Build the folder. `files` maps paths in work/ to their sources and wins over `template`.

    `env` reaches the agent's shell. `tool_env` is a virtual environment, first on its PATH.
    """
    # Real paths throughout: the sandbox compares real paths, and /var is a link on macOS.
    runs_root = Path(runs_root or Path(tempfile.gettempdir(), "agent-evals"))
    runs_root.mkdir(parents=True, exist_ok=True)
    runs_root = runs_root.resolve()
    root = runs_root / run_id
    if root.resolve().parent != runs_root:
        raise ValueError(f"Not a run id: {run_id!r}")
    work, plugin, tmp, zdot = root / "work", root / "plugin" / name, root / "tmp", root / "zdot"
    root.mkdir()
    tmp.mkdir()
    zdot.mkdir()

    _fill_work(work, template, files)
    _copy_plugin(Path(version_dir), plugin)

    tool_env = Path(tool_env).resolve() if tool_env else None
    child_env = claude_cli.child_env(tmp, zdot, [str(tool_env / "bin")] if tool_env else [], env)
    _write_shell_files(zdot, {**env, "PATH": child_env["PATH"]})

    readable = [work, plugin, tmp, zdot]
    if tool_env:
        readable += [tool_env, (tool_env / "bin" / "python").resolve().parent.parent]
    settings_path, mcp_path = root / "settings.json", root / "mcp.json"
    settings = _settings(runs_root, work, plugin, tmp, readable, list(mcp_servers))
    settings_path.write_text(json.dumps(settings, indent=1))
    mcp_path.write_text(json.dumps({"mcpServers": mcp_servers}, indent=1))

    args = [
        "--settings", str(settings_path),
        "--mcp-config", str(mcp_path),
        "--plugin-dir", str(plugin),
        "--tools", ",".join(BUILT_IN_TOOLS),
        "--forward-subagent-text",
    ]  # fmt: skip
    return Workspace(runs_root, root, work, plugin, tmp, settings_path, mcp_path, child_env, args)


def _fill_work(work: Path, template: str | Path | None, files: dict[str, str | Path]) -> None:
    if template:
        shutil.copytree(template, work)
    else:
        work.mkdir()
    for rel, source in files.items():
        target = (work / rel).resolve()
        if not target.is_relative_to(work):
            raise ValueError(f"Path leaves the work folder: {rel}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, target)


def _copy_plugin(version_dir: Path, plugin: Path) -> None:
    """Copy the folder without its own MCP servers: a run only gets the fake ones."""
    shutil.copytree(version_dir, plugin)
    (plugin / ".mcp.json").unlink(missing_ok=True)
    manifest_path = plugin / ".claude-plugin" / "plugin.json"
    if not manifest_path.is_file():
        return
    try:
        manifest = json.loads(manifest_path.read_bytes())
    except ValueError:
        return  # a broken manifest is the folder's problem, and Claude reports it
    if isinstance(manifest, dict) and manifest.pop("mcpServers", None) is not None:
        manifest_path.write_text(json.dumps(manifest, indent=2))


def _write_shell_files(zdot: Path, env: dict[str, str]) -> None:
    """Set the variables in every kind of shell. macOS reorders PATH in login shells, after .zshenv."""
    lines = "".join(f"export {name}={shlex.quote(value)}\n" for name, value in env.items())
    for name in (".zshenv", ".zprofile", ".zshrc"):
        (zdot / name).write_text(lines)


def _settings(
    runs_root: Path, work: Path, plugin: Path, tmp: Path, readable: list[Path], servers: list[str]
) -> dict:
    """The sandbox limits Bash; the permission rules limit the file tools."""
    others = _other_sessions_scratch()
    return {
        "disableClaudeAiConnectors": True,
        "disableAllHooks": True,  # hooks run outside the sandbox, and a tested folder can bring its own
        "sandbox": {
            "enabled": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "failIfUnavailable": True,
            "network": {"allowedDomains": [], "strictAllowlist": True},
            "filesystem": {
                "denyRead": ["~/", str(runs_root), *others],
                "allowRead": [str(path) for path in readable],
                "allowWrite": [str(tmp)],
                "denyWrite": [str(plugin), *others],
            },
        },
        "permissions": {
            "defaultMode": "dontAsk",
            "blockWritesOutsideWorkingDirectories": True,
            # An absolute path starts with two slashes in a rule.
            "allow": [
                "Bash", "Skill", "Agent", *(f"mcp__{server}" for server in servers),
                f"Read(/{work}/**)", f"Edit(/{work}/**)", f"Read(/{plugin}/**)",
            ],
            "deny": ["WebFetch", "WebSearch"],
        },
    }  # fmt: skip


def _other_sessions_scratch() -> list[str]:
    """What is in the temp folder that sandboxed Bash shares between all sessions of this user."""
    shared = Path(f"/tmp/claude-{os.getuid()}").resolve()
    if not shared.is_dir():
        return []
    return sorted(str(path) for path in shared.iterdir() if not path.is_symlink())


def snapshot(ws: Workspace) -> dict[str, str]:
    """Path and SHA-256 of every file in work/. Links are left out: they may lead anywhere."""
    hashes = {}
    for path in sorted(ws.work.rglob("*")):
        if path.is_file() and not path.is_symlink():
            with open(path, "rb") as file:
                hashes[path.relative_to(ws.work).as_posix()] = hashlib.file_digest(file, "sha256").hexdigest()
    return hashes


def collect(ws: Workspace, before: dict[str, str], dest: str | Path) -> None:
    """Keep the outcome of a run in `dest`: the changed files, the whole work folder and the tool log."""
    dest = Path(dest)
    (dest / "after").mkdir(parents=True, exist_ok=True)
    _make_accessible(ws.work)

    skipped = []
    for rel, digest in snapshot(ws).items():
        if before.get(rel) == digest:
            continue
        source, target = ws.work / rel, dest / "after" / rel
        size = source.stat().st_size
        if size > MAX_KEPT_BYTES:
            skipped.append({"path": rel, "bytes": size})
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    (dest / "before.json").write_text(json.dumps(before, indent=1))
    (dest / "skipped.json").write_text(json.dumps(skipped, indent=1))

    with tarfile.open(dest / "workspace.tar", "w") as archive:
        archive.add(ws.work, arcname=".")  # links are stored as links

    log = ws.root / TOOL_LOG
    (dest / TOOL_LOG).write_bytes(log.read_bytes() if log.exists() else b"")


def cleanup(ws: Workspace) -> None:
    """Remove the run's folder, and nothing that isn't one."""
    if ws.root.resolve().parent != ws.runs_root:
        raise ValueError(f"Not a run folder: {ws.root}")
    _make_accessible(ws.root)
    shutil.rmtree(ws.root)


def _make_accessible(folder: Path) -> None:
    """Undo any chmod by the agent, so its files can be read and removed."""
    for parent, folders, files in os.walk(folder):  # top down, so a folder is opened before it is entered
        for name, mode in [*((name, 0o700) for name in folders), *((name, 0o600) for name in files)]:
            path = Path(parent, name)
            if not path.is_symlink():
                path.chmod(path.stat().st_mode | mode)
