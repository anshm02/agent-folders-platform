"""Tests for a folder ("cases" in the code): format, validation, versions and input files.

A case is a YAML file on disk for the samples and JSON in the database. Its input files are
stored under the hash of their contents, so every version of a case keeps its own files.
"""

import hashlib
import json
import os
import re
import reprlib
import tempfile
from collections.abc import Callable, Iterable, Iterator
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

import yaml

from evalcore import folders
from evalcore.store import Store, now
from evalcore.trace import AGENT_TOOLS
from evalcore.workspace import BUILT_IN_TOOLS

SLUG = re.compile(r"[a-z0-9][a-z0-9_-]*")
SHA256 = re.compile(r"[0-9a-f]{64}")
FROM_FOLDER = "folder:"
RUN_LIMITS = {"tries": (1, 10), "timeout_s": (30, 3600)}
APPROVAL_FIELDS = ("status", "approved_by", "approved_at")
TO_BE_CHECKED = "To be checked"  # how `expected` starts in a draft that nobody has gone through
RUN_CHECKS = "run_checks"  # the source of checks for one session, which may hold real data


DOC_FIELDS = (
    "id", "title", "prompt", "start", "workspace", "files", "tools", "expected", "criteria", "run",
)  # fmt: skip
CRITERION_FIELDS = ("id", "text", "kind", "stage", "rule", "instructions", "because")

shorten = reprlib.Repr(maxstring=200).repr


class CaseError(ValueError):
    """A case can't be saved, approved or used. The message says what to fix."""


# --- Rule types
#
# A check takes a value and returns what is wrong with it, or None.

Check = Callable[[object], str | None]


def _anything(value) -> None:
    return None


def _text(value) -> str | None:
    return None if _is_text(value) else "must be text"


def _path(value) -> str | None:
    return None if _stays_inside(value) else "must be a path inside the run folder"


def _place(value) -> str | None:
    if value in ("final", "outputs"):
        return None
    if _is_text(value) and value.startswith("file:") and _stays_inside(value.removeprefix("file:")):
        return None
    return "must be 'final', 'outputs' or 'file:' and a path inside the run folder"


def _number(value) -> str | None:
    return None if type(value) in (int, float) else "must be a number"


def _amount(value) -> str | None:
    return None if type(value) in (int, float) and value >= 0 else "must be a number from 0"


def _count(value) -> str | None:
    return None if type(value) is int and value >= 0 else "must be a whole number from 0"


def _yes_or_no(value) -> str | None:
    return None if isinstance(value, bool) else "must be true or false"


def _regex(value) -> str | None:
    if value == "":
        return "is empty, and an empty regex matches everything"
    try:
        re.compile(value)
    except (re.error, TypeError, OverflowError) as error:  # overflow: "a{99999999999999999999}"
        return f"is not a valid regex ({error})"


def _regex_by_argument(value) -> str | None:
    if not isinstance(value, dict):
        return "must map each argument to a regex"
    return next((f"{arg!r} {problem}" for arg, regex in value.items() if (problem := _regex(regex))), None)


def _row(value) -> str | None:
    return None if isinstance(value, dict) else "must be a mapping by column"


def _one_of(*choices: str) -> Check:
    return lambda value: None if value in choices else f"must be one of: {', '.join(choices)}"


def _list_of(check: Check, *, can_be_empty: bool = False) -> Check:
    def check_list(value) -> str | None:
        if not isinstance(value, list) or not (value or can_be_empty):
            return "must be a list" if can_be_empty else "must be a list with something in it"
        return next((f"has an item that {problem}" for item in value if (problem := check(item))), None)

    return check_list


def _step(value) -> str | None:
    if not isinstance(value, dict):
        return "must be a mapping with 'tool' or 'file'"
    return "; ".join(_field_problems(value, STEP_FIELDS)) or None


