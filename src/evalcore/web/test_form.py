"""A test as a form, and back: `shown` fills the form from a test, `typed` from what was sent, and `to_doc` makes the
test again. What nobody changed keeps its value exactly, also where the form can't show it exactly, such as the line
breaks of a Windows file."""

import re
from dataclasses import dataclass, field

from evalcore import cases
from evalcore.drafting import data_problems
from evalcore.runner import DEFAULT_TIMEOUT_S
from evalcore.starting import DEFAULT_TRIES
from evalcore.store import Store
from evalcore.web.posting import Fields, as_lines, whole_number

ROW = re.compile(r"(file|criterion)-([0-9]{1,4})-[a-z]+")
RUN = {"tries": DEFAULT_TRIES, "timeout_s": DEFAULT_TIMEOUT_S}
MOST_TEXT = 1_000_000  # bytes of a file that can be edited here
PLAINLY = {  # instead of what `cases` says, which names the fields of the test
    "title": "Write a title.",
    "prompt": "Write what the agent is asked to do.",
    "expected": "Write what a good result looks like.",
    "tries": "Write a whole number from {} to {}.".format(*cases.RUN_LIMITS["tries"]),
    "timeout_s": "Write a whole number from {} to {}.".format(*cases.RUN_LIMITS["timeout_s"]),
    "criteria": "One check must be the rule that a skill or agent of the folder was used.",
}
PLAINLY_OF_CHECK = {
    "text": "Say what is checked.",
    "instructions": "Write instructions for the AI grader.",
    "type": "Choose what the rule checks.",
}
FIELD_OF_CHECK = {"text": "text", "stage": "stage", "instructions": "instructions", "rule": "settings", "kind": "kind"}


@dataclass
class FileRow:
    number: int
    was: str = ""  # its position in the test that the form was opened with; empty for a new one
    path: str = ""
    text: str | None = ""  # None if it can't be edited here
    source: str | None = None  # the file of the folder that it is a copy of
    sha256: str | None = None  # of any other file
    is_removed: bool = False

    @property
    def is_blank(self) -> bool:
        """Added and then left empty, so nobody wants it."""
        return not (self.was or self.path.strip() or self.text)


@dataclass
class CheckRow:
    number: int
    was: str = ""
    text: str = ""
    kind: str = "ai"
    stage: str = ""
    instructions: str = ""
    type: str = ""  # of the rule
    settings: str = ""  # of the rule, as YAML
    is_removed: bool = False

    @property
    def is_blank(self) -> bool:
        return not (self.was or any(one.strip() for one in (self.text, self.instructions, self.settings)))


@dataclass
class TestForm:
    __test__ = False  # pytest would take it for a test

    title: str
    prompt: str
    expected: str
    tools: str
    tries: str
    timeout_s: str
    files: list[FileRow]
    checks: list[CheckRow]

    def add_file(self) -> None:
        self.files.append(FileRow(_next_number(self.files)))

    def add_check(self) -> None:
        self.checks.append(CheckRow(_next_number(self.checks)))


@dataclass
class Result:
    doc: dict
    problems: dict[str, list[str]] = field(default_factory=dict)  # by the name of the field; "" for the whole test
    contents: list[tuple[str, bytes]] = field(default_factory=list)  # of new files, to be stored

    def note(self, name: str, text: str) -> None:
        texts = self.problems.setdefault(name, [])
        if text not in texts:
            texts.append(text)


def _next_number(rows: list) -> int:
    return max((row.number for row in rows), default=0) + 1


# --- filling in the form


def shown(store: Store, doc: dict) -> TestForm:
    """`doc` may be the beginning of a new test."""
    run = {**RUN, **(doc.get("run") or {})}
    return TestForm(
        **{name: as_lines(doc[name]) for name in ("title", "prompt", "expected")},
        tools=_as_yaml(doc.get("tools")),
        **{name: str(run[name]) for name in RUN},
        files=[_file_row(store, place, entry) for place, entry in enumerate(doc.get("files") or [])],
        checks=[_check_row(place, criterion) for place, criterion in enumerate(doc["criteria"])],
    )


def _file_row(store: Store, place: int, entry: dict) -> FileRow:
    text = _text_of(store, entry)
    return FileRow(
        place + 1, str(place), as_lines(entry["path"]), None if text is None else as_lines(text), entry.get("from"),
        entry.get("sha256"),
    )


def _check_row(place: int, criterion: dict) -> CheckRow:
    rule = criterion.get("rule") or {}
    return CheckRow(
        place + 1, str(place), as_lines(criterion["text"]), criterion["kind"], criterion.get("stage") or "",
        as_lines(criterion.get("instructions") or ""), rule.get("type", ""), _settings_of(rule),
    )  # fmt: skip


