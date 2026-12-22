"""Tests for a folder ("cases" in the code): format, validation, versions and input files.

A case is a YAML file on disk for the samples and JSON in the database. Its input files are
stored under the hash of their contents, so every version of a case keeps its own files.
"""

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

import yaml

from evalcore import folders
from evalcore.store import Store, now

SLUG = re.compile(r"[a-z0-9][a-z0-9_-]*")
SHA256 = re.compile(r"[0-9a-f]{64}")
FROM_FOLDER = "folder:"
RUN_LIMITS = {"tries": (1, 10), "timeout_s": (30, 3600)}
APPROVAL_FIELDS = ("status", "approved_by", "approved_at")


def _fields(*required: str, optional: tuple = (), one_of: tuple = ()) -> dict:
    return {"required": required, "optional": (*optional, *one_of), "one_of": one_of}


# Every rule type and its fields. At least one of the `one_of` fields must be there.
RULE_FIELDS = {
    "skill_used": _fields(one_of=("any_of", "all_of")),
    "tool_called": _fields("tool", optional=("args", "min", "max")),
    "tool_not_called": _fields("tool", optional=("args",)),
    "args_cover": _fields("tool", "arg", "values"),
    "step_order": _fields("first", "then"),
    "file_exists": _fields("path"),
    "file_changed": _fields("path"),
    "file_unchanged": _fields("path"),
    "json_field": _fields("path", "field", one_of=("equals", "one_of", "not_equals", "matches")),
    "text": _fields("in", one_of=("all", "any", "none", "regex")),
    "numbers": _fields("in", "values", optional=("tolerance",)),
    "table_rows": _fields("path", "key", "expected", "columns", optional=("tolerance",)),
    "table_sorted": _fields("path", "column", "by", "order"),
    "command": _fields("run", "expect_exit"),
    "sql": _fields("database", "query", "expect", optional=("tolerance",)),
    "limits": _fields(one_of=("max_cost_usd", "max_turns")),
}
STEP_FIELDS = _fields(optional=("args",), one_of=("tool", "file"))  # `first` and `then` of step_order


class CaseError(ValueError):
    """A case can't be saved, approved or used. The message says what to fix."""


# --- Validation


def validate(doc: dict, config: dict) -> list[str]:
    """Everything wrong with a case, given its folder's setup. An empty list means valid."""
    if not isinstance(doc, dict):
        return ["The test must be a mapping of fields"]
    return [
        *_basic_problems(doc),
        *_start_problems(doc.get("start")),
        *_file_problems(doc.get("files")),
        *_tool_problems(doc.get("tools"), config.get("tools") or {}),
        *_criteria_problems(doc.get("criteria"), config.get("stages") or []),
        *_run_problems(doc.get("run")),
    ]


