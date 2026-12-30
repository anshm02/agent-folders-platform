"""Registered folders and their versions.

A version is an exact copy of the folder, stored under the hash of its contents.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path

import yaml

from evalcore.store import Store, now

SHARED_BY_CLAUDE = {"skills", "agents", "plugins"}  # the parts of ~/.claude that a person may want to test
JUNK = {".git", ".DS_Store", "__pycache__"}
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SKILL_PATH = re.compile(r"(\.claude/)?skills/[^/]+/SKILL\.md")
AGENT_PATH = re.compile(r"(\.claude/)?agents/[^/]+\.md")
FRONTMATTER = re.compile(r"\A---[ \t]*\n(.*?)^---[ \t]*$", re.DOTALL | re.MULTILINE)
INSTRUCTIONS_IN_CLAUDE = re.compile(r"\.claude/((skills|agents|commands)/.*\.md)")
COMMA_OUTSIDE_PARENTHESES = re.compile(r",(?![^()]*\))")


# --- Reading a folder on disk


def files(root: str | Path) -> list[str]:
    """Sorted relative paths, without junk or links that leave the folder.

    Links to files and directories inside the folder count as the real thing. An unreadable
    directory raises, so a folder is never recorded with parts missing.
    """
    root = Path(root)
    return sorted(path.relative_to(root).as_posix() for path in _walk(root, [root.resolve()]))


def _walk(directory: Path, parents: list[Path]) -> Iterator[Path]:
    """`parents` holds the real paths from the root down to this directory."""
    root = parents[0]
    for path in directory.iterdir():
        if path.is_symlink() and not path.exists():
            continue  # broken link
        real = path.resolve()
        if path.name in JUNK or not real.is_relative_to(root) or JUNK & set(real.relative_to(root).parts):
            continue
        mode = real.stat().st_mode
        if stat.S_ISREG(mode):
            yield path
        elif stat.S_ISDIR(mode) and real not in parents:  # a link to a parent would loop forever
            yield from _walk(path, [*parents, real])


def read_file(root: str | Path, rel: str) -> bytes:
    """One file's bytes. Refuses paths and links that leave the folder."""
    path = Path(root, rel).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError(f"Path leaves the folder: {rel}")
    return path.read_bytes()


def is_hidden(name: str) -> bool:
    """Hidden files may hold keys, so they are shown by name only. The instructions in .claude aren't hidden."""
    known = INSTRUCTIONS_IN_CLAUDE.fullmatch(name)
    return any(part.startswith(".") for part in (known[1] if known else name).split("/"))


def hash_folder(root: str | Path) -> str:
    """Identifies the folder's file names, contents and execute bits, wherever it is stored."""
    total = hashlib.sha256()
    for rel, digest in _digests(root).items():
        total.update(os.fsencode(rel) + b"\0" + digest)
    return total.hexdigest()


def _digests(root: str | Path) -> dict[str, bytes]:
    return {rel: _digest(root, rel) for rel in files(root)}


def _digest(root: str | Path, rel: str) -> bytes:
    executable = bool(Path(root, rel).stat().st_mode & stat.S_IXUSR)
    return hashlib.sha256(read_file(root, rel)).digest() + bytes([executable])


def describe(root: str | Path) -> dict:
    """What kind of folder this is, and the skills and agents in it."""
    root = Path(root).absolute()
    paths = files(root)
    if ".claude-plugin/plugin.json" in paths:
        layout, about = "plugin", _read_manifest(root)
    elif "SKILL.md" in paths:
        layout, about = "skill", _frontmatter(root, "SKILL.md")
    else:
        layout, about = "workspace", {}

    if layout == "skill":
        # Anything else in a bare skill, such as agents/*.md, is only reference material.
        skill_paths, agent_paths = ["SKILL.md"], []
    else:
        skill_paths = [rel for rel in paths if SKILL_PATH.fullmatch(rel)]
        agent_paths = [rel for rel in paths if AGENT_PATH.fullmatch(rel)]
    return {
        "layout": layout,
        "name": str(about.get("name") or root.name),
        "description": str(about.get("description") or ""),
        "skills": [_describe_skill(root, rel) for rel in skill_paths],
        "agents": [_describe_agent(root, rel) for rel in agent_paths],
    }


def _describe_skill(root: Path, rel: str) -> dict:
    meta = _frontmatter(root, rel)
    return {
        "name": str(meta.get("name") or (root / rel).parent.name),
        "description": str(meta.get("description") or ""),
        "path": rel,
    }


def _describe_agent(root: Path, rel: str) -> dict:
    meta = _frontmatter(root, rel)
    tools = meta.get("tools")  # None: the agent has every tool
    if isinstance(tools, str):
        tools = [tool.strip() for tool in COMMA_OUTSIDE_PARENTHESES.split(tools) if tool.strip()]
    return {
        "name": str(meta.get("name") or Path(rel).stem),
        "description": str(meta.get("description") or ""),
        "tools": tools,
        "path": rel,
    }