def _call_counts(rule: dict) -> str | None:
    if "min" in rule and "max" in rule and rule["min"] > rule["max"]:
        return "'min' is above 'max'"
    if rule.get("min") == 0 and "max" not in rule:
        return "'min' 0 without 'max' can never fail"


def _expected_columns(rule: dict) -> str | None:
    for column in (rule["key"], *rule["columns"]):
        if any(column not in row for row in rule["expected"]):
            return f"'expected' has a row without {column!r}"
    for column in rule.get("contains", []):
        if column not in rule["columns"]:
            return f"'contains' names {column!r}, which isn't in 'columns'"


def _fields(
    required: dict[str, Check] | None = None,
    *,
    optional: dict[str, Check] | None = None,
    one_of: dict[str, Check] | None = None,
    together: Callable[[dict], str | None] = _anything,
) -> dict:
    """At least one of the `one_of` fields must be there. `together` checks fields against each other."""
    one_of = one_of or {}
    return {
        "required": required or {},
        "optional": {**(optional or {}), **one_of},
        "one_of": tuple(one_of),
        "together": together,
    }


TEXTS = _list_of(_text)

# Every rule type, its fields and what their values must be.
RULE_FIELDS = {
    "skill_used": _fields(one_of={"any_of": TEXTS, "all_of": TEXTS}),
    "tool_called": _fields(
        {"tool": _text},
        optional={"args": _regex_by_argument, "min": _count, "max": _count},
        together=_call_counts,
    ),
    "tool_not_called": _fields({"tool": _text}, optional={"args": _regex_by_argument}),
    "args_cover": _fields({"tool": _text, "arg": _text, "values": _list_of(_anything)}),
    "step_order": _fields(
        {"first": _step, "then": _step}, optional={"position": _one_of("before_first", "after_last")}
    ),
    "file_exists": _fields({"path": _path}),
    "file_changed": _fields({"path": _path}),
    "file_unchanged": _fields({"path": _path}),
    "json_field": _fields(
        {"path": _path, "field": _text},
        one_of={
            "equals": _anything,  # null too
            "one_of": _list_of(_anything),
            "not_equals": _anything,
            "matches": _regex,
        },
    ),
    "text": _fields({"in": _place}, one_of={"all": TEXTS, "any": TEXTS, "none": TEXTS, "regex": _regex}),
    "numbers": _fields(
        {"in": _place, "values": _list_of(_number)}, optional={"tolerance": _amount, "signed": _yes_or_no}
    ),
    "table_rows": _fields(
        {"path": _path, "key": _text, "expected": _list_of(_row, can_be_empty=True), "columns": TEXTS},
        optional={"tolerance": _amount, "exact": _yes_or_no, "contains": TEXTS},
        together=_expected_columns,
    ),
    "table_sorted": _fields(
        {"path": _path, "column": _text, "by": _one_of("abs", "value"), "order": _one_of("asc", "desc")}
    ),
    "command": _fields({"run": _text, "expect_exit": _count}),
    "sql": _fields(
        {"database": _path, "query": _text, "expect": _list_of(_anything, can_be_empty=True)},
        optional={"tolerance": _amount},
    ),
    "limits": _fields(one_of={"max_cost_usd": _amount, "max_turns": _count}),
}
# `first` and `then` of step_order. A step's file is matched against what the tool was given.
STEP_FIELDS = _fields(optional={"args": _regex_by_argument}, one_of={"tool": _text, "file": _text})


# --- Validation


def validate(doc: dict, config: dict) -> list[str]:
    """Everything wrong with a case, given its folder's setup. An empty list means valid."""
    if not isinstance(doc, dict):
        return ["The test must be a mapping of fields"]
    return [
        *_unknown_fields("The test", doc, DOC_FIELDS),
        *_basic_problems(doc),
        *_start_problems(doc.get("start")),
        *_file_problems(doc.get("files")),
        *_tool_problems(doc.get("tools"), config.get("tools") or {}),
        *_criteria_problems(doc.get("criteria"), config),
        *_run_problems(doc.get("run")),
    ]