def _basic_problems(doc: dict) -> Iterator[str]:
    for field in ("id", "title", "prompt", "expected"):
        if not _is_text(doc.get(field)):
            yield f"{field}: write some text"
    for field in ("id", "workspace"):
        if _is_text(doc.get(field)) and not SLUG.fullmatch(doc[field]):
            yield f"{field}: use only lowercase letters, digits, '-' and '_', not {doc[field]!r}"
    if doc.get("workspace") is not None and not _is_text(doc["workspace"]):
        yield "workspace: give its name"
    try:
        json.dumps(doc, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as error:
        yield f"The test has a value that can't be stored as JSON: {error}"


def _start_problems(start) -> Iterator[str]:
    if start is None:
        return
    if not isinstance(start, dict):
        yield "start: must be a mapping with 'how'"
    elif start.get("how") not in ("named", "natural"):
        yield f"start: 'how' must be 'named' or 'natural', not {start.get('how')!r}"
    elif start["how"] == "named" and not _is_text(start.get("name")):
        yield "start: a named start needs the name of the skill"


def _file_problems(files) -> Iterator[str]:
    if files is None:
        return
    if not isinstance(files, list):
        yield "files: must be a list"
        return
    for number, entry in enumerate(files, 1):
        where = f"files, entry {number}"
        if not isinstance(entry, dict):
            yield f"{where}: must be a mapping with 'path' and 'from'"
            continue
        if not _stays_inside(entry.get("path")):
            yield f"{where}: 'path' must stay inside the run folder: {entry.get('path')!r}"
        if "sha256" in entry:
            if not (_is_text(entry["sha256"]) and SHA256.fullmatch(entry["sha256"])):
                yield f"{where}: not a SHA-256 hash: {entry['sha256']!r}"
        elif not _is_text(entry.get("from")) or not _stays_inside(entry["from"].removeprefix(FROM_FOLDER)):
            yield f"{where}: 'from' must name a file inside the test or the folder: {entry.get('from')!r}"


def _tool_problems(tools, catalogue: dict) -> Iterator[str]:
    if tools is None:
        return
    if not isinstance(tools, dict):
        yield "tools: must be a mapping by server name"
        return
    for server, data in tools.items():
        if server not in catalogue:
            yield f"tools: the folder has no server {server!r}"
            continue
        if not isinstance(data, dict):
            yield f"tools, {server}: must be a mapping"
            continue
        names = catalogue[server]
        tables = [(tool.get("answer") or {}).get("table") for tool in names.values()]
        known = {"tables": tables, "answers": names, "errors": names}
        for part, entries in data.items():
            if part not in known:
                yield f"tools, {server}: unknown field {part!r}"
            elif not isinstance(entries, dict):
                yield f"tools, {server}: {part!r} must be a mapping by name"
            else:
                for name in entries:
                    if name not in known[part]:
                        yield f"tools, {server}: {part!r} names {name!r}, which the server doesn't have"


def _run_problems(run) -> Iterator[str]:
    if run is None:
        return
    if not isinstance(run, dict):
        yield "run: must be a mapping"
        return
    for field, (low, high) in RUN_LIMITS.items():
        value = run.get(field, low)
        if type(value) is not int or not low <= value <= high:
            yield f"run: {field!r} must be a whole number from {low} to {high}, not {value!r}"


def _criteria_problems(criteria, stages: list[dict]) -> Iterator[str]:
    if not isinstance(criteria, list) or not criteria:
        yield "criteria: must be a list with at least one criterion"
        return
    stage_ids = [stage["id"] for stage in stages]
    seen = []
    uses_skill = False
    for number, criterion in enumerate(criteria, 1):
        where = f"criteria, entry {number}"
        if not isinstance(criterion, dict):
            yield f"{where}: must be a mapping"
            continue
        if _is_text(criterion.get("id")):
            where = f"criterion {criterion['id']!r}"
            if criterion["id"] in seen:
                yield f"{where}: another criterion has the same id"
            seen.append(criterion["id"])
        else:
            yield f"{where}: needs an id"
        if not _is_text(criterion.get("text")):
            yield f"{where}: 'text' must say what is checked"
        stage = criterion.get("stage")
        if stage is not None and stage not in stage_ids:
            yield f"{where}: the folder has no stage {stage!r}"

        kind, rule = criterion.get("kind"), criterion.get("rule")
        if kind == "ai":
            if not _is_text(criterion.get("instructions")):
                yield f"{where}: an AI criterion needs 'instructions'"
        elif kind == "rule":
            uses_skill = uses_skill or (isinstance(rule, dict) and rule.get("type") == "skill_used")
            yield from (f"{where}: {problem}" for problem in _rule_problems(rule))
        else:
            yield f"{where}: 'kind' must be 'rule' or 'ai', not {kind!r}"
    if not uses_skill:
        yield "criteria: at least one must be a 'skill_used' rule"


def _rule_problems(rule) -> Iterator[str]:
    if not isinstance(rule, dict):
        yield "'rule' must be a mapping with a 'type'"
        return
    name = rule.get("type")
    if not isinstance(name, str) or name not in RULE_FIELDS:
        yield f"unknown rule type {name!r}"
        return
    values = {field: value for field, value in rule.items() if field != "type"}
    yield from _field_problems(values, RULE_FIELDS[name])
    if name == "step_order":
        for place in ("first", "then"):
            if place in values:
                yield from (f"{place!r}: {problem}" for problem in _step_problems(values[place]))


def _step_problems(step) -> Iterator[str]:
    if isinstance(step, dict):
        yield from _field_problems(step, STEP_FIELDS)
    else:
        yield "must be a mapping with 'tool' or 'file'"


def _field_problems(values: dict, fields: dict) -> Iterator[str]:
    for field in fields["required"]:
        if field not in values:
            yield f"needs {field!r}"
    if fields["one_of"] and not any(field in values for field in fields["one_of"]):
        yield f"needs at least one of: {', '.join(fields['one_of'])}"
    for field in values:
        if field not in fields["required"] and field not in fields["optional"]:
            yield f"unknown field {field!r}"

    patterns = [values[field] for field in ("regex", "matches") if field in values]
    args = values.get("args", {})
    if isinstance(args, dict):
        patterns += args.values()
    else:
        yield "'args' must map each argument to a regex"
    for pattern in patterns:
        try:
            re.compile(pattern)
        except (re.error, TypeError) as error:
            yield f"not a valid regex: {pattern!r} ({error})"


def _is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _stays_inside(path) -> bool:
    if not _is_text(path):
        return False
    parts = PurePosixPath(path).parts
    return bool(parts) and not path.startswith("/") and ".." not in parts


# --- YAML


class _Loader(yaml.SafeLoader):
    """Reads an unquoted 2026-11-30 as text: JSON has no dates, and fake tools compare text."""

    yaml_implicit_resolvers = {
        first: [(tag, regex) for tag, regex in resolvers if tag != "tag:yaml.org,2002:timestamp"]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }


def parse_yaml(text: str):
    """Read a case written as YAML. Raises CaseError if it isn't YAML."""
    try:
        return yaml.load(text, Loader=_Loader)
    except (yaml.YAMLError, ValueError) as error:
        raise CaseError(f"Not valid YAML: {error}") from error


def export_yaml(doc: dict) -> str:
    return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)