def _read_manifest(root: Path) -> dict:
    try:
        manifest = json.loads(read_file(root, ".claude-plugin/plugin.json"))
    except ValueError:  # not JSON, or not UTF-8
        return {}
    return manifest if isinstance(manifest, dict) else {}


def _frontmatter(root: Path, rel: str) -> dict:
    return split_front_matter(read_file(root, rel).decode("utf-8-sig", errors="replace"))[0]


def split_front_matter(text: str) -> tuple[dict, str]:
    """The YAML block at the top of a file, and the text without it. Real folders have broken ones, so this never
    fails. A block with nothing usable in it stays in the text."""
    text = text.replace("\r\n", "\n")
    match = FRONTMATTER.match(text)
    if not match:
        return {}, text
    try:
        meta = yaml.safe_load(match[1])
    except (yaml.YAMLError, ValueError, RecursionError):
        meta = None
    if not isinstance(meta, dict):
        pairs = (line.split(":", 1) for line in match[1].splitlines() if re.match(r"[\w-]+:", line))
        meta = {key: value.strip().strip("\"'") for key, value in pairs}
    return meta, text[match.end() :] if meta else text


# --- Places that are never copied


class PrivatePlace(ValueError):
    """The message says what is in the folder."""


def check_place(source: Path, data: Path) -> None:
    """Raise PrivatePlace if the folder must not be copied. Every version is a full copy.

    Each copy needs this check, because a link may lead somewhere else by now. `data` is evalcore's own folder.
    """
    real = source.resolve()
    for inside, what in ((Path.home(), "your whole home folder"), (data, "evalcore's own data")):
        if is_inside(inside.resolve(), real):
            raise PrivatePlace(f"{source} contains {what}. Name only the folder of the skill or agent.")
    if _is_private_to_claude(real):
        raise PrivatePlace(
            f"{source} has files of Claude Code itself, such as your login or your sessions. "
            "From its folder, add only a single skill, agent folder or plugin."
        )


def _is_private_to_claude(real: Path) -> bool:
    """Whether this real path is ~/.claude, contains it, or is in it but not in its skills, agents or plugins."""
    claude = (Path.home() / ".claude").resolve()
    if is_inside(claude, real):
        return True
    if not is_inside(real, claude):
        return False
    parts = next(real.relative_to(parent).parts for parent in real.parents if parent.samefile(claude))
    return len(parts) < 2 or parts[0].casefold() not in SHARED_BY_CLAUDE


def is_inside(path: Path, root: Path) -> bool:
    """By identity and not by name, because most Macs ignore letter case. `path` has its links resolved."""
    return any(_is_same(parent, root) for parent in (path, *path.parents))


def _is_same(path: Path, other: Path) -> bool:
    return path.exists() and other.exists() and path.samefile(other)


# --- Registered folders


def load_config(sample_dir: str | Path) -> dict:
    """The folder setup in folder.yaml, or {} without one."""
    path = Path(sample_dir, "folder.yaml")
    return (yaml.safe_load(path.read_text("utf-8")) or {}) if path.is_file() else {}


def register(
    store: Store,
    path: str | Path,
    *,
    folder_id: str | None = None,
    title: str | None = None,
    config: dict | None = None,
) -> dict:
    """Add a folder and record its first version.

    A path that is already registered keeps its id; a new title or config replaces the old one.
    """
    source = absolute(path)
    if not source.is_dir():
        raise ValueError(f"Not a folder: {source}")
    if folder_id is not None and not SAFE_ID.fullmatch(folder_id):
        raise ValueError(f"Use only letters, digits, '.', '_' and '-' in a folder id: {folder_id!r}")

    config_json = None if config is None else json.dumps(config)
    with store.transaction():
        existing = find(store, source)
        if existing:
            folder_id = existing["id"]
            store.execute(
                "UPDATE folders SET name = coalesce(?, name), config_json = coalesce(?, config_json) WHERE id = ?",
                (title, config_json, folder_id),
            )
        else:
            about = describe(source)
            if folder_id is None:
                folder_id = _free_id(store, about["name"])
            elif get(store, folder_id):
                raise ValueError(f"Another folder already has the id {folder_id!r}")
            store.execute(
                "INSERT INTO folders (id, name, path, description, layout, config_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    folder_id,
                    title or about["name"],
                    str(source),
                    about["description"],
                    about["layout"],
                    config_json,
                    now(),
                ),
            )
        scan(store, folder_id)
        return get(store, folder_id)


def absolute(path: str | Path) -> Path:
    """The path under which a folder is registered."""
    return Path(os.path.abspath(Path(path).expanduser()))


def change_config(store: Store, folder_id: str, **parts) -> None:
    """Set these parts of the folder's setup, such as its tools."""
    with store.transaction():
        config = {**get(store, folder_id)["config"], **parts}
        store.execute("UPDATE folders SET config_json = ? WHERE id = ?", (json.dumps(config), folder_id))


