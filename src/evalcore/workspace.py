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
import stat
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from evalcore import claude_cli

BUILT_IN_TOOLS = ["Bash", "Read", "Write", "Edit", "Glob", "Grep", "Skill", "Agent"]
# macOS file flags that stop even the owner. Others must stay: without its flag, a compressed file is empty.
LOCKS = stat.UF_IMMUTABLE | stat.UF_APPEND
MANIFEST = ".claude-plugin/plugin.json"
MAX_KEPT_BYTES = 20 * 1024 * 1024
TOOL_LOG = "tool_calls.jsonl"
# What starts programs outside the sandbox: its name, its place at the top of a folder, its manifest key.
PROGRAM_STARTERS = [
    ("MCP servers", ".mcp.json", "mcpServers"),
    ("hooks", "hooks", "hooks"),
    ("language servers", ".lsp.json", "lspServers"),
    ("monitors", "monitors", "monitors"),
]


class WorkFolderLost(Exception):
    """The agent's doing, unlike any other problem with keeping the files."""

    def __init__(self):
        super().__init__("The agent removed or replaced its work folder")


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
    check_plain_name(run_id)
    check_plain_name(name)
    runs_root = real_runs_root(runs_root)
    if runs_root.is_relative_to(_shared_scratch()):
        raise ValueError(
            f"Runs can't be kept in {_shared_scratch()}, the temp folder that Claude sessions share: "
            f"what is in there is closed to every run. Choose another runs root than {runs_root}."
        )
    runs_root.mkdir(parents=True, exist_ok=True)
    root = runs_root / run_id
    root.mkdir()
    try:
        return _build(root, Path(version_dir), name, files, template, mcp_servers, env, tool_env)
    except BaseException:
        _remove(root)
        raise


def check_plain_name(name: str) -> None:
    if name in ("", "..") or Path(name).name != name:
        raise ValueError(f"Not a plain name: {name!r}")


def real_runs_root(given: str | Path | None) -> Path:
    """Real paths throughout: the sandbox compares real paths, and /var is a link on macOS."""
    return Path(given or Path(tempfile.gettempdir(), "agent-evals")).resolve()


def _build(
    root: Path,
    version_dir: Path,
    name: str,
    files: dict[str, str | Path],
    template: str | Path | None,
    mcp_servers: dict[str, dict],
    env: dict[str, str],
    tool_env: str | Path | None,
) -> Workspace:
    work, plugin, tmp, zdot = root / "work", root / "plugin" / name, root / "tmp", root / "zdot"
    tmp.mkdir()
    zdot.mkdir()

    _fill_work(work, template, files)
    _copy_plugin(version_dir, plugin)

    tool_env = Path(tool_env).resolve() if tool_env else None
    child_env = claude_cli.child_env(tmp, zdot, [str(tool_env / "bin")] if tool_env else [], env)
    _write_shell_files(zdot, {**env, "PATH": child_env["PATH"]})

    readable = [work, plugin, tmp, zdot]
    if tool_env:
        readable += [tool_env, (tool_env / "bin" / "python").resolve().parent.parent]
    settings_path, mcp_path = root / "settings.json", root / "mcp.json"
    settings = _settings(root.parent, work, plugin, tmp, readable, list(mcp_servers))
    settings_path.write_text(json.dumps(settings, indent=1))
    mcp_path.write_text(json.dumps({"mcpServers": mcp_servers}, indent=1))

    args = [
        "--settings", str(settings_path),
        "--mcp-config", str(mcp_path),
        "--plugin-dir", str(plugin),
        "--restricted", "--add-dir", str(plugin),  # confine the file tools, whatever a skill allows itself
        "--tools", ",".join(BUILT_IN_TOOLS),
        "--forward-subagent-text",
    ]  # fmt: skip
    return Workspace(root.parent, root, work, plugin, tmp, settings_path, mcp_path, child_env, args)