def _unknown_fields(where: str, values: dict, known: Iterable[str]) -> Iterator[str]:
    return (f"{where}: unknown field {field!r}" for field in values if field not in known)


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
        return
    yield from _unknown_fields("start", start, ("how", "name"))
    if start.get("how") not in ("named", "natural"):
        yield f"start: 'how' must be 'named' or 'natural', not {start.get('how')!r}"
    elif start["how"] == "named" and not _is_text(start.get("name")):
        yield "start: a named start needs the name of the skill"


def _file_problems(files) -> Iterator[str]:
    if files is None:
        return
    if not isinstance(files, list):
        yield "files: must be a list"
        return
    destinations = set()
    for number, entry in enumerate(files, 1):
        where = f"files, entry {number}"
        if not isinstance(entry, dict):
            yield f"{where}: must be a mapping with 'path' and 'from'"
            continue
        yield from _unknown_fields(where, entry, ("path", "from", "sha256", "name"))
        if _stays_inside(entry.get("path")):
            path = PurePosixPath(entry["path"])  # without "./" and "//"
            if str(path).casefold() in destinations:  # Mac disks ignore case
                yield f"{where}: another file already goes to '{path}'"
            destinations.add(str(path).casefold())
        else:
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
    yield from _unknown_fields("run", run, RUN_LIMITS)
    for field, (low, high) in RUN_LIMITS.items():
        value = run.get(field, low)
        if type(value) is not int or not low <= value <= high:
            yield f"run: {field!r} must be a whole number from {low} to {high}, not {value!r}"


def _criteria_problems(criteria, config: dict) -> Iterator[str]:
    if not isinstance(criteria, list) or not criteria:
        yield "criteria: must be a list with at least one criterion"
        return
    stage_ids = [stage["id"] for stage in config.get("stages") or []]
    tools = _tool_names(config.get("tools") or {})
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
        yield from _unknown_fields(where, criterion, CRITERION_FIELDS)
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
            problems = list(rule_problems(rule)) or _unknown_tools(rule, tools)
            yield from (f"{where}: {problem}" for problem in problems)
        else:
            yield f"{where}: 'kind' must be 'rule' or 'ai', not {kind!r}"
    if not uses_skill:
        yield "criteria: at least one must be a 'skill_used' rule"


def _tool_names(catalogue: dict) -> set[str]:
    """Every name that a rule can match: the built-in tools, and the fake ones with and without their server."""
    fake = [(f"mcp__{server}__{name}", name) for server, names in catalogue.items() for name in names]
    return {*BUILT_IN_TOOLS, *AGENT_TOOLS, *(name for names in fake for name in names)}


def _unknown_tools(rule: dict, tools: set[str]) -> Iterator[str]:
    """`tool_not_called` with a misspelt name would always pass."""
    for part in (rule, rule.get("first", {}), rule.get("then", {})):
        if "tool" in part and not any(fnmatchcase(name, part["tool"]) for name in tools):
            yield f"no tool of the folder or of Claude Code matches {part['tool']!r}"


def rule_problems(rule) -> Iterator[str]:
    """Everything wrong with one rule. Nothing means that `rules.evaluate` can run it."""
    if not isinstance(rule, dict):
        yield "'rule' must be a mapping with a 'type'"
        return
    name = rule.get("type")
    if not isinstance(name, str) or name not in RULE_FIELDS:
        yield f"unknown rule type {name!r}"
        return
    values = {field: value for field, value in rule.items() if field != "type"}
    yield from _field_problems(values, RULE_FIELDS[name])


def _field_problems(values: dict, fields: dict) -> list[str]:
    checks = {**fields["required"], **fields["optional"]}
    problems = [f"needs {field!r}" for field in fields["required"] if field not in values]
    if fields["one_of"] and not any(field in values for field in fields["one_of"]):
        problems.append(f"needs at least one of: {', '.join(fields['one_of'])}")
    for field, value in values.items():
        if field not in checks:
            problems.append(f"unknown field {field!r}")
        elif problem := checks[field](value):
            problems.append(f"{field!r} {problem}: {shorten(value)}")
    if not problems and (problem := fields["together"](values)):
        problems.append(problem)
    return problems