def _free_id(store: Store, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "folder"
    candidate, n = base, 2
    while get(store, candidate):
        candidate, n = f"{base}-{n}", n + 1
    return candidate


def get(store: Store, folder_id: str) -> dict | None:
    row = store.one("SELECT * FROM folders WHERE id = ?", (folder_id,))
    return _with_config(row) if row else None


def find(store: Store, path: str | Path) -> dict | None:
    """The folder that is registered from this path, also if it is typed in another letter case or through a link."""
    source, known = absolute(path), list_all(store)
    same = [folder for folder in known if folder["path"] == str(source)]
    same += [folder for folder in known if _is_same(Path(folder["path"]), source)]
    return next(iter(same), None)


def list_all(store: Store) -> list[dict]:
    return [_with_config(row) for row in store.all("SELECT * FROM folders ORDER BY name, id")]


def _with_config(row: dict) -> dict:
    row["config"] = json.loads(row.pop("config_json") or "{}")
    return row


def scan(store: Store, folder_id: str) -> dict | None:
    """Record a new version if the folder changed. Returns it, or None. Raises PrivatePlace."""
    folder = get(store, folder_id)
    if folder is None:
        raise ValueError(f"No folder with the id {folder_id!r}")
    source = Path(folder["path"])
    if not source.is_dir():
        return None  # moved or deleted: the versions we have still work
    check_place(source, store.dir)

    with store.transaction():
        current = current_version(store, folder_id)
        if current and current["hash"] == hash_folder(source):
            return None
        return _add_version(store, folder_id, _snapshot(store, source))


def look_for_changes(store: Store, folder_id: str) -> dict | None:
    """What `scan` finds. Raises ValueError if the folder can't be read, which `scan` takes for no change."""
    path = get(store, folder_id)["path"]
    if not Path(path).is_dir():
        raise ValueError(f"The folder can't be found any more. It was at {path}.")
    try:
        return scan(store, folder_id)
    except OSError as error:
        raise ValueError(f"The folder can't be read: {error.strerror}.") from error


def current_version(store: Store, folder_id: str) -> dict | None:
    """The registered folder's own newest version. Installed copies that a session used don't count."""
    return store.one(
        "SELECT * FROM folder_versions WHERE folder_id = ? AND NOT from_copy ORDER BY number DESC LIMIT 1",
        (folder_id,),
    )


def versions(store: Store, folder_id: str) -> list[dict]:
    """The newest first, also the copies that a session used."""
    return store.all("SELECT * FROM folder_versions WHERE folder_id = ? ORDER BY number DESC", (folder_id,))


def version_id(store: Store, folder_id: str, digest: str) -> int | None:
    """The newest version with these contents."""
    row = store.one("SELECT max(id) AS id FROM folder_versions WHERE folder_id = ? AND hash = ?", (folder_id, digest))
    return row["id"]


def add_copy(store: Store, folder_id: str, path: str | Path, digest: str) -> int | None:
    """Record the copy of the folder at `path` as a version.

    None if its contents aren't `digest` any more, or if they must not be copied.
    """
    source = Path(path)
    try:
        check_place(source, store.dir)
        if not source.is_dir() or hash_folder(source) != digest:
            return None
        if source == Path(get(store, folder_id)["path"]).resolve():  # no copy: the folder itself was edited
            scan(store, folder_id)
            return version_id(store, folder_id, digest)
        with store.transaction():
            if _snapshot(store, source) != digest:
                return None
            return _add_version(store, folder_id, digest, from_copy=True)["id"]
    except (PermissionError, PrivatePlace):
        return None


def _add_version(store: Store, folder_id: str, digest: str, *, from_copy: bool = False) -> dict:
    from evalcore.handrun import registry  # here, because it needs this module

    current = current_version(store, folder_id)
    changed = changed_files(store, current["hash"], digest) if current else []
    number = store.one("SELECT max(number) AS last FROM folder_versions WHERE folder_id = ?", (folder_id,))["last"]
    cursor = store.execute(
        "INSERT INTO folder_versions (folder_id, number, hash, created_at, files_changed, from_copy) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (folder_id, (number or 0) + 1, digest, now(), json.dumps(changed), from_copy),
    )
    registry.write(store)
    return store.one("SELECT * FROM folder_versions WHERE id = ?", (cursor.lastrowid,))


def _snapshot(store: Store, source: Path) -> str:
    """Copy the folder to versions/<hash>/ and return the hash.

    The copy gets its final name last, so a crash never leaves half a snapshot. The hash is taken
    from the copy, so it's right even if the folder is edited meanwhile.
    """
    versions = store.path("versions")
    versions.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=versions, prefix=".tmp-") as temp:
        copy = Path(temp, "copy")
        copy.mkdir()
        for rel in files(source):
            (copy / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / rel, copy / rel)
        digest = hash_folder(copy)
        snapshot = versions / digest
        if not snapshot.exists():
            copy.rename(snapshot)
        elif hash_folder(snapshot) != digest:
            raise RuntimeError(f"The stored version was altered: {snapshot}")
    return digest


def changed_files(store: Store, old_hash: str, new_hash: str) -> list[str]:
    old, new = (_digests(store.path("versions", digest)) for digest in (old_hash, new_hash))
    return sorted(rel for rel in old.keys() | new.keys() if old.get(rel) != new.get(rel))
