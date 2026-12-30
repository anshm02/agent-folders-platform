"""A folder that a person dropped into the browser: what is kept of it, and where.

It is stored under `connected/` in the data folder, and from there on it is a folder like any other. Files that may hold
keys or start something, such as `.env`, `.mcp.json` and the settings of Claude Code, are left out here too, whatever
the browser sent.
"""

import re
import secrets
import tempfile
from pathlib import Path

from evalcore import folders
from evalcore.store import Store

PLACE = "connected"
NOT_WANTED = {"node_modules", "__pycache__", "venv", "dist", "build", "target"}
ALLOWED_HIDDEN = re.compile(r"\.claude-plugin/plugin\.json|\.claude/(skills|agents|commands)/.+")
# Where a folder with an agent starts: the part of the path before these.
SKILLS = re.compile(r"(.*?/)?(?:\.claude/)?skills/[^/]+/SKILL\.md")
AGENTS = re.compile(r"(.*?/)?(?:\.claude/)?agents/[^/]+\.md")
ONE_SKILL = re.compile(r"(.*/)?SKILL\.md")
MOST_FILES = 2_000

NOTHING_FOUND = "We found no skills in this folder. Choose the folder that has your agent’s skills in it."
NOT_A_FOLDER = "Drop the whole folder, not single files."


def is_wanted(path: str) -> bool:
    """Of a file, by its path in the folder that has the agent."""
    parts = path.split("/")
    if any(part in NOT_WANTED for part in parts[:-1]):
        return False
    return bool(ALLOWED_HIDDEN.fullmatch(path)) or not any(part.startswith(".") for part in parts)


def connect(store: Store, sent: dict[str, bytes]) -> tuple[dict, bool]:
    """Store what was sent, by its paths, and register it. Returns the folder and whether it is new. The same contents
    again lead to the folder that has them."""
    name, wanted = _agent_in(sent)
    place = store.path(PLACE)
    place.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=place, prefix=".tmp-") as temp:
        root = _write(Path(temp), name, wanted)
        if known := _with_contents(store, folders.hash_folder(root)):
            return known, False
        home = place / secrets.token_hex(8)
        Path(temp, "folder").rename(home)
    return folders.register(store, home / name), True


def update(store: Store, folder: dict, sent: dict[str, bytes]) -> bool:
    """Put what was sent in the place of the stored folder. Returns whether anything is different."""
    if not is_uploaded(store, folder):
        raise ValueError("This folder is read from its own place on this computer, so there is nothing to send.")
    _, wanted = _agent_in(sent)
    root = Path(folder["path"])
    with tempfile.TemporaryDirectory(dir=store.path(PLACE), prefix=".tmp-") as temp:
        new = _write(Path(temp), root.name, wanted)
        old = Path(temp, "old")
        if root.exists():
            root.rename(old)
        root.parent.mkdir(exist_ok=True)
        try:
            new.rename(root)
        except OSError:
            if old.exists():
                old.rename(root)
            raise
    return folders.scan(store, folder["id"]) is not None


def is_uploaded(store: Store, folder: dict) -> bool:
    return Path(folder["path"]).is_relative_to(store.path(PLACE).absolute())


def _write(temp: Path, name: str, files: dict[str, bytes]) -> Path:
    root = temp / "folder" / name
    for path, data in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "xb") as file:
            file.write(data)
    return root


def _with_contents(store: Store, digest: str) -> dict | None:
    return next((folder for folder in folders.list_all(store) if is_uploaded(store, folder)
                 and folders.current_version(store, folder["id"])["hash"] == digest), None)  # fmt: skip


# --- which part of it is the agent


def _agent_in(sent: dict[str, bytes]) -> tuple[str, dict[str, bytes]]:
    """The name of the folder that has the agent, and its files by their paths in there. It may lie deeper in what was
    sent, such as in a folder with one more folder in it."""
    if not sent:
        raise ValueError("This folder is empty.")
    if len(sent) > MOST_FILES:
        raise ValueError(f"This folder has more than {MOST_FILES:,} files. Choose only the one with your agent.")
    for path in sent:
        _check_path(path)
    if len({path.casefold() for path in sent}) < len(sent):
        raise ValueError("Two files in this folder have the same name.")
    start = _start_of(sorted(sent))
    files = {path[len(start) :]: data for path, data in sent.items() if path.startswith(start)}
    wanted = {path: data for path, data in files.items() if is_wanted(path)}
    parts = [part for part in start.split("/") if part]
    name = parts[-1].lstrip(".") if parts else ""
    return name or "folder", wanted


def _check_path(path: str) -> None:
    parts = path.split("/")
    if any(part in ("", ".", "..") or "\0" in part or len(part.encode()) > 255 for part in parts) or len(path) > 900:
        raise ValueError(f"This file name can’t be used: {path[:100]}")
    if len(parts) < 2:
        raise ValueError(NOT_A_FOLDER)


def _start_of(paths: list[str]) -> str:
    """The path of the agent's folder, with a `/` at its end. Empty if the `skills` folder itself was sent."""
    usual = [path for path in paths if not any(part in NOT_WANTED for part in path.split("/"))]
    for shape in (SKILLS, ONE_SKILL, AGENTS):
        starts = {(found[1] or "") for path in usual if (found := shape.fullmatch(path))}
        if starts:
            fewest = min(start.count("/") for start in starts)
            nearest = sorted(start for start in starts if start.count("/") == fewest)
            if len(nearest) > 1:
                names = ", ".join(f"“{start.rstrip('/').rpartition('/')[2]}”" for start in nearest[:5])
                raise ValueError(f"There are several agents in this folder: {names}. Choose one of them.")
            return nearest[0]
    raise ValueError(NOTHING_FOUND)
