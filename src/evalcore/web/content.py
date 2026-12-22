"""How a file, or the difference of two, is shown."""

import difflib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import yaml
from markupsafe import Markup

from evalcore import documents, folders
from evalcore.web import markdown

MAX_BYTES = 200_000  # of one file
MAX_COMPARED_LINES = 4000
NOT_TEXT = (".pdf", *documents.WORKBOOKS)


@dataclass
class Content:
    name: str
    kind: str  # text | markdown | hidden | binary | missing | unreadable
    text: str = ""
    html: Markup | None = None
    front_matter: list[tuple[str, str]] = field(default_factory=list)
    is_cut: bool = False


def show(name: str, path: Path, link_to: Callable[[str], str | None] = markdown.no_link) -> Content:
    """`name` decides what may be shown, so it is the whole path in the folder."""
    if folders.is_hidden(name):
        return Content(name, "hidden")
    try:
        text, is_cut = _read(path)
    except PermissionError:
        return Content(name, "unreadable")
    if text is None:
        return Content(name, "binary")
    if not is_markdown(name):
        return Content(name, "text", text, is_cut=is_cut)
    about, body = folders.split_front_matter(text)
    rows = [(str(key), _value(value)) for key, value in about.items()]
    html = markdown.to_html(body, link_to)
    return Content(name, "markdown", html=html, front_matter=rows, is_cut=is_cut)


def is_markdown(name: str) -> bool:
    return name.lower().endswith((".md", ".markdown"))


def _read(path: Path) -> tuple[str | None, bool]:
    """The text, None if it is none, and whether the rest was left away. Starts no program, unlike `documents.read`."""
    if path.suffix.lower() in NOT_TEXT:
        return None, False
    with open(path, "rb") as file:
        data = file.read(MAX_BYTES + 1)
    is_cut = len(data) > MAX_BYTES
    if is_cut:
        data = data[: data.rfind(b"\n") + 1 or MAX_BYTES]
    return documents.decode(data), is_cut


def _value(value) -> str:
    if isinstance(value, list) and not any(isinstance(one, (list, dict)) for one in value):
        return ", ".join(map(str, value))
    return as_yaml(value) if isinstance(value, (list, dict)) else str("" if value is None else value)


def as_yaml(value) -> str:
    try:
        return yaml.safe_dump(value, sort_keys=False, allow_unicode=True, width=100).removesuffix("...\n").strip()
    except RecursionError:
        return "Nested too deeply to be shown"


# --- two versions of a file


@dataclass
class Difference:
    name: str
    change: str  # added | removed | changed
    lines: list[tuple[str, str]] = field(default_factory=list)  # (added | removed | same | place, text)
    note: str | None = None  # why there are no lines

    def count(self, kind: str) -> int:
        return sum(kind == one for one, _ in self.lines)


def difference(name: str, old: Path | None, new: Path | None) -> Difference:
    """None: there is no such file on this side."""
    found = Difference(name, "changed" if old and new else "added" if new else "removed")
    if folders.is_hidden(name):
        found.note = "This is a hidden file. It may hold keys, so its contents are not shown."
        return found
    (before, before_cut), (after, after_cut) = (_read(path) if path else ("", False) for path in (old, new))
    if before is None or after is None:
        found.note = "This is not a text file, so its contents can't be compared here."
        return found
    sides = before.splitlines(), after.splitlines()
    if before_cut or after_cut or max(map(len, sides)) > MAX_COMPARED_LINES:
        found.note = "This file is too long to be compared here."
        return found
    found.lines = [_line(line) for line in list(difflib.unified_diff(*sides, lineterm="", n=3))[2:]]
    if not found.lines:
        found.note = "The text is the same. Its line ends or its permission to run changed."
    return found


def _line(line: str) -> tuple[str, str]:
    if line.startswith("@@"):
        return "place", "…"
    return {"+": "added", "-": "removed"}.get(line[0], "same"), line[1:]


def beside(name: str, target: str) -> str | None:
    """The path in the folder that a link in the file `name` leads to. None if it leaves the folder."""
    parts = [] if target.startswith("/") else list(PurePosixPath(name).parent.parts)
    for part in PurePosixPath(target.lstrip("/")).parts:
        if part != "..":
            parts.append(part)
        elif parts:
            parts.pop()
        else:
            return None
    return "/".join(parts)
