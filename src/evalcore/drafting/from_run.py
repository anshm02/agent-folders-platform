"""A run becomes a draft of a test: with the same start, and checks that come from the folder, not from the run."""

import re

from evalcore import bundle, cases, trace
from evalcore.bundle import RunBundle
from evalcore.calls import skill_uses
from evalcore.drafting.answers import (
    MODEL,
    DraftingError,
    Question,
    ask,
    check_and_repair,
    fill,
    without_broken_characters,
)
from evalcore.drafting.folder import Folder, read_folder, show_files, show_stages, show_tools
from evalcore.drafting.new_tests import free_name, is_skill_rule, save, slug_of
from evalcore.grader.render import render_run
from evalcore.store import Store

FROM_RUN = "from_run"
CHECKS = "run_checks"  # the source of a draft made by `checks_for_run`; its ref is the run and its revision
LIMITS = {"step_chars": 10_000, "file_chars": 30_000, "total_chars": 150_000}  # of the run in the prompt

NOTHING_TYPED = "Please go ahead."
TO_BE_CHECKED = "To be checked: this test was made from a run."
ONLY_CHECKS = (
    "To be checked: these checks were drafted from the folder's files, to check one session. Nobody has written down "
    "yet what a good result looks like."
)


def case_from_run(store: Store, run_id: str, with_checks: bool = False, model: str | None = None) -> dict:
    """A draft that starts as the run did. What a person must know about it stands in its `expected`."""
    run, folder, material = read_run(store, run_id)
    if run["kind"] == "test":
        doc, notes = start_of_test(store, run)
    else:
        doc, notes = start_of_session(run, folder, material)
    answer = material.trace.final_text.strip()
    found = f"It answered:\n\n{answer}" if answer else "It has no final answer."
    doc["expected"] = "\n\n".join([f"{TO_BE_CHECKED} {found}", *notes])
    if with_checks:
        doc["criteria"] = [*doc["criteria"], *draft_checks(folder, doc, material, model or MODEL)]
    return save(store, folder, without_broken_characters(doc), source=FROM_RUN, source_ref=run_id)


def checks_for_run(store: Store, run_id: str, model: str | None = None) -> dict:
    """A draft to check this session with. The same session gets the same one, until it goes on.

    The run's own answer isn't in it: the grader would compare the run with itself.
    """
    run, folder, material = read_run(store, run_id)
    if run["kind"] != "hand":
        raise ValueError("This run belongs to a test, which has its own checks")
    source_ref = f"{run_id} {run['revision']}"
    made = store.one(
        "SELECT id FROM cases WHERE source = ? AND source_ref = ? AND status != 'retired' ORDER BY id DESC LIMIT 1",
        (CHECKS, source_ref),
    )
    if made:
        return cases.get(store, made["id"])
    doc, notes = start_of_session(run, folder, material)
    doc["expected"] = "\n\n".join([ONLY_CHECKS, *notes])
    doc["criteria"] += draft_checks(folder, doc, material, model or MODEL)
    return save(store, folder, without_broken_characters(doc), source=CHECKS, source_ref=source_ref)


def read_run(store: Store, run_id: str) -> tuple[dict, Folder, RunBundle]:
    run = store.one("SELECT * FROM runs WHERE id = ?", (run_id,))
    if run is None:
        raise ValueError(f"No run with the id {run_id!r}")
    if run["status"] not in ("done", "error"):
        raise ValueError(f"Only a finished run can become a test. This one is {run['status']}.")
    folder = read_folder(store, run["folder_id"])
    material = bundle.load(store.path("runs", run_id), {}, folder.config.get("stages"))
    if not any(step.kind == "prompt" for step in material.trace.steps):
        raise ValueError("The log of this run is missing or damaged, so it can't become a test.")
    return run, folder, material


# --- How the run started


def start_of_test(store: Store, run: dict) -> tuple[dict, list[str]]:
    """The test as it was when it ran, with all its data: also what this agent never asked for."""
    doc = cases.get(store, run["case_id"], run["case_version"])["doc"]
    title = f"{doc['title']} (from a run)"
    return {**doc, "title": title}, [f"The test that it ran expects:\n\n{doc['expected']}"]