def _is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _stays_inside(path) -> bool:
    if not _is_text(path):
        return False
    parts = PurePosixPath(path).parts
    return bool(parts) and not path.startswith("/") and ".." not in parts


# --- YAML


class _Loader(yaml.SafeLoader):
    """Reads an unquoted 2026-11-30 as text: JSON has no dates, and fake tools compare text.

    Refuses a repeated key, where YAML would keep only the last one.
    """

    yaml_implicit_resolvers = {
        first: [(tag, regex) for tag, regex in resolvers if tag != "tag:yaml.org,2002:timestamp"]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def compose_mapping_node(self, anchor):
        node = super().compose_mapping_node(anchor)
        seen = set()
        for key, _ in node.value:
            if isinstance(key, yaml.ScalarNode):
                if key.value in seen:
                    raise yaml.composer.ComposerError(
                        None, None, f"the key {key.value!r} is repeated", key.start_mark
                    )
                seen.add(key.value)
        return node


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

    New cases are drafts, whatever the YAML says. A changed case gets a new version and has to be
    approved again; a retired one stays retired. `sample_dir` isn't read: workspaces are made on demand, so a missing one is no error.
    """
    config = _folder_config(store, folder_id)
    docs, contents, problems = [], {}, []
    for path in sorted(Path(cases_dir).glob("*/case.yaml")):
        try:
            doc, inputs = _read_case(store, path, config)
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
        return [
            _write(store, folder_id, doc, rows.get(doc["id"]), source="hand", keep_approval=False)
            for doc in docs
        ]


def _read_case(store: Store, path: Path, config: dict) -> tuple[dict, dict[str, bytes]]:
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

    _check_stored_files(store, doc)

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
    case_id: int | None = None,
) -> dict:
    """Add a case, or a new version of `case_id` if the doc changed.

    New cases are drafts. An existing case keeps its status and source.
    """
    _check(doc, _folder_config(store, folder_id))
    for entry in doc.get("files") or []:
        if _is_beside_the_case(entry):
            raise CaseError(f"files: {entry['from']} was never uploaded")
    _check_stored_files(store, doc)
    with store.transaction():
        if case_id is not None and _existing(store, case_id)["folder_id"] != folder_id:
            raise CaseError(f"Test {case_id} belongs to another folder")
        clash = store.one("SELECT id FROM cases WHERE folder_id = ? AND slug = ?", (folder_id, doc["id"]))
        if clash and clash["id"] != case_id:
            raise CaseError(f"id: the folder already has a test called {doc['id']!r}")
        return _write(store, folder_id, doc, case_id, source=source, source_ref=source_ref)


def _write(
    store: Store,
    folder_id: str,
    doc: dict,
    case_id: int | None,
    *,
    source: str,
    source_ref: str | None = None,
    keep_approval: bool = True,
) -> dict:
    """Store a checked doc. Call it inside a transaction."""
    digest = hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()
    if case_id is None:
        version = 1
        case_id = store.execute(
            "INSERT INTO cases (folder_id, slug, status, source, source_ref) VALUES (?, ?, 'draft', ?, ?)",
            (folder_id, doc["id"], source, source_ref),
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
    if not keep_approval:
        store.execute("UPDATE cases SET approved_by = NULL, approved_at = NULL WHERE id = ?", (case_id,))
        store.execute("UPDATE cases SET status = 'draft' WHERE id = ? AND status = 'approved'", (case_id,))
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


def find(store: Store, folder_id: str, slug: str) -> dict | None:
    """A case by the name that its address has, at its current version."""
    row = store.one(
        SELECT_CASE + "WHERE v.version = c.current_version AND c.folder_id = ? AND c.slug = ?", (folder_id, slug)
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


def docs_of_runs(store: Store, run_ids: list[str]) -> dict[str, dict | None]:
    """By run id: the test as it was when it ran, or when a hand run was checked with it. None if it never was."""
    runs = (
        "SELECT id, coalesce(case_id, checked_case_id) AS case_id, coalesce(case_version, checked_case_version) "
        "AS version FROM runs WHERE id IN (SELECT value FROM json_each(?))"
    )
    wanted = (json.dumps(run_ids),)
    versions = store.all(
        f"SELECT * FROM case_versions WHERE (case_id, version) IN (SELECT case_id, version FROM ({runs}))", wanted
    )
    docs = {(row["case_id"], row["version"]): json.loads(row["doc_json"]) for row in versions}
    return {run["id"]: docs.get((run["case_id"], run["version"])) for run in store.all(runs, wanted)}


def criterion_text(doc: dict | None, criterion_id: str) -> str:
    criteria = doc["criteria"] if doc else []
    return next((criterion["text"] for criterion in criteria if criterion["id"] == criterion_id), criterion_id)


def _with_doc(row: dict) -> dict:
    row["doc"] = json.loads(row.pop("doc_json"))
    return row


def approve(store: Store, case_id: int, by: str, version: int) -> None:
    """Approve the version the person saw, if it is still the current one.

    It is checked again, since the folder's setup may have changed.
    """
    case = get(store, case_id, version)
    if case is None:
        raise CaseError(f"No test with the id {case_id} and version {version}")
    if case["source"] == RUN_CHECKS:
        raise CaseError("These checks are for one session only. Make a test from the session instead.")
    if case["doc"]["expected"].lstrip().lower().startswith(TO_BE_CHECKED.lower()):
        raise CaseError(f"expected: it still says {TO_BE_CHECKED!r}. Write what a good result looks like.")
    _check(case["doc"], _folder_config(store, case["folder_id"]))
    _check_stored_files(store, case["doc"])
    with store.transaction():
        if _existing(store, case_id)["version"] != version:
            raise CaseError(f"The test was changed after version {version}. Look at the new version first.")
        store.execute(
            "UPDATE cases SET status = 'approved', approved_by = ?, approved_at = ? WHERE id = ?",
            (by, now(), case_id),
        )


def delete(store: Store, case_id: int) -> None:
    """Remove a case. One that has runs is retired instead, so its results keep their test."""
    with store.transaction():
        if store.one("SELECT 1 FROM runs WHERE case_id = ? OR checked_case_id = ?", (case_id, case_id)):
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
    digest = hashlib.sha256(data).hexdigest()
    target = store.path("case_files", digest)
    if _is_intact(target, digest):
        return
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=store.dir, prefix=".tmp-") as temp:
        part = Path(temp, "part")
        part.write_bytes(data)
        os.replace(part, target)


def _is_intact(path: Path, digest: str) -> bool:
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest


def _stored_file(store: Store, entry: dict) -> Path:
    path = store.path("case_files", entry["sha256"])
    if not _is_intact(path, entry["sha256"]):
        raise CaseError(f"files: {entry.get('name') or entry['path']} is missing or damaged. Add it again.")
    return path


def _check_stored_files(store: Store, doc: dict) -> None:
    for entry in doc.get("files") or []:
        if "sha256" in entry:
            _stored_file(store, entry)


def resolve_files(store: Store, doc: dict, version_dir: str | Path) -> dict[str, Path]:
    """Where to copy each input file from, by its path in the run folder."""
    resolved = {}
    for entry in doc.get("files") or []:
        if "sha256" in entry:
            source = _stored_file(store, entry)
        else:
            name = entry["from"].removeprefix(FROM_FOLDER)
            source = Path(version_dir, name)
            if not source.is_file():
                raise CaseError(f"files: {name} is missing")
        resolved[entry["path"]] = source
    return resolved
