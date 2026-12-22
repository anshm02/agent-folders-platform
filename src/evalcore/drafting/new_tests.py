"""Tests for a folder that the model writes from the folder's own text."""

import re
import time
from collections.abc import Iterator

from evalcore import cases
from evalcore.drafting.answers import MODEL, DraftingError, Question, ask, check_and_repair, fill
from evalcore.drafting.folder import Folder, read_folder, show_files, show_stages, show_tools
from evalcore.faketools import check_server
from evalcore.grader.tags import label
from evalcore.store import Store

REPEATED = "The folder already has a test with this title"
TOO_MANY = "More tests than asked for"
SLUG_LENGTH = 60
MOST_TESTS = 10  # in one answer


def draft_tests(store: Store, folder_id: str, n: int, model: str | None = None) -> dict:
    """{cases, dropped: [{title, reason}], cost_usd, duration_ms}. Stores up to `n` drafts, or raises."""
    check_number(n)
    started = time.monotonic()
    folder = read_folder(store, folder_id)
    known = existing_titles(store, folder_id)
    question = Question("tests", tests_system(), tests_prompt(folder, known, n), model or MODEL)
    written, cost = ask(question)
    written.sort(key=lambda draft: bool(problems_with(draft, folder)))  # of two with one title, the good one stays
    new, repeated = without_repeats(written, known)
    items, repair_cost = check_and_repair(question, new, lambda draft: problems_with(draft, folder), enough=n)

    # Again, because a repaired draft may have another title.
    good, repeated_later = without_repeats([item.written for item in items if not item.problems], known)
    dropped = [
        *(dropped_draft(draft, REPEATED) for draft in [*repeated, *repeated_later]),
        *(dropped_draft(item.written, "; ".join(item.problems)) for item in items if item.problems),
        *(dropped_draft(draft, TOO_MANY) for draft in good[n:]),
    ]
    if not good:
        reasons = "\n".join(f"{draft['title']}: {draft['reason']}" for draft in dropped)
        raise DraftingError(f"None of the drafts can be used.\n{reasons}")
    with store.transaction():
        stored = [store_draft(store, folder, draft) for draft in good[:n]]
    return {
        "cases": stored,
        "dropped": dropped,
        "cost_usd": None if repair_cost is None else cost + repair_cost,
        "duration_ms": round((time.monotonic() - started) * 1000),
    }


def check_number(n: int) -> None:
    if not 1 <= n <= MOST_TESTS:
        raise ValueError(f"Ask for 1 to {MOST_TESTS} tests, not {n}")


def existing_titles(store: Store, folder_id: str) -> list[str]:
    """Of the tests that count: not the retired ones, and not the checks for a single session."""
    return [
        case["doc"]["title"]
        for case in cases.list_cases(store, folder_id)
        if case["status"] != "retired" and case["source"] != cases.RUN_CHECKS
    ]


def tests_system() -> str:
    return fill("tests_system", criteria=fill("criteria"), example=fill("example"))


def tests_prompt(folder: Folder, known: list[str], n: int) -> str:
    existing = "\n".join(f"- {label(title)}" for title in known) or "None."
    return fill(
        "tests", files=show_files(folder.root), stages=show_stages(folder), tools=show_tools(folder),
        existing=existing, n=str(n),
    )  # fmt: skip


def without_repeats(written: list, titles: list[str]) -> tuple[list, list]:
    """The new drafts, and those whose title is taken."""
    seen = {title.strip().casefold() for title in titles}
    new, repeated = [], []
    for draft in written:
        title = title_of(draft).casefold()
        (repeated if title in seen else new).append(draft)
        if title:
            seen.add(title)
    return new, repeated


def title_of(draft) -> str:
    title = draft.get("title") if isinstance(draft, dict) else None
    return title.strip() if isinstance(title, str) else ""


def dropped_draft(draft, reason: str) -> dict:
    return {"title": title_of(draft) or "A test without a title", "reason": reason}


