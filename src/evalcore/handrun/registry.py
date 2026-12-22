"""The list of registered folders that the hook reads, because it can't open the database."""

import hashlib
import json
from pathlib import Path

from evalcore import folders
from evalcore.handrun import write_atomic
from evalcore.store import Store


def write(store: Store) -> Path:
    path = store.path("registry.json")
    with store.transaction():  # so that two writers can't leave the older list
        entries = [_entry(store, folder) for folder in folders.list_all(store)]
        write_atomic(path, json.dumps(entries, indent=1).encode())
    return path


def _entry(store: Store, folder: dict) -> dict:
    """Names come from the current version. Hashes come from all, because an installed copy may be older."""
    current = folders.describe(store.path("versions", folders.current_version(store, folder["id"])["hash"]))
    hashes: dict[str, list[str]] = {}
    for version in store.all("SELECT DISTINCT hash FROM folder_versions WHERE folder_id = ?", (folder["id"],)):
        root = store.path("versions", version["hash"])
        for skill in folders.describe(root)["skills"]:
            digest = hashlib.sha256(folders.read_file(root, skill["path"])).hexdigest()
            known = hashes.setdefault(skill["name"], [])
            if digest not in known:
                known.append(digest)
    return {
        "folder_id": folder["id"],
        "path": folder["path"],
        "plugin_name": current["name"] if current["layout"] == "plugin" else None,
        "skills": [skill["name"] for skill in current["skills"]],
        "agents": [agent["name"] for agent in current["agents"]],
        "skill_hashes": hashes,
    }