def _fill_work(work: Path, template: str | Path | None, files: dict[str, str | Path]) -> None:
    if template:
        _refuse_links_outside(Path(template))
        shutil.copytree(template, work)
    else:
        work.mkdir()
    for rel, source in files.items():
        if Path(source).is_symlink():
            raise ValueError(f"An input file can't be a link: {source}")
        target = (work / rel).resolve()
        if not target.is_relative_to(work):
            raise ValueError(f"Path leaves the work folder: {rel}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, target)


def _refuse_links_outside(folder: Path) -> None:
    """Copying follows links, so one that leads outside would hand the agent a private file."""
    real = folder.resolve()
    for path in folder.rglob("*"):
        if path.is_symlink() and not path.resolve().is_relative_to(real):
            raise ValueError(f"Link leaves the folder: {path.relative_to(folder)}")


def left_out(version_dir: str | Path) -> list[str]:
    """What this folder has that a run leaves out, because it starts programs outside the sandbox."""
    folder = Path(version_dir)
    manifest = _manifest(folder)
    experimental = manifest.get("experimental")
    keys = {*manifest, *(experimental if isinstance(experimental, dict) else {})}
    return [name for name, place, key in PROGRAM_STARTERS if (folder / place).exists() or key in keys]


def _manifest(folder: Path) -> dict:
    try:
        manifest = json.loads((folder / MANIFEST).read_bytes())
    except (FileNotFoundError, ValueError):
        return {}  # a broken manifest is the folder's problem, and Claude reports it
    return manifest if isinstance(manifest, dict) else {}


def _copy_plugin(version_dir: Path, plugin: Path) -> None:
    """Copy the folder without what `left_out` names."""
    _refuse_links_outside(version_dir)
    places = {place for _, place, _ in PROGRAM_STARTERS}

    def ignore(parent: str, names: list[str]) -> list[str]:
        # Lower case, because macOS also finds "Hooks" as "hooks".
        return [name for name in names if name.lower() in places] if Path(parent) == version_dir else []

    shutil.copytree(version_dir, plugin, ignore=ignore)
    manifest = _manifest(plugin)
    kept = _without_starters(manifest)
    if isinstance(kept.get("experimental"), dict):
        kept["experimental"] = _without_starters(kept["experimental"])
    if kept != manifest:
        (plugin / MANIFEST).write_text(json.dumps(kept, indent=2))


def _without_starters(manifest: dict) -> dict:
    keys = {key for _, _, key in PROGRAM_STARTERS}
    return {key: value for key, value in manifest.items() if key not in keys}


def _write_shell_files(zdot: Path, env: dict[str, str]) -> None:
    """Set the variables in every kind of shell. macOS reorders PATH in login shells, after .zshenv."""
    lines = "".join(f"export {name}={shlex.quote(value)}\n" for name, value in env.items())
    for name in (".zshenv", ".zprofile", ".zshrc"):
        (zdot / name).write_text(lines)


def _settings(
    runs_root: Path, work: Path, plugin: Path, tmp: Path, readable: list[Path], servers: list[str]
) -> dict:
    """The sandbox limits Bash; these permission rules and `--restricted` limit the file tools."""
    system_temp = Path(tempfile.gettempdir()).resolve()  # `claude_cli.ask` keeps its files there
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
                "denyRead": ["~/", str(system_temp), str(runs_root), *others],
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
            "deny": ["WebFetch", "WebSearch", f"Edit(/{plugin}/**)"],
        },
    }  # fmt: skip


def _shared_scratch() -> Path:
    """The temp folder that sandboxed Bash shares between all sessions of this user."""
    return Path(f"/tmp/claude-{os.getuid()}").resolve()


def _other_sessions_scratch() -> list[str]:
    shared = _shared_scratch()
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
    """Keep the outcome of a run in `dest`: the changed files, the whole work folder and the tool log.

    If the work folder is gone, an empty one is kept, so the run can be graded, and WorkFolderLost is raised.
    """
    dest = Path(dest)
    (dest / "after").mkdir(parents=True, exist_ok=True)
    log = ws.root / TOOL_LOG  # first, so it is kept even if storing the rest fails
    (dest / TOOL_LOG).write_bytes(log.read_bytes() if log.exists() else b"")
    claude_cli.kill_processes_in(ws.root)  # so nothing changes the files while they are read
    _make_accessible(ws.root)
    lost = ws.work.is_symlink() or not ws.work.is_dir()
    if lost:
        ws.work.unlink(missing_ok=True)
        ws.work.mkdir()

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
    if lost:
        raise WorkFolderLost


def cleanup(ws: Workspace) -> None:
    """Remove the run's folder, and nothing that isn't one."""
    if ws.root.resolve().parent != ws.runs_root:
        raise ValueError(f"Not a run folder: {ws.root}")
    claude_cli.kill_processes_in(ws.root)
    _remove(ws.root)


def discard(run_id: str, runs_root: str | Path | None = None) -> None:
    """Remove what a killed evalcore left of a run: its processes and its folder."""
    check_plain_name(run_id)
    root = real_runs_root(runs_root) / run_id
    if root.is_dir() and not root.is_symlink():
        claude_cli.kill_processes_in(root)
        _remove(root)


def _remove(root: Path) -> None:
    _make_accessible(root)
    shutil.rmtree(root)


def _make_accessible(folder: Path) -> None:
    """Undo any chmod or chflags by the agent, so its files can be read and removed."""
    _unlock(folder, 0o700)
    for parent, folders, files in os.walk(folder):  # top down, so a folder is opened before it is entered
        for name in folders:
            _unlock(Path(parent, name), 0o700)
        for name in files:
            _unlock(Path(parent, name), 0o600)


def _unlock(path: Path, mode: int) -> None:
    info = path.lstat()
    flags = getattr(info, "st_flags", 0)
    if flags & LOCKS:
        os.lchflags(path, flags & ~LOCKS)
    if not stat.S_ISLNK(info.st_mode):
        path.chmod(info.st_mode | mode)