# --- From a draft to a test


def as_doc(draft: dict, folder: Folder) -> dict:
    """The test, except that its files still hold their text."""
    doc = {**draft, "id": slug_of(draft.get("id"), title_of(draft))}
    criteria = draft.get("criteria")
    if isinstance(criteria, list) and not any(map(is_skill_rule, criteria)):
        doc["criteria"] = [folder.skill_rule(), *criteria]
    return doc


def is_skill_rule(criterion) -> bool:
    rule = criterion.get("rule") if isinstance(criterion, dict) else None
    return isinstance(rule, dict) and rule.get("type") == "skill_used"


def problems_with(draft, folder: Folder) -> list[str]:
    if not isinstance(draft, dict):
        return ["The test must be a mapping of fields"]
    doc, files = as_doc(draft, folder), draft.get("files")
    if isinstance(files, list):  # stored only once the test is good
        doc["files"] = [{"path": f.get("path"), "from": "draft"} if isinstance(f, dict) else f for f in files]
    return [
        *text_problems(files),
        *cases.validate(doc, folder.config),
        *skill_problems(draft.get("criteria"), folder),
        *data_problems(draft.get("tools"), folder.catalogue),
    ]


def skill_problems(criteria, folder: Folder) -> Iterator[str]:
    """A misspelt skill would never be found."""
    for criterion in filter(is_skill_rule, criteria if isinstance(criteria, list) else []):
        for field in ("any_of", "all_of"):
            asked = criterion["rule"].get(field)
            for name in folder.unknown(asked) if isinstance(asked, list) else []:
                yield f"criterion {criterion.get('id')!r}: the folder has no skill or agent {name!r}"


def text_problems(files) -> Iterator[str]:
    for number, file in enumerate(files if isinstance(files, list) else [], 1):
        if isinstance(file, dict) and not isinstance(file.get("text"), str):
            yield f"files, entry {number}: needs its 'text'"


def data_problems(tools, catalogue: dict) -> Iterator[str]:
    """What would stop the fake tools from starting. Wrong names and shapes above the rows are found by `validate`."""
    for server, data in tools.items() if isinstance(tools, dict) else ():
        if server not in catalogue or not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
            continue
        no_rows = [name for name, rows in data.get("tables", {}).items() if not is_table(rows)]
        if no_rows:
            yield f"tools, {server}: a table must be a list of rows, each a mapping by column: {', '.join(no_rows)}"
            continue
        try:
            check_server(server, catalogue[server], data)
        except ValueError as error:
            yield f"tools, {error}"


def is_table(rows) -> bool:
    return isinstance(rows, list) and all(isinstance(row, dict) for row in rows)


def store_draft(store: Store, folder: Folder, draft: dict) -> dict:
    doc = as_doc(draft, folder)
    if "files" in draft:
        doc["files"] = [
            {"path": file["path"], **cases.add_file(store, file["path"], file["text"].encode())}
            for file in draft["files"] or []
        ]
    return save(store, folder, doc, source="drafted", source_ref=str(folder.version_id))


def save(store: Store, folder: Folder, doc: dict, *, source: str, source_ref: str) -> dict:
    """As a draft, under a name that no other test of the folder has."""
    with store.transaction():
        taken = [case["slug"] for case in cases.list_cases(store, folder.id)]
        doc = {**doc, "id": free_name(doc["id"], taken)}
        return cases.save(store, folder.id, doc, source=source, source_ref=source_ref)


def slug_of(*names) -> str:
    """From the first name that has a letter or digit in it."""
    slugs = (re.sub(r"[^a-z0-9]+", "-", str(name or "").lower())[:SLUG_LENGTH].strip("-") for name in names)
    return next(filter(None, slugs), "test")


def free_name(name: str, taken: list[str]) -> str:
    free, number = name, 2
    while free in taken:
        free, number = f"{name}-{number}", number + 1
    return free