# --- Import from disk


def import_dir(store: Store, folder_id: str, cases_dir: str | Path, sample_dir: str | Path) -> list[dict]:
    """Import every <cases_dir>/<slug>/case.yaml, or nothing if one of them is wrong.

    New cases are drafts, whatever the YAML says. A changed case gets a new version and keeps its
    status. `sample_dir` isn't read: workspaces are made on demand, so a missing one is no error.
    """
    config = _folder_config(store, folder_id)
    docs, contents, problems = [], {}, []
    for path in sorted(Path(cases_dir).glob("*/case.yaml")):
        try:
            doc, inputs = _read_case(path, config)
        except CaseError as error:
            problems.append(f"{path.parent.name}: {error}")
        else:
            docs.append(doc)
            contents.update(inputs)
    if problems:
        raise CaseError("\n".join(problems))

    for data in contents.values():
        _store_content(store, data)
    with store.transaction():
        rows = {row["slug"]: row["id"] for row in list_cases(store, folder_id)}
        return [_write(store, folder_id, doc, rows.get(doc["id"]), source="hand") for doc in docs]


def _read_case(path: Path, config: dict) -> tuple[dict, dict[str, bytes]]:
    """The case, with its own files named by hash, and the contents of those files by hash."""
    try:
        doc = parse_yaml(path.read_text("utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise CaseError(f"Can't read case.yaml: {error}") from error
    if isinstance(doc, dict):
        doc = {field: value for field, value in doc.items() if field not in APPROVAL_FIELDS}
    _check(doc, config)
    if doc["id"] != path.parent.name:
        raise CaseError(f"id: must be the same as its directory name, not {doc['id']!r}")

    contents = {}
    for entry in doc.get("files") or []:
        if not _is_beside_the_case(entry):
            continue
        rel = entry.pop("from")
        try:
            data = folders.read_file(path.parent, rel)
        except (OSError, ValueError) as error:
            raise CaseError(f"files: can't read {rel}: {error}") from error
        entry.update(_file_reference(rel, data))
        contents[entry["sha256"]] = data
    return doc, contents


def _is_beside_the_case(entry: dict) -> bool:
    return "sha256" not in entry and not entry["from"].startswith(FROM_FOLDER)


# --- Saved cases


def save(
    store: Store,
    folder_id: str,
    doc: dict,
    *,
    source: str,
    source_ref: str | None = None,
    status: str = "draft",
    case_id: int | None = None,
) -> dict:
    """Add a case, or a new version of `case_id` if the doc changed.

    An existing case keeps its status and source.
    """
    _check(doc, _folder_config(store, folder_id))
    for entry in doc.get("files") or []:
        if _is_beside_the_case(entry):
            raise CaseError(f"files: {entry['from']} was never uploaded")
    with store.transaction():
        if case_id is not None and _existing(store, case_id)["folder_id"] != folder_id:
            raise CaseError(f"Test {case_id} belongs to another folder")
        clash = store.one("SELECT id FROM cases WHERE folder_id = ? AND slug = ?", (folder_id, doc["id"]))
        if clash and clash["id"] != case_id:
            raise CaseError(f"id: the folder already has a test called {doc['id']!r}")
        return _write(store, folder_id, doc, case_id, source=source, source_ref=source_ref, status=status)


def _write(
    store: Store,
    folder_id: str,
    doc: dict,
    case_id: int | None,
    *,
    source: str,
    source_ref: str | None = None,
    status: str = "draft",
) -> dict:
    """Store a checked doc. Call it inside a transaction."""
    digest = hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()
    if case_id is None:
        version = 1
        case_id = store.execute(
            "INSERT INTO cases (folder_id, slug, status, source, source_ref) VALUES (?, ?, ?, ?, ?)",
            (folder_id, doc["id"], status, source, source_ref),
        ).lastrowid
    else:
        latest = store.one(
            "SELECT version, hash FROM case_versions WHERE case_id = ? ORDER BY version DESC LIMIT 1",
            (case_id,),
        )
        if latest["hash"] == digest:
            return get(store, case_id)
        version = latest["version"] + 1
    store.execute(
        "INSERT INTO case_versions (case_id, version, doc_json, hash, created_at) VALUES (?, ?, ?, ?, ?)",
        (case_id, version, json.dumps(doc), digest, now()),
    )
    store.execute(
        "UPDATE cases SET slug = ?, current_version = ? WHERE id = ?", (doc["id"], version, case_id)
    )
    return get(store, case_id)


SELECT_CASE = """
SELECT c.id, c.folder_id, c.slug, c.status, c.source, c.source_ref, c.approved_by, c.approved_at,
       v.version, v.doc_json
FROM cases c JOIN case_versions v ON v.case_id = c.id
"""


def get(store: Store, case_id: int, version: int | None = None) -> dict | None:
    """A case with its doc: the current version, or the given one."""
    row = store.one(
        SELECT_CASE + "WHERE c.id = ? AND v.version = coalesce(?, c.current_version)", (case_id, version)
    )
    return _with_doc(row) if row else None


def list_cases(store: Store, folder_id: str, status: str | None = None) -> list[dict]:
    """The folder's cases at their current version, in the order they were added."""
    rows = store.all(
        SELECT_CASE + "WHERE v.version = c.current_version AND c.folder_id = ? "
        "AND c.status = coalesce(?, c.status) ORDER BY c.id",
        (folder_id, status),
    )
    return [_with_doc(row) for row in rows]


def _with_doc(row: dict) -> dict:
    row["doc"] = json.loads(row.pop("doc_json"))
    return row


def approve(store: Store, case_id: int, by: str) -> None:
    """Approve the current version. It is checked again, since the folder's setup may have changed."""
    with store.transaction():
        case = _existing(store, case_id)
        _check(case["doc"], _folder_config(store, case["folder_id"]))
        store.execute(
            "UPDATE cases SET status = 'approved', approved_by = ?, approved_at = ? WHERE id = ?",
            (by, now(), case_id),
        )


def delete(store: Store, case_id: int) -> None:
    """Remove a case. One that has runs is retired instead, so its results keep their test."""
    with store.transaction():
        if store.one("SELECT 1 FROM runs WHERE case_id = ?", (case_id,)):
            store.execute("UPDATE cases SET status = 'retired' WHERE id = ?", (case_id,))
        else:
            store.execute("DELETE FROM case_versions WHERE case_id = ?", (case_id,))
            store.execute("DELETE FROM cases WHERE id = ?", (case_id,))


def _existing(store: Store, case_id: int) -> dict:
    case = get(store, case_id)
    if case is None:
        raise CaseError(f"No test with the id {case_id}")
    return case


def _folder_config(store: Store, folder_id: str) -> dict:
    folder = folders.get(store, folder_id)
    if folder is None:
        raise CaseError(f"No folder with the id {folder_id!r}")
    return folder["config"]


def _check(doc: dict, config: dict) -> None:
    problems = validate(doc, config)
    if problems:
        raise CaseError("; ".join(problems))


# --- Input files


def add_file(store: Store, name: str, data: bytes) -> dict:
    """Store an input file. Returns the fields that refer to it in a case's `files`."""
    _store_content(store, data)
    return _file_reference(name, data)


def _file_reference(name: str, data: bytes) -> dict:
    return {"sha256": hashlib.sha256(data).hexdigest(), "name": PurePosixPath(name).name}


def _store_content(store: Store, data: bytes) -> None:
    """Write case_files/<sha256>. It gets its name last, so a crash never leaves half a file."""
    target = store.path("case_files", hashlib.sha256(data).hexdigest())
    if target.exists():
        return
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=store.dir, prefix=".tmp-") as temp:
        part = Path(temp, "part")
        part.write_bytes(data)
        os.replace(part, target)


def resolve_files(store: Store, doc: dict, version_dir: str | Path) -> dict[str, Path]:
    """Where to copy each input file from, by its path in the run folder."""
    resolved = {}
    for entry in doc.get("files") or []:
        if "sha256" in entry:
            source, name = store.path("case_files", entry["sha256"]), entry.get("name") or entry["sha256"]
        else:
            name = entry["from"].removeprefix(FROM_FOLDER)
            source = Path(version_dir, name)
        if not source.is_file():
            raise CaseError(f"files: {name} is missing")
        resolved[entry["path"]] = source
    return resolved
