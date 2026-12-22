"""Grader versions: one folder each, with `config.json` and the prompts. The file `current` names the one in use."""

import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

PACKAGE = Path(__file__).parents[1]
SHIPPED = Path(__file__).parent / "versions"
SHARED_CODE = ("asking", "bundle", "claude_cli", "documents", "matching", "measures", "trace")  # decide a grade too
PROMPTS = {  # each prompt and the blocks it must have a place for
    "grade_system": (),
    "grade": ("task", "expected_result", "run", "criterion", "instructions"),
    "repair": ("rejected_quotes",),
    "summary_system": (),
    "summary": ("task", "expected_result", "run", "failed_checks"),
}
LIMITS = ("step_chars", "file_chars", "total_chars")
LISTED = ("parent", "note", "created_at", "model")


class GraderError(Exception):
    """The grader can't give a verdict. The message says why."""


@dataclass(frozen=True)
class Version:
    id: str
    files: dict[str, bytes]
    config: dict  # model, effort, limits, note, parent, created_at
    fingerprint: str  # changes with any file of the version and with the grading code

    def prompt(self, name: str, **blocks: str) -> str:
        """A prompt with its {placeholders} filled in, in one pass, so that one inside a run's text stays text."""
        template = self.files[f"{name}.md"].decode()
        return re.sub(r"\{(\w+)\}", lambda found: blocks.get(found[1], found[0]), template)


# --- Reading


def root() -> Path:
    return Path(os.environ.get("EVALCORE_GRADER_VERSIONS") or SHIPPED)


def load(id: str | None = None) -> Version:
    """The given version, or the current one. A damaged version is refused."""
    id = id or current()
    if id not in ids():
        raise GraderError(f"There is no grader version {id!r}")
    try:
        files = read_files(root() / id)
    except OSError as error:
        raise GraderError(f"Grader version {id} can't be read: {error.strerror}") from error
    if problem := problem_with(files):
        raise GraderError(f"Grader version {id} is damaged: {problem}")
    return Version(id, files, json.loads(files["config.json"]), fingerprint_of(files))


def ids() -> list[str]:
    """The oldest first."""
    numbers = (path.name[1:] for path in root().glob("v*") if re.fullmatch(r"v[1-9]\d*", path.name))
    return [f"v{number}" for number in sorted(map(int, numbers))]


def read_files(folder: Path) -> dict[str, bytes]:
    """By name. Hidden files, such as macOS's .DS_Store, are not part of a version."""
    paths = {path.relative_to(folder): path for path in folder.rglob("*") if path.is_file()}
    return {
        name.as_posix(): path.read_bytes()
        for name, path in paths.items()
        if not any(part.startswith(".") for part in name.parts)
    }


def problem_with(files: dict[str, bytes]) -> str | None:
    """Why these files can't be used as a version, or None."""
    try:
        texts = {name: files[name].decode() for name in ("config.json", *(f"{prompt}.md" for prompt in PROMPTS))}
        config = json.loads(texts["config.json"])
    except KeyError as missing:
        return f"{missing.args[0]} is missing"
    except ValueError:
        return "config.json is not valid JSON, or a file is not text"
    if not isinstance(config, dict):
        return "config.json holds no settings"
    for key in ("model", "created_at"):
        if not isinstance(config.get(key), str) or not config[key].strip():
            return f"config.json has no {key}"
    limits = config.get("limits")
    if not isinstance(limits, dict) or not all(type(limits.get(key)) is int and limits[key] > 0 for key in LIMITS):
        return f"config.json needs a whole number for each limit: {', '.join(LIMITS)}"
    for prompt, blocks in PROMPTS.items():
        text = texts[f"{prompt}.md"]
        if not text.strip():
            return f"{prompt}.md is empty"
        if missing := [block for block in blocks if f"{{{block}}}" not in text]:
            return f"{prompt}.md has no place for {', '.join(missing)}"
    return None


def fingerprint_of(files: dict[str, bytes]) -> str:
    """The same wherever the package is installed: it holds names inside the package, never full paths."""
    return digest({**{f"version/{name}": data for name, data in files.items()}, **CODE})


def digest(files: dict[str, bytes]) -> str:
    contents = [[name, hashlib.sha256(data).hexdigest()] for name, data in sorted(files.items())]
    return hashlib.sha256(json.dumps(contents).encode()).hexdigest()


# Read once, at the start: that is the code this process runs, even if a file is edited later.
CODE = {
    path.relative_to(PACKAGE).as_posix(): path.read_bytes()
    for path in (*(PACKAGE / "grader").glob("*.py"), *(PACKAGE / f"{name}.py" for name in SHARED_CODE))
}


def versions() -> list[dict]:
    """The oldest first. A damaged version has a `problem` and None for what is unknown."""
    rows = []
    for id in ids():
        try:
            version = load(id)
        except GraderError as error:
            rows.append({"id": id, **dict.fromkeys(LISTED), "fingerprint": None, "problem": str(error)})
        else:
            listed = {key: version.config.get(key) for key in LISTED}
            rows.append({"id": id, **listed, "fingerprint": version.fingerprint})
    return rows


def usable_versions() -> list[dict]:
    """Those that aren't damaged, the oldest first."""
    return [version for version in versions() if "problem" not in version]


# --- Changing


def current() -> str:
    try:
        return (root() / "current").read_text(encoding="utf-8").strip()
    except (OSError, ValueError) as error:
        raise GraderError("No grader version is set as the current one") from error


def set_current(id: str) -> None:
    """In one step: whoever reads it meanwhile gets the old or the new version, never half a name."""
    draft = root() / f".current-{os.getpid()}"
    draft.write_text(f"{load(id).id}\n", encoding="utf-8")
    draft.replace(root() / "current")


def new_version(parent: str, note: str) -> str:
    """A copy of `parent` to edit. It doesn't become the current version."""
    source = load(parent)
    config = {**source.config, "parent": parent, "note": note, "created_at": datetime.now(UTC).isoformat()}
    text = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    # Built under another name first, so that nobody ever sees half a version.
    draft = Path(tempfile.mkdtemp(prefix=".new-", dir=root()))
    try:
        for name, data in {**source.files, "config.json": text.encode()}.items():
            (draft / name).parent.mkdir(parents=True, exist_ok=True)
            (draft / name).write_bytes(data)
        draft.chmod(0o755)
        return publish(draft)
    finally:
        shutil.rmtree(draft, ignore_errors=True)


def publish(draft: Path) -> str:
    """Give it the next free number, also when another process takes that number first."""
    while True:
        id = f"v{int(ids()[-1][1:]) + 1}"
        try:
            draft.rename(root() / id)
            return id
        except OSError:
            if not (root() / id).exists():
                raise
