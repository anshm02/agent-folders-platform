"""A folder's tests: the AI chooses the situations, then writes a test for each, a few at a time and several at once.

Each situation is a row in `briefs` from the start, so the pages can show what is coming, and what was stopped or failed
can be written later. A written test is a draft until a person approves it.
"""

import contextlib
import contextvars
import json
import re
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evalcore import asking, background, cases, folders, sentences, shown
from evalcore.asking import is_filled, object_schema
from evalcore.drafting import guide as guides
from evalcore.drafting.answers import (
    CRITERION,
    MODEL,
    TEST,
    DraftingError,
    Question,
    check_and_repair,
    fill,
    without_broken_characters,
)
from evalcore.drafting.answers import ask as ask_for_tests
from evalcore.drafting.folder import Folder, read_folder, show_files, show_stages, show_tools
from evalcore.drafting.guide import Guide
from evalcore.drafting.new_tests import existing_titles, problems_with, store_draft, stored_doc
from evalcore.grader.tags import block, label
from evalcore.store import Store, now

TASK, ADDING, REWRITING = "Generating tests", "Writing a test", "Rewriting a test"
PLAN_EFFORT = "medium"
CHANGED_MEANWHILE = "The test was changed or removed meanwhile, so it was left as it is."
AT_ONCE = 5  # questions to the AI
TOGETHER = 2  # tests in one question
MOST_TYPED = 2_000  # characters that describe a situation or say what is wrong
SURELY_COUNTED = 32  # smaller whole numbers can be a count that stands nowhere in the data
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")

TEXT, YES_OR_NO = {"type": "string"}, {"type": "boolean"}
MARK = object_schema(**{"in": TEXT, "text": TEXT})
LOOKUP = object_schema(what=TEXT, finds=TEXT, mark=YES_OR_NO)
SHOWN = object_schema(
    why=TEXT, ask=TEXT, marks={"type": "array", "items": MARK}, lookups={"type": "array", "items": LOOKUP}
)
READABLE = {
    **CRITERION,
    "properties": {**CRITERION["properties"], "says": TEXT, "avoid": YES_OR_NO},
    "required": [*CRITERION["required"], "says", "avoid"],
}
READABLE_TEST = {
    **TEST["properties"],
    "criteria": {"type": "array", "items": READABLE},
}
TESTS_SCHEMA = object_schema(
    tests={"type": "array", "items": object_schema(number={"type": "integer"}, shown=SHOWN, **READABLE_TEST)}
)
PLAN_SCHEMA = object_schema(
    tests={"type": "array", "items": object_schema(
        group={"enum": list(shown.GROUP_IDS)}, rule={"type": "integer"}, title=TEXT, situation=TEXT,
    )}
)  # fmt: skip


# --- what the pages start


def place(folder_id: str) -> str:
    return f"tests of {folder_id}"


def start(store: Store, folder_id: str) -> int:
    """Generate the folder's tests, or go on where it stopped."""
    return background.start(store, place(folder_id), TASK, lambda: _generate(store, folder_id))


def add(store: Store, folder_id: str, situation: str, rule: dict | None = None) -> int:
    """One more test, for a situation that a person describes or for a rule of the folder. Returns the brief's id."""
    situation = situation.strip()
    if not situation:
        raise ValueError("Describe the situation first.")
    if len(situation) > MOST_TYPED:
        raise ValueError(f"This is too long. Use at most {MOST_TYPED:,} characters.")
    with store.transaction():
        brief_id = _add_brief(store, folder_id, None, sentences.first_sentence(situation, 90), situation, rule)
        _start_added(store, folder_id, brief_id)
    return brief_id


def write_again(store: Store, folder_id: str, brief_id: int) -> None:
    """After it failed or was stopped."""
    with store.transaction():
        _check_is_idle(store, folder_id, brief_id)
        store.execute("UPDATE briefs SET problem = NULL WHERE id = ?", (brief_id,))
        _start_added(store, folder_id, brief_id)


def drop(store: Store, folder_id: str, brief_id: int) -> None:
    """Give up a test that couldn't be written."""
    with store.transaction():
        _check_is_idle(store, folder_id, brief_id)
        store.execute("DELETE FROM briefs WHERE id = ?", (brief_id,))


