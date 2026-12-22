"""What a test gives the agent: its files, the fake tools' data and its settings."""

from dataclasses import dataclass
from itertools import islice
from pathlib import Path

from evalcore import cases, folders
from evalcore.runner import DEFAULT_TIMEOUT_S
from evalcore.store import Store
from evalcore.web import content

MAX_ROWS = 100


@dataclass
class Table:
    server: str
    name: str
    columns: list[str]
    rows: list[list[str]]
    total: int


def files(store: Store, doc: dict, version_root: Path) -> list[content.Content]:
    """The input files. One that can't be found has the kind `missing`."""
    return [_input_file(store, entry, version_root) for entry in doc.get("files") or []]


def _input_file(store: Store, entry: dict, version_root: Path) -> content.Content:
    source = (entry.get("from") or "").removeprefix(cases.FROM_FOLDER)
    if folders.is_hidden(source):
        return content.Content(entry["path"], "hidden")
    try:
        [path] = cases.resolve_files(store, {"files": [entry]}, version_root).values()
        return content.show(entry["path"], path)
    except (OSError, ValueError):
        return content.Content(entry["path"], "missing")


def tables(doc: dict) -> list[Table]:
    """What the fake tools find when they are asked."""
    return [
        _table(server, name, rows)
        for server, data in (doc.get("tools") or {}).items()
        for name, rows in (data.get("tables") or {}).items()
    ]


def _table(server: str, name: str, rows: list) -> Table:
    rows = [row for row in rows if isinstance(row, dict)]
    columns = list(dict.fromkeys(column for row in rows for column in row))
    cells = [
        ["" if row.get(column) is None else str(row[column]) for column in columns] for row in islice(rows, MAX_ROWS)
    ]
    return Table(server, name, columns, cells, len(rows))


def fixed_answers(doc: dict) -> list[tuple[str, str, str]]:
    """(server, tool, what it always answers), for this test only."""
    return [
        (server, tool, content.as_yaml(answer))
        for server, data in (doc.get("tools") or {}).items()
        for part in ("answers", "errors")
        for tool, answer in (data.get(part) or {}).items()
    ]


def named_skill(doc: dict) -> str | None:
    """The skill that the request starts with. None if the agent has to find it by itself."""
    start = doc.get("start") or {}
    return start.get("name") if start.get("how") == "named" else None


def timeout_ms(doc: dict) -> int:
    return (doc.get("run") or {}).get("timeout_s", DEFAULT_TIMEOUT_S) * 1000
