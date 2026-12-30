"""One test per screen: to review it, to see what went wrong, or to read it again."""

from dataclasses import dataclass

from fastapi import APIRouter, Request

from evalcore import approvals, cases, folders, sentences, shown, standing
from evalcore.standing import Standing, State, Test
from evalcore.store import Store
from evalcore.ui import addresses as to
from evalcore.ui import papers, rendering, story, wording
from evalcore.ui.pages import folder_at, person_of, test_at
from evalcore.web.posting import Landing, Refused, SentFields, go_to, once

router = APIRouter()
STATES = {State.TO_REVIEW: "review", State.REWRITING: "rewriting", State.FAILED: "failed"}


@dataclass(frozen=True)
class Sheet:
    """What the page shows of a test, whoever looks at it."""

    group: str
    title: str
    why: str
    ask: object  # with the highlighter
    papers: list[papers.Paper]
    lookups: list[dict]
    should: list[story.Check]
    should_not: list[story.Check]
    rule: dict | None  # {quote, title, address}
    full_request: str
    expected: object
    data: list[papers.Part]  # what the practice tools answer from
    exactly: list[str]


def sheet_of(store: Store, now: Standing, case: dict, grades: list[dict] | None = None, *, is_guest: bool = False) -> Sheet:
    doc = case["doc"]
    seen, marks = doc.get("shown") or {}, {}
    for mark in seen.get("marks", []):
        marks.setdefault(mark["in"], []).append(mark["text"])
    ask = seen.get("ask") or doc["prompt"]
    checks = story.checks_of(doc, grades)
    return Sheet(
        group=next((group.title for group in shown.GROUPS if group.id == seen.get("group")), ""),
        title=doc["title"],
        why=seen.get("why", ""),
        ask=papers.highlight(ask, marks.get("ask", [])),
        papers=_papers_of(store, now.folder["id"], doc, marks),
        lookups=seen.get("lookups", []),
        should=[check for check in checks if not check.avoid],
        should_not=[check for check in checks if check.avoid],
        rule=_rule(now, seen.get("rule"), is_guest),
        full_request=doc["prompt"] if doc["prompt"].strip() != ask.strip() else "",
        expected=papers.prose(doc["expected"]),
        data=_data_of(doc),
        exactly=[criterion["text"] for criterion in doc["criteria"] if criterion["text"] != criterion.get("says")],
    )


def _papers_of(store: Store, folder_id: str, doc: dict, marks: dict) -> list[papers.Paper]:
    root = store.path("versions", folders.current_version(store, folder_id)["hash"])
    found = []
    for entry in doc.get("files") or []:
        try:
            path = cases.resolve_files(store, {"files": [entry]}, root)[entry["path"]]
            found.append(papers.read(entry["path"], path, marks.get(entry["path"], [])))
        except (OSError, ValueError):  # it is damaged or gone
            found.append(papers.unreadable(entry["path"]))
    return found


def _data_of(doc: dict) -> list[papers.Part]:
    parts = []
    for data in (doc.get("tools") or {}).values():
        for name, rows in (data.get("tables") or {}).items():
            parts += papers.of_value(rows, title=sentences.readable(name)) if rows else []
        for name, answer in (data.get("answers") or {}).items():
            parts += papers.of_value(answer, title=sentences.readable(name))
        for name, error in (data.get("errors") or {}).items():
            text = f"Doesn’t work in this test: {error}"
            parts.append(papers.Part("text", title=sentences.readable(name), html=papers.highlight(text, [])))
    return parts


def _rule(now: Standing, rule: dict | None, is_guest: bool) -> dict | None:
    if not rule:
        return None
    skill = now.guide.skill(rule["path"])
    known = skill or next((one for one in now.guide.files if one["path"] == rule["path"]), None)
    title = known["title"] if known else sentences.readable(rule["path"].rpartition("/")[2].rpartition(".")[0])
    address = (to.skill if skill else to.file)(now.folder["id"], rule["path"])
    return {"quote": sentences.without_signs(rule["quote"]), "title": title, "address": None if is_guest else address}


# --- the page


@router.get("/folders/{folder_id}/tests/{slug}")
def test_page(request: Request, folder_id: str, slug: str, wrong: bool = False, marks: bool = False):
    store = request.app.state.store
    folder_at(store, folder_id)
    test_at(store, folder_id, slug)
    now = standing.of(store, folder_id)
    test = next((one for one in now.tests if one.slug == slug), None)
    if test is None:
        raise Refused("This test was changed just now. Open the folder again.")
    return _show(request, now, test, wrong=wrong, marks=marks)


def _show(request: Request, now: Standing, test: Test, *, wrong=False, marks=False, typed="", problem=None, chosen=None):
    store = request.app.state.store
    tried = test.shown_try if test.is_reviewed else None
    told = story.tell(store, now.folder, now.guide, tried) if tried else None
    state = STATES.get(test.state, "read")
    is_reviewing = state == "review"
    failed = [one.id for one in now.failed]
    return rendering.bare(
        "test.html",
        status=422 if problem else 200,
        now=now, folder=now.folder, test=test, state=state, wrong=wrong and state != "rewriting",
        marks=marks and tried is not None, typed=typed, problem=problem, chosen=chosen, person=person_of(request), guest=None,
        sheet=sheet_of(store, now, test.case, tried and tried["grades"]), story=told,
        position=now.place_of(test) if is_reviewing else None, share=len(now.reviewed) / max(now.total, 1),
        total=now.total,
        failed_place=failed.index(test.id) + 1 if state == "failed" else None,
        next_failed=_after(now.failed, test) if state == "failed" else None,
        history=approvals.history(store, test.id), rewrite_problem=approvals.failed_rewrite(store, test.case),
        back=to.folder(now.folder["id"]), here=to.test(now.folder["id"], test.slug),
        is_live=state == "rewriting" or test.state == State.RUNNING,
    )  # fmt: skip