def _check_is_idle(store: Store, folder_id: str, brief_id: int) -> None:
    states = {brief["id"]: brief["state"] for brief in unwritten(store, folder_id)}
    if states.get(brief_id, "writing") == "writing":
        raise ValueError("This test is not waiting any more. Open the folder again.")


def rewrite(store: Store, case_id: int, why: str) -> int:
    """Write the test again so that it meets what the reviewer said. It has to be approved again."""
    return background.start(
        store, rewriting_place(case_id), REWRITING, lambda: _rewrite(store, case_id, why), uses=[f"test {case_id}"]
    )


def rewriting_place(case_id: int) -> str:
    return f"rewrite of test {case_id}"


def unwritten(store: Store, folder_id: str) -> list[dict]:
    """The briefs without a test yet: {id, group_id, title, state: writing | failed | stopped, problem}."""
    rows = store.all("SELECT * FROM briefs WHERE folder_id = ? AND case_id IS NULL ORDER BY id", (folder_id,))
    jobs = {job_id: background.get(store, job_id) for job_id in {row["job_id"] for row in rows}}
    for row in rows:
        job = jobs[row["job_id"]] or {"state": background.INTERRUPTED, "reason": None}
        if row["problem"]:
            row["state"] = "failed"
        elif job["state"] == background.WORKING:
            row["state"] = "writing"
        else:
            row["state"], row["problem"] = "stopped", job["reason"]
    return rows


def order(store: Store, folder_id: str) -> dict[int, int]:
    """By case id, the place that the test had when the situations were chosen."""
    rows = store.all("SELECT id, case_id FROM briefs WHERE folder_id = ? AND case_id IS NOT NULL", (folder_id,))
    return {row["case_id"]: row["id"] for row in rows}


def _start_added(store: Store, folder_id: str, brief_id: int) -> None:
    job_id = background.start(
        store, f"added test {brief_id}", ADDING, lambda: _write_all(store, folder_id, [brief_id])
    )
    store.execute("UPDATE briefs SET job_id = ? WHERE id = ?", (job_id, brief_id))


def _add_brief(store: Store, folder_id: str, group_id, title: str, situation: str, rule: dict | None) -> int:
    return store.execute(
        "INSERT INTO briefs (folder_id, group_id, title, situation, rule_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (folder_id, group_id, title, situation, json.dumps(rule) if rule else None, now()),
    ).lastrowid


# --- choosing the situations


def _generate(store: Store, folder_id: str) -> None:
    guide = guides.make_if_old(store, folder_id)
    if not _is_planned(store, folder_id):
        _choose(store, read_folder(store, folder_id), guide)
    job = background.latest(store, place(folder_id))
    with store.transaction():
        waiting = [brief["id"] for brief in unwritten(store, folder_id) if brief["state"] != "writing"]
        for brief_id in waiting:
            store.execute("UPDATE briefs SET job_id = ?, problem = NULL WHERE id = ?", (job["id"], brief_id))
    _write_all(store, folder_id, waiting)


def _is_planned(store: Store, folder_id: str) -> bool:
    """Whether situations were chosen, and not all of their tests were removed since."""
    return bool(store.one(
        "SELECT 1 FROM briefs b LEFT JOIN cases c ON c.id = b.case_id WHERE b.folder_id = ? "
        "AND b.group_id IS NOT NULL AND (b.case_id IS NULL OR c.status != 'retired')", (folder_id,),
    ))  # fmt: skip


