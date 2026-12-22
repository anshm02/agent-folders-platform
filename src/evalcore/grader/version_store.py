"""Grader versions: one folder each, with `config.json` and the prompts. The file `current` names the one in use."""

import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

SHIPPED = Path(__file__).parent / "versions"


class GraderError(Exception):
    """The grader can't give a verdict. The message says why."""


@dataclass(frozen=True)
class Version:
    id: str
    folder: Path
    config: dict  # model, effort, limits, note, parent, created_at

    def prompt(self, name: str, **blocks: str) -> str:
        """A prompt with its {placeholders} filled in. Each block must have its place in it."""
        template = (self.folder / f"{name}.md").read_text(encoding="utf-8")
        missing = [block for block in blocks if f"{{{block}}}" not in template]
        if missing:
            raise GraderError(f"{name}.md of grader version {self.id} has no place for: {', '.join(missing)}")
        # In one pass, so that a placeholder inside a run's text stays text.
        return re.sub(r"\{(\w+)\}", lambda found: blocks.get(found[1], found[0]), template)


def root() -> Path:
    return Path(os.environ.get("EVALCORE_GRADER_VERSIONS") or SHIPPED)


def load(id: str | None = None) -> Version:
    """The given version, or the current one."""
    id = id or current()
    if id not in ids():
        raise GraderError(f"There is no grader version {id!r}")
    folder = root() / id
    return Version(id, folder, json.loads((folder / "config.json").read_text(encoding="utf-8")))


def ids() -> list[str]:
    """The oldest first. A folder without a config is not a version."""
    return [f"v{number}" for number in taken_numbers() if (root() / f"v{number}" / "config.json").is_file()]


def taken_numbers() -> list[int]:
    return sorted(int(path.name[1:]) for path in root().iterdir() if re.fullmatch(r"v[1-9]\d*", path.name))


def versions() -> list[dict]:
    configs = {id: load(id).config for id in ids()}
    return [
        {"id": id, **{key: c[key] for key in ("parent", "note", "created_at", "model")}} for id, c in configs.items()
    ]


def current() -> str:
    return (root() / "current").read_text(encoding="utf-8").strip()


def set_current(id: str) -> None:
    (root() / "current").write_text(f"{load(id).id}\n", encoding="utf-8")


def new_version(parent: str, note: str) -> str:
    """A copy of `parent` to edit. It doesn't become the current version."""
    source = load(parent)
    id = f"v{taken_numbers()[-1] + 1}"
    folder = root() / id
    shutil.copytree(source.folder, folder)  # refuses a folder that exists
    config = {**source.config, "parent": parent, "note": note, "created_at": datetime.now(UTC).isoformat()}
    (folder / "config.json").write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return id