def _after(tests: list[Test], test: Test) -> Test | None:
    """The next one of these, from the start again after the last. None if there is no other."""
    others = [one for one in tests if one.id != test.id]
    ids = [one.id for one in tests]
    if not others:
        return None
    return tests[(ids.index(test.id) + 1) % len(tests)] if test.id in ids else others[0]


def next_to_review(tests: list[Test], after_id: int | None = None) -> Test | None:
    """The one that comes after this test in the folder's order, or else the first."""
    ids = [test.id for test in tests]
    start = ids.index(after_id) + 1 if after_id in ids else 0
    return next((test for test in tests[start:] + tests[:start] if test.state == State.TO_REVIEW), None)


@router.get("/folders/{folder_id}/review")
def review(request: Request, folder_id: str):
    """The next test that waits for review, or that there is none."""
    store = request.app.state.store
    folder_at(store, folder_id)
    now = standing.of(store, folder_id)
    if test := next_to_review(now.tests):
        return go_to(to.test(folder_id, test.slug))
    return rendering.bare("reviewed.html", now=now, folder=now.folder, person=person_of(request),
                          run=wording.run_button(now, "Run tests" if len(now.not_run) > 1 else "Run test"),
                          is_live=bool(now.writing) or bool(now.having(State.REWRITING)))  # fmt: skip


# --- what a person says about it


def _seen(store: Store, folder_id: str, slug: str, fields) -> dict:
    """The test, if it is still the version that the page showed."""
    case = test_at(store, folder_id, slug)
    if case["version"] != fields.number("version"):
        raise Refused("This test was changed while you looked at it. Open it again to see how it is now.")
    return case


def _go_on(store: Store, folder_id: str, after_id: int) -> str:
    following = next_to_review(standing.of(store, folder_id).tests, after_id)
    return to.test(folder_id, following.slug) if following else to.folder(folder_id, "review")


@router.post("/folders/{folder_id}/tests/{slug}/approve")
def approve(request: Request, folder_id: str, slug: str, fields: SentFields):
    store = request.app.state.store

    def work() -> Landing:
        case = _seen(store, folder_id, slug, fields)
        if case["status"] != "approved":  # in another tab, or by somebody else
            approvals.approve(store, case, person_of(request))
        return Landing(_go_on(store, folder_id, case["id"]))

    return once(store, fields, to.test(folder_id, slug), work)


@router.post("/folders/{folder_id}/tests/{slug}/not-right")
def not_right(request: Request, folder_id: str, slug: str, fields: SentFields):
    store = request.app.state.store

    def work():
        case = _seen(store, folder_id, slug, fields)
        was_waiting = case["status"] == "draft"
        try:
            say_whats_wrong(store, case, person_of(request), fields)
        except ValueError as error:
            now = standing.of(store, folder_id)
            test = next(one for one in now.tests if one.slug == slug)
            return _show(request, now, test, wrong=True, typed=fields.one("why"), problem=str(error))
        return Landing(_go_on(store, folder_id, case["id"]) if was_waiting else to.folder(folder_id))

    return once(store, fields, to.test(folder_id, slug), work)


def say_whats_wrong(store: Store, case: dict, person: str, fields) -> None:
    act = {"rewrite": approvals.rewrite, "remove": approvals.remove}.get(fields.one("do"))
    if act is None:
        raise Refused("This is not one of our forms.", 400)
    if approvals.is_being_rewritten(store, case["id"]):  # the form is no longer shown, so its answer can't be either
        raise Refused(approvals.BEING_REWRITTEN)
    act(store, case, person, fields.one("why"))


@router.post("/folders/{folder_id}/tests/{slug}/marks")
def change_mark(request: Request, folder_id: str, slug: str, fields: SentFields):
    store = request.app.state.store

    def work():
        case = _seen(store, folder_id, slug, fields)
        now = standing.of(store, folder_id)
        test = next(one for one in now.tests if one.slug == slug)
        chosen = fields.one("grade")
        grades = test.shown_try["grades"] if test.shown_try else []
        grade = next((one for one in grades if str(one["id"]) == chosen and one["verdict"]), None)
        try:
            if grade is None:
                raise ValueError("Choose the mark that is wrong first.")
            says = next(check.text for check in story.checks_of(case["doc"], grades) if check.grade_id == grade["id"])
            approvals.change_mark(store, case, person_of(request), grade, says, fields.one("why"))
        except ValueError as error:
            return _show(request, now, test, marks=True, typed=fields.one("why"), problem=str(error), chosen=chosen)
        return Landing(to.test(folder_id, slug))

    return once(store, fields, to.test(folder_id, slug), work)