def _choose(store: Store, folder: Folder, guide: Guide) -> None:
    rules = [{"path": skill["path"], **rule} for skill in guide.skills for section in skill["sections"]
             for rule in section["rules"]]  # fmt: skip
    known = existing_titles(store, folder.id)
    numbers = ", ".join(f"{group.usual} of `{group.id}`" for group in shown.GROUPS)
    n = shown.USUAL_NUMBER
    prompt = fill(
        "plan", files=show_files(folder.root), rules=_numbered(rules), tools=show_tools(folder), facts=_facts(guide),
        existing=_listed(known), n=str(n), numbers=numbers,
    )  # fmt: skip
    answer, _ = asking.ask(
        who="Choosing the tests", error=DraftingError, model=MODEL, effort=PLAN_EFFORT, system=fill("plan_system"),
        prompt=prompt, schema=PLAN_SCHEMA, problem_with=lambda answer: _plan_problem(answer, n),
    )  # fmt: skip
    chosen = without_broken_characters(answer["tests"])[:n]
    chosen.sort(key=lambda one: shown.GROUP_IDS.index(one["group"]))
    with store.transaction():
        for one in chosen:
            rule = rules[one["rule"] - 1] if 1 <= one["rule"] <= len(rules) else None
            rule = {"path": rule["path"], "quote": rule["quote"]} if rule else None
            title = one["title"].strip().removesuffix(".")
            _add_brief(store, folder.id, one["group"], title, one["situation"].strip(), rule)


def _plan_problem(answer, n: int) -> str | None:
    chosen = answer.get("tests") if isinstance(answer, dict) else None
    if not isinstance(chosen, list) or len(chosen) < n:
        return f"it has no {n} situations"
    if any(one.get("group") not in shown.GROUP_IDS or not is_filled(one.get("title")) for one in chosen):
        return "a situation has no group or title"
    titles = [one["title"].strip().casefold() for one in chosen]
    return "two situations have the same title" if len(set(titles)) < len(titles) else None


def _numbered(rules: list[dict]) -> str:
    return "\n".join(f"{number}. {label(rule['text'])}" for number, rule in enumerate(rules, 1)) or "None were found."


def _listed(titles: Sequence[str]) -> str:
    return "\n".join(f"- {label(title)}" for title in titles) or "None."


def _facts(guide: Guide) -> str:
    said = [f"- {label(one['question'])} {label(one['answer'] or one['guess'])}" for one in guide.questions]
    return "\n".join(["# What the owner of the folder says about the tools", "", *said]) if said else ""


# --- writing the tests


def _write_all(store: Store, folder_id: str, brief_ids: list[int]) -> None:
    """Each test is stored as soon as it is written. A test that can't be used says why, and the others go on."""
    folder, guide = read_folder(store, folder_id), guides.get(store, folder_id)
    rows = [store.one("SELECT * FROM briefs WHERE id = ?", (brief_id,)) for brief_id in brief_ids]
    with ThreadPoolExecutor(AT_ONCE) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, _write_some, store, folder, guide, some)
            for some in _portions(rows)
        ]
        errors = [error for future in futures if (error := future.exception())]
    if errors:
        raise next((error for error in errors if not isinstance(error, DraftingError)), errors[0])


def _portions(briefs: list[dict]) -> Iterator[list[dict]]:
    """Tests of the same group are written together, so that they differ."""
    for group in dict.fromkeys(brief["group_id"] for brief in briefs):
        same = [brief for brief in briefs if brief["group_id"] == group]
        yield from (same[start : start + TOGETHER] for start in range(0, len(same), TOGETHER))


def _write_some(store: Store, folder: Folder, guide: Guide, briefs: list[dict]) -> None:
    own = {brief["id"] for brief in briefs}
    planned = store.all("SELECT id, title FROM briefs WHERE folder_id = ? ORDER BY id", (folder.id,))
    others = [*existing_titles(store, folder.id), *(row["title"] for row in planned if row["id"] not in own)]
    question = _question(folder, fill(
        "suite", existing=_listed(list(dict.fromkeys(others))), situations=_situations(briefs), **_about(folder, guide)
    ))  # fmt: skip
    try:
        written, _ = ask_for_tests(question)
        items, _ = check_and_repair(question, written, lambda one: _problems(one, briefs, folder))
    except DraftingError as error:
        _note_problem(store, briefs, str(error))
        return
    good = {item.written["number"]: item.written for item in items if not item.problems}
    bad = {item.written.get("number"): "; ".join(item.problems) for item in items
           if item.problems and isinstance(item.written, dict)}  # fmt: skip
    for number, brief in enumerate(briefs, 1):
        if number not in good:
            _note_problem(store, [brief], bad.get(number) or "The AI left this one out.")
            continue
        with store.transaction():
            latest = store.one("SELECT case_id FROM briefs WHERE id = ?", (brief["id"],))
            if latest is None or latest["case_id"]:  # somebody left it out, or it was written meanwhile
                continue
            case = store_draft(store, folder, _as_draft(good[number], brief, folder))
            store.execute("UPDATE briefs SET case_id = ? WHERE id = ?", (case["id"], brief["id"]))


