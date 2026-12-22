"""How folders get in: a person's own with a setup that is checked first, and the samples with their tests."""

import json
from collections.abc import Iterator
from pathlib import Path

from evalcore import cases, faketools, folders, templates, variables
from evalcore.drafting import data_problems
from evalcore.store import Store

FETCH = "scripts/fetch_samples.sh"
SHARED_BY_CLAUDE = {"skills", "agents", "plugins"}  # the parts of ~/.claude that a person may want to test

# The parts of a setup and what each must be. Any other part would silently do nothing, so it is refused.
SETUP = {"id": str, "title": str, "stages": list, "tools": dict, "env": dict}
STAGE = {"id": str, "title": str, "match": dict}
MATCH = {"skills": list, "agents": list, "tools": list, "files": list}
TOOL = {"description": str, "input": dict, "answer": dict, "writes": bool}
ANSWER = {"table": str, "value": object, "where": dict, "search": dict, "limit_arg": str, "wrap": str}
IN_WORDS = {str: "text", list: "a list", dict: "a mapping", bool: "true or false"}


def add_folder(store: Store, source: Path, title: str | None, setup: dict | None) -> dict:
    """Add a person's folder, or look at it again. `check_folder` comes first, before the store is opened."""
    known = folders.find(store, source)
    if known and setup is not None:
        _check_tests_fit(store, known["id"], setup)
    return folders.register(store, source, title=title or (setup or {}).get("title"), config=setup)


def check_folder(source: Path, data: Path) -> None:
    """Raise ValueError if this can't be tested, or must not be copied: every version is a full copy."""
    if not source.is_dir():
        raise ValueError(f"Not a folder: {source}")
    real = source.resolve()
    for inside, what in ((Path.home(), "your whole home folder"), (data, "evalcore's own data")):
        if folders.is_inside(inside.resolve(), real):
            raise ValueError(f"{source} contains {what}. Name only the folder of the skill or agent.")
    if _is_private_to_claude(real):
        raise ValueError(
            f"{source} has files of Claude Code itself, such as your login or your sessions. "
            "From its folder, add only a single skill, agent folder or plugin."
        )
    about = folders.describe(source)
    if not about["skills"] and not about["agents"]:
        raise ValueError(f"No skill or agent found in {source}. Name the folder that has the SKILL.md.")


def _is_private_to_claude(real: Path) -> bool:
    """Whether this real path is ~/.claude, contains it, or is in it but not in its skills, agents or plugins."""
    claude = (Path.home() / ".claude").resolve()
    if folders.is_inside(claude, real):
        return True
    if not folders.is_inside(real, claude):
        return False
    parts = next(real.relative_to(parent).parts for parent in real.parents if parent.samefile(claude))
    return len(parts) < 2 or parts[0].casefold() not in SHARED_BY_CLAUDE


def _check_tests_fit(store: Store, folder_id: str, setup: dict) -> None:
    misfits = []
    for test in cases.in_use(store, folder_id):
        doc = test["doc"]
        if problems := [*cases.validate(doc, setup), *data_problems(doc.get("tools"), setup.get("tools", {}))]:
            misfits.append(f"{test['slug']} ({problems[0]})")
    if misfits:
        found = _one_line("; ".join(misfits))
        raise ValueError(f"The new setup doesn't go with these tests. Change or delete them first: {found}")


# --- The samples


def add_samples(store: Store) -> Iterator[str]:
    """Add what isn't there yet, and say in one line for each sample what was done."""
    for sample in sorted(path.parent for path in templates.SAMPLES.glob("*/folder.yaml")):
        source = sample / "folder"
        if not source.is_dir():
            yield f"{sample.name}: skipped, its folder isn't here. Get it with {FETCH}, then run this again."
            continue
        done = "already here" if folders.find(store, source) else "added"
        try:
            new = add_sample(store, sample, source)
        except cases.CaseError as error:
            yield f"{sample.name}: {done}, but its tests don't fit the setup that the folder has: {_one_line(error)}"
        else:
            yield f"{sample.name}: {done}, {count_tests(len(new)) + ' as drafts' if new else 'no new tests'}"


def add_sample(store: Store, sample: Path, source: Path) -> list[dict]:
    """Add the folder at `source` with the sample's setup and tests. Returns the new tests.

    What is there already stays: the title, a setup, and every test with the same name.
    """
    setup, known = read_setup(sample / "folder.yaml"), folders.find(store, source)
    if known:
        folder = folders.register(store, source, config=None if known["config"] else setup)
    else:
        free_id = None if folders.get(store, sample.name) else sample.name
        folder = folders.register(store, source, folder_id=free_id, title=setup.get("title"), config=setup)
    return cases.import_dir(store, folder["id"], sample / "cases", sample, only_new=True)