def _text_of(store: Store, entry: dict) -> str | None:
    """None if it isn't a text file that belongs to the test."""
    if "sha256" not in entry:
        return None
    try:
        [path] = cases.resolve_files(store, {"files": [entry]}, "").values()
    except cases.CaseError:
        return None
    if path.stat().st_size > MOST_TEXT:
        return None
    try:
        text = path.read_bytes().decode()
    except UnicodeDecodeError:
        return None
    return None if "\0" in text else text


def _as_yaml(value) -> str:
    return cases.export_yaml(value) if value else ""


def _settings_of(rule: dict) -> str:
    return _as_yaml({name: value for name, value in rule.items() if name != "type"})


def typed(fields: Fields, was: dict) -> TestForm:
    """`was` is the test that the form was opened with."""
    numbers = {"file": set(), "criterion": set()}
    for found in filter(None, map(ROW.fullmatch, fields)):
        numbers[found[1]].add(int(found[2]))
    return TestForm(
        **{name: fields.one(name) for name in ("title", "prompt", "expected", "tools", "tries", "timeout_s")},
        files=[_typed_file(fields, number, was.get("files") or []) for number in sorted(numbers["file"])],
        checks=[_typed_check(fields, number) for number in sorted(numbers["criterion"])],
    )


def _typed_file(fields: Fields, number: int, entries: list[dict]) -> FileRow:
    name = f"file-{number}-"
    text = fields.one(name + "text") if name + "text" in fields else None
    was = fields.one(name + "was")
    original = _original(entries, was)
    return FileRow(
        number, was, fields.one(name + "path"), text, original.get("from"), original.get("sha256"),
        bool(fields.one(name + "remove")),
    )  # fmt: skip


def _typed_check(fields: Fields, number: int) -> CheckRow:
    texts = {
        name: fields.one(f"criterion-{number}-{name}")
        for name in ("was", "text", "kind", "stage", "instructions", "type", "settings")
    }
    return CheckRow(number, **texts, is_removed=bool(fields.one(f"criterion-{number}-remove")))


# --- when the test was changed or deleted meanwhile


def differences(newer: TestForm, mine: TestForm) -> list[tuple[str, str | None]]:
    """What saving `mine` would replace: (name, text) of each part of `newer` that isn't the same in both. None stands
    for a part that only `mine` has."""
    theirs, ours = _parts(newer), _parts(mine)
    names = {name for name, _ in theirs}
    return [part for part in theirs if part not in ours] + [(name, None) for name, _ in ours if name not in names]


def _parts(form: TestForm) -> list[tuple[str, str]]:
    return [
        ("Title", form.title),
        ("Request", form.prompt),
        *((f"File {row.path}", _content_of(row)) for row in form.files if not row.is_removed and not row.is_blank),
        ("Fake tool data", form.tools),
        ("Expected result", form.expected),
        *((f"Check: {row.text}", _content_of_check(row)) for row in form.checks
          if not row.is_removed and not row.is_blank),
        ("Tries", form.tries),
        ("Time limit in seconds", form.timeout_s),
    ]  # fmt: skip


def _content_of(row: FileRow) -> str:
    if row.text is not None:
        return row.text
    return f"A copy of {row.source} in the folder" if row.source else f"Can't be shown here (file {row.sha256[:12]})"


def _content_of_check(row: CheckRow) -> str:
    settings = [row.instructions] if row.kind == "ai" else [f"Rule: {row.type}", row.settings]
    return "\n".join([f"Stage: {row.stage}"] * bool(row.stage) + settings).strip()


def detach(form: TestForm) -> list[str]:
    """Make the rows into those of a new test. Returns the paths of the files that can't come along, because only the
    old test had their content."""
    lost = [row.path for row in form.files if row.text is None]
    form.files = [row for row in form.files if row.text is not None]
    for row in form.files + form.checks:
        row.was = ""
    return lost


# --- making the test again


def to_doc(store: Store, form: TestForm, was: dict, config: dict) -> Result:
    """`was` is the test that the form was opened with, `config` the folder's setup. Stores nothing."""
    before = shown(store, was)
    result = Result(dict(was))
    for name in ("title", "prompt", "expected"):
        result.doc[name] = _kept(getattr(form, name), getattr(before, name), was[name])
    result.doc["title"] = result.doc["title"].strip()
    _put_tools(result, form, before)
    _put_run(result, form, before)
    files = [row for row in form.files if not row.is_removed and not row.is_blank]
    checks = [row for row in form.checks if not row.is_removed and not row.is_blank]
    _put_files(store, result, files, was.get("files") or [])
    _put_checks(result, checks, was["criteria"])
    for problem in cases.find_problems(result.doc, config):
        _note_problem(result, problem, files, checks)
    if "tools" not in result.problems:
        for text in data_problems(result.doc.get("tools"), config.get("tools") or {}):
            result.note("tools", _sentence(text.removeprefix("tools, ")))
    return result


def _kept(now: str, before: str, value: str) -> str:
    """What was typed, or the value itself if the field still shows it."""
    return value if now == before else now


