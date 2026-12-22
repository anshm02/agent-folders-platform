"""Drafting tests, and approving or deleting what was drafted."""

from fastapi import APIRouter

from evalcore import background, cases, drafting, folders, results, starting
from evalcore.drafting import DraftJobs
from evalcore.store import Store
from evalcore.web import addresses, lookup, rendering, run_form, words
from evalcore.web.pages import StoreOf
from evalcore.web.posting import (
    Landing,
    Notice,
    NoticeOf,
    Refused,
    SentBefore,
    SentFields,
    once,
    this_person,
    whole_number,
)

MOST_DRAFTS = 5  # more in one go were never tried
USUAL_DRAFTS = 3
router = APIRouter()


@router.get("/folders/{folder_id}/add-tests")
def ways_to_add(store: StoreOf, folder_id: str):
    return _ways_page(store, lookup.folder(store, folder_id))


def _ways_page(store: Store, folder: dict, problem: str | None = None, status: int = 200):
    return rendering.page(
        "add_tests.html",
        status=status,
        folder=folder,
        job=background.latest(store, DraftJobs.place(folder["id"])),
        numbers=[(n, words.count(n, "test")) for n in range(1, MOST_DRAFTS + 1)],
        usual=USUAL_DRAFTS,
        problems={"n": [problem]} if problem else {},
    )


@router.post("/folders/{folder_id}/draft-tests")
def draft(store: StoreOf, folder_id: str, fields: SentFields):
    folder = lookup.folder(store, folder_id)
    n = whole_number(fields.one("n"))
    if n is None or not 1 <= n <= MOST_DRAFTS:
        return _ways_page(store, folder, f"Choose a number from 1 to {MOST_DRAFTS}.", status=400)

    def work() -> Landing:
        DraftJobs(store).start(folder_id, n, None)
        return Landing(addresses.drafts(folder_id))

    return once(store, fields, addresses.folder(folder_id, "add-tests"), work)


# --- the drafts


@router.get("/folders/{folder_id}/drafts")
def all_drafts(store: StoreOf, folder_id: str, notice: NoticeOf):
    return _page(store, lookup.folder(store, folder_id), notice=notice)


def _page(store: Store, folder: dict, *, notice=None, refusal=None, problems=None, models=None, tries=None, status=200):
    job = background.latest(store, DraftJobs.place(folder["id"]))  # before what it changes
    drafts = cases.drafts(store, folder["id"])
    measured = results.latest_results(store, folder["id"])["models"]
    return rendering.page(
        "drafts.html",
        status=status,
        folder=folder,
        notice=notice,
        refusal=refusal,
        job=job,
        drafts=[{**case, "not_ready": cases.why_not_ready(store, case)} for case in drafts],
        seen_by_name=drafting.seen_by_name(store, drafts),
        live=folders.current_version(store, folder["id"]),
        problems=problems or {},
        model_choices=[(name, words.model(name)) for name in starting.models_to_offer(store, folder["id"])],
        measured={one["model"]: words.per_run(one) for one in measured if one["total"]},
        models=starting.usual_models(store, folder["id"]) if models is None else models,
        tries=str(starting.DEFAULT_TRIES) if tries is None else tries,
    )


@router.post("/folders/{folder_id}/drafts/{slug}/approve")
def approve(store: StoreOf, folder_id: str, slug: str, fields: SentFields):
    folder = lookup.folder(store, folder_id)

    def work() -> Landing:
        case = _as_seen(store, folder_id, slug, fields)
        cases.approve(store, case["id"], this_person(), case["version"])
        return Landing(addresses.drafts(folder_id), Notice(f"Approved: {case['doc']['title']}"))

    return _once_or_page(store, folder, fields, work)


@router.post("/folders/{folder_id}/drafts/{slug}/delete")
def delete(store: StoreOf, folder_id: str, slug: str, fields: SentFields):
    folder = lookup.folder(store, folder_id)

    def work() -> Landing:
        case = _as_seen(store, folder_id, slug, fields)
        cases.delete_draft(store, case["id"])
        return Landing(addresses.drafts(folder_id), Notice(f"Deleted: {case['doc']['title']}"))

    return _once_or_page(store, folder, fields, work)


def _as_seen(store: Store, folder_id: str, slug: str, fields: SentFields) -> dict:
    case = lookup.case(store, folder_id, slug)
    cases.check_unchanged(case, fields.one("seen"))
    return case


def _once_or_page(store: Store, folder: dict, fields: SentFields, work, **typed):
    """The Drafts page also says why something was refused."""
    try:
        return once(store, fields, addresses.drafts(folder["id"]), work)
    except SentBefore:
        raise  # its drafts may not be on the page any more
    except Refused as refusal:
        if refusal.status_code != 409:
            raise
        return _page(store, folder, refusal=refusal.detail, status=409, **typed)


@router.post("/folders/{folder_id}/approve-drafts")
def approve_all(store: StoreOf, folder_id: str, fields: SentFields):
    folder = lookup.folder(store, folder_id)

    def work() -> Landing:
        found = cases.approve_seen(store, folder_id, _seen(fields), this_person())
        return Landing(addresses.drafts(folder_id), _approved(found))

    return _once_or_page(store, folder, fields, work)


@router.post("/folders/{folder_id}/approve-and-run-drafts")
def approve_and_run(store: StoreOf, folder_id: str, fields: SentFields):
    folder = lookup.folder(store, folder_id)
    version = lookup.version(store, folder_id, fields.number("version"))  # the one that the page named
    models, tries = fields.all("models"), fields.one("tries")
    problems = run_form.problems_with_models(store, folder_id, models) | run_form.problems_with_tries(tries)
    if problems:
        return _page(store, folder, problems=problems, models=models, tries=tries, status=400)

    def work() -> Landing:
        found = cases.approve_seen(store, folder_id, _seen(fields), this_person())
        if not found["approved"]:
            left = [f"{one['title']}: {one['reason']}" for one in found["left"]]
            raise Refused("\n".join(["Nothing could be approved, so nothing runs.", *left]))
        choice = starting.Choice(version["id"], None, models, "all", found["approved"], int(tries))
        starting.start(store, folder_id, choice)
        notice = _approved(found)
        notice.link = ("See how the tests are doing", addresses.tests(folder_id))
        return Landing(addresses.drafts(folder_id), notice)

    return _once_or_page(store, folder, fields, work, models=models, tries=tries)


def _seen(fields: SentFields) -> list[tuple[str, str]]:
    """The drafts that were on the page, each with the hash of its content."""
    return [(slug, digest) for slug, _, digest in (pair.partition(":") for pair in fields.all("draft"))]


def _approved(found: dict) -> Notice:
    left = [f"{one['title']}: {one['reason']}" for one in found["left"]]
    text = f"{words.count(len(found['approved']), 'test')} approved." if found["approved"] else "No test was approved."
    return Notice(text + (" These were not approved:" if left else ""), left)
