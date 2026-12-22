"""The folder that tests are drafted for, and how the model is shown it."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from evalcore import documents, folders
from evalcore.calls import same_name
from evalcore.drafting.answers import DraftingError
from evalcore.grader.render import how_many_fit, shrink
from evalcore.grader.tags import block, cut_block, label, safe, wrap
from evalcore.store import Store

DRAFTED = "drafted"  # the source of tests that the model wrote from the folder's text
READ_TIMEOUT_S = 20  # for one workbook or PDF
FILES_ROOM = 300_000  # characters of all files together
FILE_LIMIT = 100_000
MIN_SHOWN = 500
NAMES_LIMIT = 20_000  # of the files that don't fit
INSTRUCTIONS = re.compile(r"(.*/)?SKILL\.md|(\.claude/)?(agents|commands)/.*\.md")


@dataclass(frozen=True)
class Folder:
    id: str
    config: dict
    version_id: int
    root: Path  # the stored copy of the current version
    plugin: str | None
    skills: list[str]
    agents: list[str]

    @property
    def catalogue(self) -> dict:
        return self.config.get("tools") or {}

    def names_used(self, used: list[str]) -> list[str]:
        """Which of the folder's skills and agents are among the used ones. `office:pdf` isn't our `pdf`."""
        return [name for name in [*self.skills, *self.agents] if any(self.is_same(name, other) for other in used)]

    def unknown(self, asked: list) -> list:
        """The names that no skill or agent of the folder has."""
        return [name for name in asked if not (isinstance(name, str) and self.names_used([name]))]

    def is_same(self, name: str, used: str) -> bool:
        return same_name(f"{self.plugin}:{name}" if self.plugin else name, used)

    def skill_rule(self, names: list[str] | None = None) -> dict:
        """The criterion that every test must have."""
        return {
            "id": "used",
            "text": "The folder's skill or agent was used",
            "kind": "rule",
            "rule": {"type": "skill_used", "any_of": names or [*self.skills, *self.agents]},
        }


def read_folder(store: Store, folder_id: str) -> Folder:
    row = folders.get(store, folder_id)
    if row is None:
        raise ValueError(f"No folder with the id {folder_id!r}")
    version = folders.current_version(store, folder_id)
    root = store.path("versions", version["hash"])
    if not root.is_dir():
        raise DraftingError(f"The stored copy of version {version['number']} is gone")
    about = folders.describe(root)
    skills, agents = ([item["name"] for item in about[kind]] for kind in ("skills", "agents"))
    if not skills and not agents:
        raise DraftingError("The folder has no skill and no agent, so there is nothing to test")
    plugin = about["name"] if about["layout"] == "plugin" else None
    return Folder(folder_id, row["config"], version["id"], root, plugin, skills, agents)


# --- As text for the prompt


def show_files(root: Path) -> str:
    """Every file, or as much as there is room for. What says how to work comes first and gets the room it needs."""
    names = folders.files(root)
    first = [name for name in names if INSTRUCTIONS.fullmatch(name)]
    rest = [name for name in names if name not in first]
    texts, dropped = fit(root, first, FILES_ROOM, FILES_ROOM)
    more, dropped_too = fit(root, rest, FILE_LIMIT, FILES_ROOM - sum(map(len, texts)))
    texts += more
    if dropped := dropped + dropped_too:
        texts.append(cut_block("left_out", "\n".join(map(label, dropped)), NAMES_LIMIT, files=len(dropped)))
    return wrap("files", "\n".join(texts))


def fit(root: Path, names: list[str], limit: int, room: int) -> tuple[list[str], list[str]]:
    """The files' blocks, the long ones cut, and the names of those without any room."""
    texts = shrink([file_renderer(root, name) for name in names], limit, room, MIN_SHOWN)
    count = how_many_fit(texts, room)
    return texts[:count], names[count:]


def file_renderer(root: Path, name: str) -> Callable[[int], str]:
    """Gives the file's block with at most so many characters of its text."""
    if folders.is_hidden(name):
        return lambda limit: wrap("file", "", path=name, status="hidden, so only its name is shown")
    document = documents.read(root / name, READ_TIMEOUT_S)
    if document is None:
        return lambda limit: wrap("file", "", path=name, status="it can't be read as text")
    return partial(cut_block, "file", document.text, path=name)


def show_stages(folder: Folder) -> str:
    stages = folder.config.get("stages") or []
    lines = [f"- `{stage['id']}`: {stage.get('title') or stage['id']}" for stage in stages]
    return safe("\n".join(lines)) or "None. Leave `stage` out."


def show_tools(folder: Folder) -> str:
    if not folder.catalogue:
        return "None. Leave `tools` empty, and don't write a test that needs a connected system."
    return block("input", json.dumps(folder.catalogue, indent=1, ensure_ascii=False))


def seen_by_name(store: Store, drafts: list[dict]) -> list[str]:
    """The files whose contents the model didn't see when it wrote these drafts."""
    version_ids = {case["source_ref"] for case in drafts if case["source"] == DRAFTED}
    rows = [store.one("SELECT hash FROM folder_versions WHERE id = ?", (version_id,)) for version_id in version_ids]
    roots = [store.path("versions", row["hash"]) for row in rows if row]
    return sorted({name for root in roots if root.is_dir() for name in folders.files(root) if folders.is_hidden(name)})