def _note_problem(store: Store, briefs: list[dict], problem: str) -> None:
    for brief in briefs:
        store.execute("UPDATE briefs SET problem = ? WHERE id = ?", (problem, brief["id"]))


def _question(folder: Folder, prompt: str) -> Question:
    system = fill(
        "tests_system", which=fill("which_chosen"), criteria=fill("criteria"), example=fill("example"),
        more=fill("readable"),
    )  # fmt: skip
    return Question("tests", system, prompt, MODEL, TESTS_SCHEMA)


def _about(folder: Folder, guide: Guide) -> dict[str, str]:
    return {
        "files": show_files(folder.root), "stages": show_stages(folder), "tools": show_tools(folder),
        "facts": _facts(guide),
    }  # fmt: skip


def _situations(briefs: list[dict]) -> str:
    groups = {group.id: group for group in shown.GROUPS}
    return "\n\n".join(
        block("input", "\n".join(filter(None, [
            f"Number: {number}",
            f"Kind: {groups[brief['group_id']].title}" if brief["group_id"] else "Kind: whatever fits",
            f"Title: {brief['title']}",
            f"Situation: {brief['situation']}",
            f"The folder says: {json.loads(brief['rule_json'])['quote']}" if brief["rule_json"] else "",
        ])))
        for number, brief in enumerate(briefs, 1)
    )  # fmt: skip


def _rewrite(store: Store, case_id: int, why: str) -> None:
    case = cases.get(store, case_id)
    folder, guide = read_folder(store, case["folder_id"]), guides.get(store, case["folder_id"])
    given = json.dumps(_as_written(store, case["doc"]), ensure_ascii=False, indent=1)
    question = _question(folder, fill(
        "rewrite", test=block("input", given), why=block("message", why), **_about(folder, guide)
    ))  # fmt: skip
    written, _ = ask_for_tests(question)
    before = case["doc"].get("shown") or {}
    brief = {"group_id": before.get("group"), "rule_json": json.dumps(before["rule"]) if before.get("rule") else None}
    [item, *_], _ = check_and_repair(question, written[:1], lambda one: _problems(one, [brief], folder))
    if item.problems:
        raise DraftingError(f"The new version can't be used: {'; '.join(item.problems)}")
    with store.transaction():
        latest = cases.get(store, case_id)
        if latest["version"] != case["version"] or latest["status"] == "retired":
            raise DraftingError(CHANGED_MEANWHILE)
        doc = stored_doc(store, folder, _as_draft(item.written, brief, folder))
        cases.replace(store, case_id, {**case["doc"], **doc, "files": [*_not_shown(case["doc"], doc), *doc["files"]]})


def _not_shown(before: dict, after: dict) -> list[dict]:
    """The files of the old test that the AI never saw, such as those that it takes from the folder. They stay."""
    written = {entry["path"] for entry in after["files"]}
    return [entry for entry in before.get("files") or [] if "sha256" not in entry and entry["path"] not in written]


def _as_written(store: Store, doc: dict) -> dict:
    """The test in the form in which the AI writes it, with the texts of its files."""
    files = []
    for entry in doc.get("files") or []:
        if "sha256" in entry:
            data = Path(store.path("case_files", entry["sha256"])).read_bytes()
            files.append({"path": entry["path"], "text": data.decode("utf-8", errors="replace")})
    criteria = [one for one in doc["criteria"] if not cases.is_skill_rule(one)]
    parts = {name: doc[name] for name in ("title", "prompt", "expected", "tools") if name in doc}
    seen = {name: value for name, value in (doc.get("shown") or {}).items() if name not in ("group", "rule")}
    return {"number": 1, **parts, "files": files, "criteria": criteria, "shown": seen}


