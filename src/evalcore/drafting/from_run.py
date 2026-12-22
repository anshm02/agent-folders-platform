"""A run becomes a draft of a test: with the same start, and checks that come from the folder, not from the run."""

import re

from evalcore import bundle, cases, trace
from evalcore.asking import is_filled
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
from evalcore.trace import Step

FROM_RUN = "from_run"
LIMITS = {"step_chars": 10_000, "file_chars": 30_000, "total_chars": 150_000}  # of the run in the prompt

NOTHING_TYPED = "Please go ahead."
FROM_A_RUN = f"{cases.TO_BE_CHECKED}: this test was made from a run."
LEFT_OUT = "Left out, because they couldn't be used:"
NOT_SHOWN = "Not shown: it may hold real data."
NOT_ON_A_SESSION = ("command", "sql", "file_unchanged", "limits")  # a session keeps no workspace and has no budget
ONLY_CHECKS = (
    f"{cases.TO_BE_CHECKED}: these checks were drafted from the folder's files, to check one session. "
    "Nobody has written down yet what a good result looks like."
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
    doc["expected"] = "\n\n".join([f"{FROM_A_RUN} {found}", *notes])
    if with_checks:
        if run["kind"] == "hand":
            hide_real_answers(material)
        add_checks(folder, doc, material, model or MODEL, "other_data" if run["kind"] == "hand" else "same_data")
    return save(store, folder, without_broken_characters(doc), source=FROM_RUN, source_ref=run_id)


def checks_for_run(store: Store, run_id: str, model: str | None = None) -> dict:
    """A draft to check this session with. The same session gets the same one, until it goes on.

    The run's own answer isn't in it: the grader would compare the run with itself.
    """
    run, folder, material = read_run(store, run_id)
    if run["kind"] != "hand":
        raise ValueError("This run belongs to a test, which has its own checks")
    source_ref = f"{run_id} {run['revision']}"
    if made := made_before(store, source_ref):
        return made
    doc, _ = start_of_session(run, folder, material)
    doc["expected"] = ONLY_CHECKS
    add_checks(folder, doc, material, model or MODEL, "session")
    with store.transaction():  # somebody else may have asked for them meanwhile
        return made_before(store, source_ref) or save(
            store, folder, without_broken_characters(doc), source=cases.RUN_CHECKS, source_ref=source_ref
        )


def made_before(store: Store, source_ref: str) -> dict | None:
    made = store.one(
        "SELECT id FROM cases WHERE source = ? AND source_ref = ? AND status != 'retired' ORDER BY id DESC LIMIT 1",
        (cases.RUN_CHECKS, source_ref),
    )
    return cases.get(store, made["id"]) if made else None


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
    if real := dict.fromkeys(step.name for step in real_calls(material)):
        notes.append(f"Real data is never copied into a test. Make up the answers of these tools: {', '.join(real)}.")
        if material.trace.final_text:
            notes.append("The final answer above may repeat real records. Take them out.")
    return notes


def real_calls(material: RunBundle) -> list[Step]:
    """Calls of the person's own connectors, also those of subagents."""
    return [step for step in material.trace.steps if (step.name or "").startswith("mcp__") and not step.fake]


def hide_real_answers(material: RunBundle) -> None:
    """Of every tool that isn't fake: a large answer is saved to a file, and comes back through Read or Bash."""
    for step in material.trace.steps:
        if step.kind == "tool" and not step.fake and step.output is not None:
            step.output = NOT_SHOWN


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


def add_checks(folder: Folder, doc: dict, material: RunBundle, model: str, use: str) -> None:
    """Adds what the folder's text demands for this request. What can't be used is named in `expected`.

    `use` names the prompt that says where the checks will be used: other_data, same_data or session.
    """
    material.case = doc
    prompt = fill(
        "checks", files=show_files(folder.root), stages=show_stages(folder), tools=show_tools(folder),
        run=render_run(material, LIMITS), use=fill(f"checks_{use}"),
    )  # fmt: skip
    question = Question("criteria", fill("checks_system", criteria=fill("criteria")), prompt, model)

    def problems_with(criterion) -> list[str]:
        problems = cases.validate({**doc, "criteria": [*doc["criteria"], criterion]}, folder.config)
        return [*problems, *(session_problems(criterion) if use == "session" else [])]

    written, _ = ask(question)
    items, _ = check_and_repair(question, without_skill_rules(written), problems_with)
    good = without_skill_rules([item.written for item in items if not item.problems])
    left_out = [f"- {text_of(item.written)} ({'; '.join(item.problems)})" for item in items if item.problems]
    if not good:
        raise DraftingError("\n".join(["None of the drafted checks can be used.", *left_out]))
    taken = [criterion["id"] for criterion in doc["criteria"]]
    for criterion in good:
        criterion["id"] = free_name(criterion["id"], taken)
        taken.append(criterion["id"])
    doc["criteria"] = [*doc["criteria"], *good]
    if left_out:
        doc["expected"] = "\n".join([f"{doc['expected']}\n\n{LEFT_OUT}", *left_out])


def without_skill_rules(criteria: list) -> list:
    """Every draft has one already."""
    return [criterion for criterion in criteria if not is_skill_rule(criterion)]


def session_problems(criterion) -> list[str]:
    rule = criterion.get("rule") if isinstance(criterion, dict) else None
    kind = rule.get("type") if isinstance(rule, dict) else None
    return [f"a {kind!r} rule can't be checked on a session"] if kind in NOT_ON_A_SESSION else []


def text_of(criterion) -> str:
    text = criterion.get("text") if isinstance(criterion, dict) else None
    return text if is_filled(text) else "A check without a text"