def start_of_session(run: dict, folder: Folder, material: RunBundle) -> tuple[dict, list[str]]:
    """What the person typed first. What they had on disk or in their own systems isn't known, so it is noted."""
    typed = [step.text for step in material.trace.steps if step.kind == "prompt"]
    title = run["title"] or trace.first_line(typed[0])
    tools, incomplete = logged_tables(material.tool_calls, folder.catalogue)
    names = folder.names_used([name for name, _ in skill_uses(material)])
    doc = {
        "id": slug_of(title),
        "title": title,
        **start_of(typed[0], folder),
        **({"tools": tools} if tools else {}),
        "criteria": [folder.skill_rule(names)],
    }
    return doc, notes_on(material, len(typed) - 1, incomplete)


def start_of(typed: str, folder: Folder) -> dict:
    command = re.match(r"/(\S+)\s*(.*)", typed, re.DOTALL)
    if command and any(folder.is_same(skill, command[1]) for skill in folder.skills):
        return {"prompt": command[2] or NOTHING_TYPED, "start": {"how": "named", "name": command[1]}}
    return {"prompt": typed}


def notes_on(material: RunBundle, more_messages: int, incomplete: list[str]) -> list[str]:
    notes = ["Files that were there before the session aren't stored. Add those that the request needs."]
    if more_messages:
        notes.append(f"The person wrote {more_messages} more messages later. Put what they said into the request.")
    if incomplete:
        notes.append(f"The answers of these fake tools could not be taken over in full: {', '.join(incomplete)}.")
    steps = material.trace.steps
    own = dict.fromkeys(step.name for step in steps if step.name and step.name.startswith("mcp__") and not step.fake)
    if own:
        notes.append(f"Real data is never copied into a test. Make up the answers of these tools: {', '.join(own)}.")
    return notes


def logged_tables(calls: list[dict], catalogue: dict) -> tuple[dict, list[str]]:
    """Test data from what fake tools answered, each row once, and the tools whose answers aren't whole tables."""
    tools, incomplete = {}, {}
    for call in calls:
        server, name = call["server"], call["tool"]
        spec = (catalogue.get(server) or {}).get(name) or {}
        answer = spec.get("answer") or {}
        if not call["is_error"] and (spec.get("writes") or "value" in answer):
            continue  # the same without any data
        rows = whole_table(call, answer)
        if rows is None:
            incomplete[f"{server}: {name}"] = True
        elif rows:
            table = tools.setdefault(server, {"tables": {}})["tables"].setdefault(answer["table"], [])
            table.extend(row for i, row in enumerate(rows) if row not in table and row not in rows[:i])
    return tools, list(incomplete)


def whole_table(call: dict, answer: dict) -> list[dict] | None:
    result = call["result"]
    if call["is_error"] or "table" not in answer or not isinstance(result, dict) or "total" in result:
        return None  # `total` says that a limit cut the rows
    return result.get(answer.get("wrap", "results"))


# --- Checks


def draft_checks(folder: Folder, doc: dict, material: RunBundle, model: str) -> list[dict]:
    """The criteria that the folder's text demands for this request, without those that can't be used."""
    material.case = doc
    prompt = fill(
        "checks", files=show_files(folder.root), stages=show_stages(folder), tools=show_tools(folder),
        run=render_run(material, LIMITS),
    )  # fmt: skip
    question = Question("criteria", fill("checks_system", criteria=fill("criteria")), prompt, model)

    def problems_with(criterion) -> list[str]:
        return cases.validate({**doc, "criteria": [*doc["criteria"], criterion]}, folder.config)

    written, _ = ask(question)
    items, _ = check_and_repair(question, [one for one in written if not is_skill_rule(one)], problems_with)
    good = [item.written for item in items if not item.problems]
    if not good:
        reasons = "; ".join(problem for item in items for problem in item.problems)
        raise DraftingError(f"None of the drafted checks can be used. {reasons}")
    taken = [criterion["id"] for criterion in doc["criteria"]]
    for criterion in good:
        criterion["id"] = free_name(criterion["id"], taken)
        taken.append(criterion["id"])
    return good
