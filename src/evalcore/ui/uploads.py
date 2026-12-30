"""A folder that a person dropped into the browser: what is kept of it, and where.

It is stored under `connected/` in the data folder, and from there on it is a folder like any other. Files that may hold
keys or start something, such as `.env`, `.mcp.json` and the settings of Claude Code, are left out here too, whatever
the browser sent.
"""

import re
import secrets
import tempfile
from collections.abc import Iterable
from pathlib import Path

from evalcore import folders, sentences
from evalcore.store import Store

PLACE = "connected"
NEVER_WANTED = {"node_modules", "__pycache__", "venv"}
MADE_BY_PROGRAMS = {"dist", "build", "target"}  # at the top of a folder; further down they can be anything
ALLOWED_HIDDEN = re.compile(r"\.claude-plugin/plugin\.json|\.claude/(skills|agents|commands)(/[^/.][^/]*)+")
KEYS = re.compile(
    r".*\.(pem|key|p12|pfx|keystore)|id_(rsa|dsa|ecdsa|ed25519).*|(.*[-_.])?(credentials?|service[-_]?account)([-_.].*)?\.json"
    r"|secrets?\.(json|ya?ml|toml|txt|ini)",
    re.IGNORECASE,
)
# Where a folder with an agent starts: the part of the path before these.
SKILLS = re.compile(r"(.*?/)?(?:\.claude/)?skills/[^/]+/SKILL\.md")
AGENTS = re.compile(r"(.*?/)?(?:\.claude/)?agents/[^/]+\.md")
ONE_SKILL = re.compile(r"(.*/)?SKILL\.md")
MOST_FILES = 2_000

NOTHING_FOUND = "We found no skills in this folder. Choose the folder that has your agent’s skills in it."
TOO_MANY = f"This folder has more than {MOST_FILES:,} files. Choose only the one with your agent."
NOT_A_FOLDER = "Drop the whole folder, not single files."


class Unsure(ValueError):
    """The person has to say first whether this is meant."""


def is_wanted(path: str) -> bool:
    """Of a file, by its path in the folder that has the agent."""
    parts = path.split("/")
    if NEVER_WANTED & set(parts[:-1]) or (parts[0] in MADE_BY_PROGRAMS and len(parts) > 1) or KEYS.fullmatch(parts[-1]):
        return False
    return bool(ALLOWED_HIDDEN.fullmatch(path)) or not any(part.startswith(".") for part in parts)


def connect(store: Store, sent: dict[str, bytes]) -> tuple[dict, bool]:
    """Store what was sent, by its paths, and register it. Returns the folder and whether it is new. The same contents
    again lead to the folder that has them."""
    name, wanted, _ = _agent_in(sent)
    place = store.path(PLACE)
    place.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=place, prefix=".tmp-") as temp:
        root = _write(Path(temp), name, wanted)
        if known := _with_contents(store, folders.hash_folder(root)):
            return known, False
        home = place / secrets.token_hex(8)
        Path(temp, "folder").rename(home)
    return folders.register(store, home / name), True


def update(store: Store, folder: dict, sent: dict[str, bytes], *, is_sure: bool = False) -> bool:
    """Put what was sent in the place of the stored folder, or of the one skill that was sent. Returns whether anything
    is different. Raises Unsure if a skill would be gone afterwards."""
    if not is_uploaded(store, folder):
        raise ValueError("This folder is read from its own place on this computer, so there is nothing to send.")
    name, wanted, is_one_skill = _agent_in(sent)
    root = Path(folder["path"])
    if is_one_skill and not (root / "SKILL.md").exists():
        wanted = _with_one_skill(root, name, wanted)
    elif not is_sure and root.exists() and (gone := sorted(_skills_of(folders.files(root)) - _skills_of(wanted))):
        listed = ", ".join(f"“{sentences.readable(one)}”" for one in gone)
        verb = "isn’t" if len(gone) == 1 else "aren’t"
        raise Unsure(f"{listed} {verb} in the folder you chose. Is it the right one?")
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


def _skills_of(paths: Iterable[str]) -> set[str]:
    return {path.split("/")[-2] for path in paths if SKILLS.fullmatch(path)}


def _with_one_skill(root: Path, name: str, skill: dict[str, bytes]) -> dict[str, bytes]:
    """The files of the folder with the new ones of this skill."""
    known = folders.files(root)
    home = next((path.removesuffix("SKILL.md") for path in known if SKILLS.fullmatch(path) and path.split("/")[-2] == name), None)
    if home is None:
        raise ValueError(f"This is a single skill, “{name}”, and your folder has none with that name. Choose the whole folder.")
    others = {path: (root / path).read_bytes() for path in known if not path.startswith(home)}
    return others | {home + path: data for path, data in skill.items()}


def is_uploaded(store: Store, folder: dict) -> bool:
    return Path(folder["path"]).is_relative_to(store.path(PLACE).absolute())


def _write(temp: Path, name: str, files: dict[str, bytes]) -> Path:
    root = temp / "folder" / name
    for path, data in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "xb") as file:
            file.write(data)
        if data.startswith(b"#!"):  # browsers don't say which files are programs
            target.chmod(0o755)
    return root


def _with_contents(store: Store, digest: str) -> dict | None:
    return next((folder for folder in folders.list_all(store) if is_uploaded(store, folder)
                 and folders.current_version(store, folder["id"])["hash"] == digest), None)  # fmt: skip


# --- which part of it is the agent


def _agent_in(sent: dict[str, bytes]) -> tuple[str, dict[str, bytes], bool]:
    """The name of the folder that has the agent, its files by their paths in there, and whether it is only one skill.
    It may lie deeper in what was sent, such as in a folder with one more folder in it."""
    if not sent:
        raise ValueError("This folder is empty.")
    if len(sent) > MOST_FILES:
        raise ValueError(TOO_MANY)
    for path in sent:
        _check_path(path)
    if len({path.casefold() for path in sent}) < len(sent):
        raise ValueError("Two files in this folder have the same name.")
    start = _start_of(sorted(sent))
    files = {path[len(start) :]: data for path, data in sent.items() if path.startswith(start)}
    wanted = {path: data for path, data in files.items() if is_wanted(path)}
    parts = [part for part in start.split("/") if part]
    name = parts[-1].lstrip(".") if parts else ""
    return name or "folder", wanted, "SKILL.md" in wanted


def _check_path(path: str) -> None:
    parts = path.split("/")
    if any(part in ("", ".", "..") or "\0" in part or len(part.encode()) > 255 for part in parts) or len(path) > 900:
        raise ValueError(f"This file name can’t be used: {path[:100]}")
    if len(parts) < 2:
        raise ValueError(NOT_A_FOLDER)


def _start_of(paths: list[str]) -> str:
    """The path of the agent's folder, with a `/` at its end. Empty if the `skills` folder itself was sent."""
    for shape in (SKILLS, ONE_SKILL, AGENTS):
        starts = {(found[1] or "") for path in paths if (found := shape.fullmatch(path))}
        starts = {start for start in starts if not (NEVER_WANTED | MADE_BY_PROGRAMS) & set(start.split("/"))}
        if starts:
            fewest = min(start.count("/") for start in starts)
            nearest = sorted(start for start in starts if start.count("/") == fewest)
            if len(nearest) > 1:
                names = ", ".join(f"“{start.rstrip('/').rpartition('/')[2]}”" for start in nearest[:5])
                raise ValueError(f"There are several agents in this folder: {names}. Choose one of them.")
            return nearest[0]
    raise ValueError(NOTHING_FOUND)
