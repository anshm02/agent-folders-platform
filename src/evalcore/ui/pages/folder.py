"""One folder: where it stands, its next step, its tests and what is in it."""

from fastapi import APIRouter, Request

from evalcore import folders, standing
from evalcore.drafting import guide, suite
from evalcore.standing import Next, Standing
from evalcore.store import Store
from evalcore.ui import addresses as to
from evalcore.ui import rendering, story, uploads, wording
from evalcore.ui.pages import folder_at
from evalcore.web.posting import Landing, Refused, SentFields, once

router = APIRouter()
SAID = {
    "updated": "Your folder is updated.",
    "same": "Nothing in your folder changed.",
    "no-change": "Nothing in your folder changed yet, so there is nothing new to run. Fix the skill in your folder first.",
    "asked": "Your test is being written.",
    "copy": "We couldn’t open your folder where it was, so these tests use the copy we have.",
    "skill": "Open the skill that this test is about, and make its rule clearer.",
}
CANT_OPEN = "We couldn’t open your folder. It may have been moved or renamed."
IS_WORKING = (Next.READING, Next.GENERATING, Next.REWRITING, Next.RUNNING)


@router.get("/folders/{folder_id}")
def folder_page(request: Request, folder_id: str, said: str = ""):
    store = request.app.state.store
    folder_at(store, folder_id)
    now = standing.of(store, folder_id)
    is_new = now.next in (Next.READING, Next.READING_FAILED, Next.GENERATE)
    said = None if said == "updated" and now.was_changed else SAID.get(said)
    return rendering.page(
        request, "folder.html", active=folder_id, now=now, folder=now.folder, guide=now.guide, is_new=is_new,
        steps=wording.steps(now), card=wording.card(now), groups=wording.groups(now, why_failed(now)),
        questions=now.guide.open_questions if is_new else [], is_live=_is_live(now), said=said,
        is_uploaded=uploads.is_uploaded(store, now.folder), change=request.query_params.get("change"),
    )  # fmt: skip


def why_failed(now: Standing) -> dict[int, str]:
    return {test.id: story.in_short(story.checks_of(test.case["doc"], test.failed_try["grades"])) for test in now.failed}


def _is_live(now: Standing) -> bool:
    """Something on this page will change by itself."""
    return now.next in IS_WORKING or now.reading == "working" or bool(now.writing) or bool(now.having(standing.State.REWRITING))


def _do(request: Request, folder_id: str, fields, work) -> object:
    """A form of the folder's page: do it and come back."""
    folder_at(request.app.state.store, folder_id)
    page = to.folder(folder_id)
    return once(request.app.state.store, fields, page, lambda: Landing(work() or page))


@router.post("/folders/{folder_id}/read")
def read(request: Request, folder_id: str, fields: SentFields):
    store = request.app.state.store
    return _do(request, folder_id, fields, lambda: guide.start(store, folder_id) and None)


@router.post("/folders/{folder_id}/generate")
def generate(request: Request, folder_id: str, fields: SentFields):
    store = request.app.state.store
    return _do(request, folder_id, fields, lambda: suite.start(store, folder_id) and None)


@router.post("/folders/{folder_id}/questions")
def answer(request: Request, folder_id: str, fields: SentFields):
    store = request.app.state.store

    def work() -> None:
        said = fields.one("answer").strip()
        if not said:
            raise Refused("Write an answer first.")
        guide.answer_question(store, folder_id, fields.one("question"), said[: suite.MOST_TYPED])

    return _do(request, folder_id, fields, work)


@router.post("/folders/{folder_id}/run")
def run(request: Request, folder_id: str, fields: SentFields):
    store = request.app.state.store
    folder = folder_at(store, folder_id)
    is_changed, is_readable = False, True
    if not uploads.is_uploaded(store, folder):  # before the form's transaction, because it copies the folder
        try:
            is_changed = folders.look_for_changes(store, folder_id) is not None
        except ValueError:
            is_readable = False

    def work() -> str | None:
        if is_changed:
            standing.take_up_change(store, folder_id)
        page = _run(store, folder_id)
        return page if is_readable else to.folder(folder_id, said="copy")

    return _do(request, folder_id, fields, work)


def _run(store: Store, folder_id: str) -> str | None:
    now = standing.of(store, folder_id)
    if now.next == Next.RUNNING:  # another tab was faster
        return None
    if now.next == Next.READY:
        standing.run_again(store, folder_id)
        return None
    return None if standing.run(store, folder_id) else to.folder(folder_id, said="no-change")


@router.post("/folders/{folder_id}/stop")
def stop(request: Request, folder_id: str, fields: SentFields):
    store = request.app.state.store
    return _do(request, folder_id, fields, lambda: standing.stop(store, folder_id))


@router.post("/folders/{folder_id}/look")
def look(request: Request, folder_id: str, fields: SentFields):
    """Of a folder that lies on this computer: has it changed?"""
    store = request.app.state.store
    folder_at(store, folder_id)
    try:
        is_changed = folders.look_for_changes(store, folder_id) is not None
    except ValueError as error:
        raise Refused(CANT_OPEN) from error

    def work() -> str:
        if is_changed:
            standing.take_up_change(store, folder_id)
        return to.folder(folder_id, said="updated" if is_changed else "same")

    return _do(request, folder_id, fields, work)


@router.get("/folders/{folder_id}/add-test")
def add_test_page(request: Request, folder_id: str):
    folder = folder_at(request.app.state.store, folder_id)
    return rendering.page(request, "add_test.html", active=folder_id, folder=folder, situation="", problem=None)


@router.post("/folders/{folder_id}/add-test")
def add_test(request: Request, folder_id: str, fields: SentFields):
    store = request.app.state.store
    folder = folder_at(store, folder_id)
    situation = fields.one("situation")
    path, quote = fields.one("path"), fields.one("quote")

    def work():
        try:
            rule = {"path": path, "quote": quote} if path and quote else None
            suite.add(store, folder_id, situation, rule)
        except ValueError as error:
            return rendering.page(request, "add_test.html", active=folder_id, folder=folder, situation=situation,
                                  problem=str(error), status=422)  # fmt: skip
        return Landing(to.skill(folder_id, path) if path else to.folder(folder_id, said="asked"))

    return once(store, fields, to.folder(folder_id, "add-test"), work)


@router.post("/folders/{folder_id}/briefs/{brief_id}/{action}")
def brief_action(request: Request, folder_id: str, brief_id: int, action: str, fields: SentFields):
    """A test that couldn't be written: again, or leave it."""
    store = request.app.state.store
    if action not in ("again", "drop"):
        raise Refused("This is not one of our forms.", 404)
    act = suite.write_again if action == "again" else suite.drop
    return _do(request, folder_id, fields, lambda: act(store, folder_id, brief_id))