# --- checking what was written


def _as_draft(written: dict, brief: dict, folder: Folder) -> dict:
    """What `new_tests` stores: with the group that was chosen, and the rule that the test rests on."""
    draft = {name: value for name, value in written.items() if name != "number"}
    seen = dict(draft["shown"]) if isinstance(draft.get("shown"), dict) else {}
    rule = json.loads(brief["rule_json"]) if brief["rule_json"] else _rule_of(draft.get("criteria"), folder)
    if brief["group_id"]:
        seen["group"] = brief["group_id"]
    if rule:
        seen["rule"] = rule
    return {**draft, "shown": seen}


def _rule_of(criteria, folder: Folder) -> dict | None:
    """The first sentence of the folder that a check names, if it really stands there."""
    known = set(folders.files(folder.root))
    for criterion in criteria if isinstance(criteria, list) else []:
        source = sentences.source_of(criterion.get("because")) if isinstance(criterion, dict) else None
        if source and source[0] in known and not folders.is_hidden(source[0]):
            text = folders.read_file(folder.root, source[0]).decode("utf-8", errors="replace")
            if sentences.place(source[1], text):
                return {"path": source[0], "quote": source[1]}
    return None


def _problems(written, briefs: list[dict], folder: Folder) -> list[str]:
    if not isinstance(written, dict):
        return ["The test must be a mapping of fields"]
    number = written.get("number")
    if not isinstance(number, int) or not 1 <= number <= len(briefs):
        return [f"number: must be from 1 to {len(briefs)}"]
    draft = _as_draft(written, briefs[number - 1], folder)
    found = problems_with(draft, folder)
    return found or [*_ask_problems(draft), *_mark_problems(draft), *_lookup_problems(draft, folder)]


def _ask_problems(draft: dict) -> Iterator[str]:
    if not draft["prompt"].lstrip().startswith(draft["shown"]["ask"].strip()):
        yield "shown, 'ask': the prompt must begin with exactly these words"


def _mark_problems(draft: dict) -> Iterator[str]:
    texts = {file["path"]: file["text"] for file in draft["files"] or []}
    for mark in draft["shown"].get("marks", []):
        text = draft["shown"]["ask"] if mark["in"] == shown.ASK else texts.get(mark["in"])
        if text is None:
            yield f"shown, 'marks': the test has no file {mark['in']!r}"
        elif not sentences.place(mark["text"], text):
            yield f"shown, 'marks': {mark['text']!r} doesn't stand in {mark['in']!r}"


def _lookup_problems(draft: dict, folder: Folder) -> Iterator[str]:
    """What people read must be what the agent finds. Only the numbers can be compared in code."""
    texts = [draft["prompt"], json.dumps(draft["tools"]), *(file["text"] for file in draft["files"] or [])]
    texts += [folders.read_file(folder.root, name).decode("utf-8", errors="replace")
              for name in folders.files(folder.root) if not folders.is_hidden(name)]  # fmt: skip
    known = {value for text in texts for token in NUMBER.findall(text) for value in _values(token, with_parts=True)}
    for lookup in draft["shown"].get("lookups", []):
        said = NUMBER.findall(f"{lookup['what']} {lookup['finds']}")
        wrong = [token for token in said if not _is_known(_values(token), known)]
        if wrong:
            yield f"shown, 'lookups': {lookup['what']!r} names {', '.join(wrong)}, which is not in the test's data"


def _is_known(values: set[float], known: set[float]) -> bool:
    return bool(values & known) or any(value.is_integer() and value < SURELY_COUNTED for value in values)


def _values(token: str, *, with_parts: bool = False) -> set[float]:
    """What `2,410.00` can mean: also 2410, or a number with the comma as its point. With its parts, also what stands
    side by side in a table or a date, such as `1.08,2026`."""
    readings = [token.replace(",", ""), token.replace(".", "").replace(",", ".")]
    if with_parts:
        readings += [*token.split(","), *re.split(r"[.,]", token)]
    found = set()
    for reading in readings:
        with contextlib.suppress(ValueError):
            found.add(float(reading))
    return found