def _put_tools(result: Result, form: TestForm, before: TestForm) -> None:
    if form.tools == before.tools:
        return
    try:
        tools = cases.parse_typed_yaml(form.tools)
    except cases.CaseError as error:
        result.note("tools", str(error))
        return
    if tools is None:
        result.doc.pop("tools", None)
    else:
        result.doc["tools"] = tools


def _put_run(result: Result, form: TestForm, before: TestForm) -> None:
    changed = {}
    for name in RUN:
        text = getattr(form, name)
        if text.strip() != getattr(before, name):
            number = whole_number(text)
            changed[name] = text if number is None else number  # `cases` then says what is wrong with it
    if changed:
        result.doc["run"] = {**(result.doc.get("run") or {}), **changed}


def _put_files(store: Store, result: Result, rows: list[FileRow], entries: list[dict]) -> None:
    if rows or "files" in result.doc:
        result.doc["files"] = [_entry(store, result, row, _original(entries, row.was)) for row in rows]


def _original(items: list[dict], was: str) -> dict:
    """What the row was made from, or {} for a new one."""
    place = whole_number(was)
    return items[place] if place is not None and place < len(items) else {}


def _entry(store: Store, result: Result, row: FileRow, was: dict) -> dict:
    path = was["path"] if was and row.path == as_lines(was["path"]) else row.path.strip()
    original = _text_of(store, was) if was else None
    if was and (row.text is None or original is None or row.text == as_lines(original)):
        return {**was, "path": path}
    text = row.text or ""
    if original and "\r\n" in original:
        text = text.replace("\n", "\r\n")
    data = text.encode()
    result.contents.append((path, data))
    return {"path": path, **cases.file_reference(path, data)}


def _put_checks(result: Result, rows: list[CheckRow], criteria: list[dict]) -> None:
    originals = [_original(criteria, row.was) for row in rows]
    taken = [was["id"] for was in originals if was]
    result.doc["criteria"] = []
    for row, was in zip(rows, originals, strict=True):
        criterion = _criterion(result, row, was)
        if not was:
            criterion["id"] = cases.free_name(cases.slug_of(row.text), taken)
            taken.append(criterion["id"])
        result.doc["criteria"].append(criterion)


def _criterion(result: Result, row: CheckRow, was: dict) -> dict:
    before = _check_row(0, was) if was else CheckRow(0)
    new = {**was, "text": _kept(row.text, before.text, was.get("text", "")), "kind": row.kind}
    if row.stage != before.stage:
        new["stage"] = row.stage or None
    if row.kind == "ai":
        new["instructions"] = _kept(row.instructions, before.instructions, was.get("instructions") or "")
        if before.kind != "ai":
            new.pop("rule", None)
    elif row.kind == "rule" and (was.get("kind"), row.type, row.settings) != ("rule", before.type, before.settings):
        new["rule"] = _rule(result, row)
        new.pop("instructions", None)
    return new


def _rule(result: Result, row: CheckRow) -> dict:
    name = f"criterion-{row.number}-"
    rule = {"type": row.type}
    if row.type not in cases.RULE_FIELDS:
        result.note(name + "type", PLAINLY_OF_CHECK["type"])
    try:
        settings = cases.parse_typed_yaml(row.settings)
    except cases.CaseError as error:
        result.note(name + "settings", str(error))
        return rule
    if settings is None:
        settings = {}
    if not isinstance(settings, dict) or "type" in settings:
        result.note(name + "settings", "Write each setting on a line of its own, such as `path: report.md`.")
        return rule
    return {**rule, **settings}


def _note_problem(result: Result, problem: cases.Problem, files: list[FileRow], checks: list[CheckRow]) -> None:
    """Beside the field that it is about, unless the form has found something there already."""
    match problem.at:
        case ("title" | "prompt" | "expected" | "criteria" as name,) | ("run", "tries" | "timeout_s" as name):
            result.note(name, PLAINLY[name])
        case ("tools", *server):
            if "tools" not in result.problems:
                is_of_server = server and problem.where != "tools"
                text = f"{server[0]}: {problem.text}" if is_of_server else problem.text
                result.note("tools", _sentence(text))
        case ("files", int(place), *_):
            result.note(f"file-{files[place].number}-path", _sentence(problem.text.replace("'path'", "the path")))
        case ("criteria", int(place), *part):
            _note_check(result, checks[place], FIELD_OF_CHECK.get("".join(part), "text"), problem.text)
        case _:
            result.note("", str(problem))


def _note_check(result: Result, row: CheckRow, part: str, text: str) -> None:
    name = f"criterion-{row.number}-"
    if part == "settings" and (name + "settings" in result.problems or name + "type" in result.problems):
        return  # without them the rest of the rule says nothing
    result.note(name + part, PLAINLY_OF_CHECK.get(part) or _sentence(text))


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]

