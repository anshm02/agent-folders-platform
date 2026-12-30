"""Asking somebody else to review, and what they see: these tests and nothing else of the folder."""

from fastapi import APIRouter, Request

from evalcore import approvals, standing
from evalcore.standing import State, Test
from evalcore.store import Store
from evalcore.ui import addresses as to
from evalcore.ui import rendering
from evalcore.ui.pages import folder_at, not_found, person_of
from evalcore.ui.pages.testing import next_to_review, say_whats_wrong, sheet_of
from evalcore.web.posting import Landing, Refused, SentFields, go_to, once

router = APIRouter()


@router.get("/folders/{folder_id}/ask")
def ask_page(request: Request, folder_id: str, asked: str | None = None):
    store = request.app.state.store
    folder_at(store, folder_id)
    if asked:
        sent = approvals.request(store, asked)
        if sent is None or sent["folder_id"] != folder_id:
            raise not_found("This link isn’t there any more.")
        link = str(request.base_url).rstrip("/") + to.request(asked)
        return rendering.bare("asked.html", sent=sent, link=link, back=to.folder(folder_id))
    return _ask_form(store, folder_id)


def _ask_form(store: Store, folder_id: str, name: str = "", note: str = "", problem: str | None = None):
    now = standing.of(store, folder_id)
    links = [sent for sent in approvals.requests(store, folder_id) if sent["tests"]]
    return rendering.bare("ask.html", status=422 if problem else 200, now=now, links=links, name=name, note=note, problem=problem,
                          back=to.folder(folder_id))  # fmt: skip


@router.post("/folders/{folder_id}/ask")
def ask(request: Request, folder_id: str, fields: SentFields):
    store = request.app.state.store
    folder_at(store, folder_id)

    def work():
        name, note = fields.one("name"), fields.one("note")
        try:
            token = approvals.ask(store, folder_id, name, note, person_of(request))
        except ValueError as error:
            return _ask_form(store, folder_id, name, note, str(error))
        return Landing(to.folder(folder_id, "ask", asked=token))

    return once(store, fields, to.folder(folder_id, "ask"), work)


@router.post("/folders/{folder_id}/ask/stop")
def stop_link(request: Request, folder_id: str, fields: SentFields):
    store = request.app.state.store
    folder_at(store, folder_id)
    page = to.folder(folder_id, "ask")

    def work() -> Landing:
        approvals.end_request(store, folder_id, fields.one("token"))
        return Landing(page)

    return once(store, fields, page, work)


# --- what the person sees who was asked


def _guest(store: Store, token: str) -> tuple[dict, standing.Standing, list[Test]]:
    """The request, where the folder stands, and the tests that the guest may see."""
    sent = approvals.request(store, token)
    if sent is None:
        raise not_found("This link doesn’t lead anywhere. Ask for a new one.")
    now = standing.of(store, sent["folder_id"])
    ids = {case["id"] for case in sent["tests"]}
    return sent, now, [test for test in now.tests if test.id in ids]


@router.get("/r/{token}")
def welcome(request: Request, token: str):
    sent, now, tests = _guest(request.app.state.store, token)
    waiting = [test for test in tests if test.state == State.TO_REVIEW]
    return rendering.bare(
        "guest.html", sent=sent, folder=now.folder, guide=now.guide, tests=tests, waiting=waiting,
        rewriting=[test for test in tests if test.state == State.REWRITING],
        first=next_to_review(tests), is_live=any(test.state == State.REWRITING for test in tests),
    )  # fmt: skip


def _guest_test(tests: list[Test], slug: str) -> Test:
    found = next((test for test in tests if test.slug == slug), None)
    if found is None:
        raise not_found("This test isn’t there any more.")
    return found


@router.get("/r/{token}/{slug}")
def guest_test(request: Request, token: str, slug: str, wrong: bool = False):
    sent, now, tests = _guest(request.app.state.store, token)
    test = _guest_test(tests, slug)
    if test.state != State.TO_REVIEW:
        return go_to(to.request(token))
    return _show(request, sent, now, tests, test, wrong=wrong)


def _show(request: Request, sent: dict, now, tests: list[Test], test: Test, *, wrong=False, typed="", problem=None):
    store = request.app.state.store
    done = len([one for one in tests if one.is_reviewed])
    return rendering.bare(
        "test.html",
        status=422 if problem else 200,
        now=now, folder=now.folder, test=test, state="review", wrong=wrong, marks=False, typed=typed, problem=problem,
        chosen=None, person=sent["person"], guest=sent, sheet=sheet_of(store, now, test.case, is_guest=True), story=None,
        position=tests.index(test) + 1, share=done / max(len(tests), 1), total=len(tests), failed_place=None, next_failed=None,
        history=approvals.history(store, test.id), rewrite_problem=approvals.failed_rewrite(store, test.case),
        back=to.request(sent["token"]), here=to.request(sent["token"], test.slug), is_live=False,
    )  # fmt: skip


@router.post("/r/{token}/{slug}/{action}")
def guest_says(request: Request, token: str, slug: str, action: str, fields: SentFields):
    store = request.app.state.store
    if action not in ("approve", "not-right"):
        raise Refused("This is not one of our forms.", 404)

    def work():
        sent, now, tests = _guest(store, token)
        test = _guest_test(tests, slug)
        if test.state != State.TO_REVIEW or test.case["version"] != fields.number("version"):
            raise Refused("Somebody reviewed or changed this test meanwhile. Open your link again to go on.")
        try:
            if action == "approve":
                approvals.approve(store, test.case, sent["person"])
            else:
                say_whats_wrong(store, test.case, sent["person"], fields)
        except ValueError as error:
            if action == "approve":
                raise
            return _show(request, sent, now, tests, test, wrong=True, typed=fields.one("why"), problem=str(error))
        following = next_to_review(_guest(store, token)[2], test.id)
        return Landing(to.request(token, following.slug) if following else to.request(token))

    return once(store, fields, to.request(token, slug), work)