def count_tests(number: int) -> str:
    return "1 test" if number == 1 else f"{number} tests"


# --- The setup


def read_setup(path: Path) -> dict:
    """The stages, fake tools and variables of a folder. Raises ValueError with the first mistake, in one line."""
    try:
        setup = cases.parse_yaml(path.read_text("utf-8"))
        setup = {} if setup is None else setup
        _check_setup(setup)
    except UnicodeDecodeError as error:
        raise ValueError(f"The setup {path} can't be used. It is not a text file.") from error
    except OSError as error:
        raise ValueError(f"Can't read the setup {path}: {error.strerror}") from error
    except ValueError as error:
        raise ValueError(f"The setup {path} can't be used. {_one_line(error)}") from error
    return setup


def _one_line(error: Exception | str) -> str:
    return " ".join(str(error).split())


def _check_setup(setup) -> None:
    _check_parts("The setup", setup, SETUP)
    _check_stages(setup.get("stages", []))
    servers = setup.get("tools", {})
    _check_parts("'tools'", servers, dict.fromkeys(servers, dict))
    for server, tools in servers.items():
        _check_server(server, tools)
    _check_server_names(list(servers))
    variables.check(setup.get("env", {}))
    _check_can_be_stored("The setup", setup)


def _check_can_be_stored(where: str, value) -> None:
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{where} has a value that can't be stored: {error}") from error


def _check_parts(where: str, given, parts: dict[str, type]) -> None:
    if not isinstance(given, dict):
        raise ValueError(f"{where} must be a mapping.")
    for name, value in given.items():
        if name not in parts:
            raise ValueError(f"{where} has an unknown part {name!r}. Known: {', '.join(parts)}.")
        if not isinstance(value, parts[name]):
            raise ValueError(f"{where}: {name!r} must be {IN_WORDS[parts[name]]}.")


def _check_stages(stages: list) -> None:
    seen = set()
    for number, stage in enumerate(stages, 1):
        where = f"Stage {number}"
        _check_parts(where, stage, STAGE)
        if not stage.get("id"):
            raise ValueError(f"{where} needs an 'id'.")
        if stage["id"] in seen:
            raise ValueError(f"{where} has the same id as another one: {stage['id']!r}.")
        seen.add(stage["id"])
        match = stage.get("match", {})
        _check_parts(f"{where}, 'match'", match, MATCH)
        for name, patterns in match.items():
            _check_texts(f"{where}, {name!r}", patterns)


def _check_server_names(names: list[str]) -> None:
    """Each server has a file of its own in a run, and most Macs ignore letter case."""
    seen = {}
    for name in names:
        if other := seen.get(name.casefold()):
            raise ValueError(f"Tools: the servers {other!r} and {name!r} differ only in letter case.")
        seen[name.casefold()] = name


def _check_server(server, tools: dict) -> None:
    for name in (server, *tools):
        if not isinstance(name, str):
            raise ValueError(f"Tools, {server!r}: the name {name!r} must be text. Put it in quotes.")
    for name, tool in tools.items():
        _check_tool(f"{server}.{name}", tool)
    faketools.check_server(server, tools, {})


def _check_tool(where: str, tool) -> None:
    """Only the kinds of values. `faketools.check_server` checks the rest and relies on them."""
    _check_parts(where, tool, TOOL)
    _check_can_be_stored(where, tool)
    if "input" in tool:
        _check_input(f"{where}, 'input'", tool["input"])
    answer = tool.get("answer", {})
    _check_parts(f"{where}, 'answer'", answer, ANSWER)
    columns, searched = answer.get("where", {}), answer.get("search", {})
    _check_parts(f"{where}, 'where'", columns, dict.fromkeys(columns, str))
    for argument, names in searched.items():
        _check_texts(f"{where}, 'search', {argument!r}", names)


def _check_input(where: str, schema: dict) -> None:
    if schema.get("type") != "object":
        raise ValueError(f"{where}: 'type' must be object.")
    properties = schema.get("properties", {})
    _check_parts(f"{where}, 'properties'", properties, dict.fromkeys(properties, dict))
    _check_texts(f"{where}, 'required'", schema.get("required", []))


def _check_texts(where: str, values) -> None:
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise ValueError(f"{where} must be a list of texts.")
