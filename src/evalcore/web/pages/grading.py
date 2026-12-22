"""Saying that a grade is wrong or right, and grading again."""

from fastapi import APIRouter

from evalcore import background, cases, grader, grading, results
from evalcore.store import Store
from evalcore.web import addresses, lookup
from evalcore.web.pages import StoreOf
from evalcore.web.pages.grader import PLACE, grader_page
from evalcore.web.pages.runs import run_page
from evalcore.web.pages.tests import place_of_test, test_page
from evalcore.web.posting import NOT_A_FORM, Landing, Refused, SentFields, once

NEEDS_REASON = "Say why, so that others can follow it."
router = APIRouter()


@router.post("/grades/{grade_id}/review")
def review(store: StoreOf, grade_id: int, fields: SentFields):
    """A person's own grade, from a test's page or a run's page, to which it returns."""
    grade = lookup.grade(store, grade_id)
    verdict, why = fields.one("verdict"), fields.one("why")
    if verdict not in ("passed", "failed"):
        raise Refused(NOT_A_FORM, 400)
    typed = {"grade_id": grade_id, "verdict": verdict, "why": why}
    is_run_page = fields.one("from") == "run"
    page = addresses.run(grade["run_id"]) if is_run_page else _test_address(store, grade)
    if not why.strip():
        return _review_page(store, grade, is_run_page, {**typed, "problem": NEEDS_REASON}, status=400)

    def work() -> Landing:
        grading.review(store, grade_id, verdict == grade["verdict"], why.strip())
        return Landing(page)

    try:
        return once(store, fields, page, work)
    except Refused as refusal:
        if refusal.status_code != 409:
            raise
        return _review_page(store, grade, is_run_page, {**typed, "problem": refusal.detail}, status=409)


def _review_page(store: Store, grade: dict, is_run_page: bool, typed: dict, status: int):
    if is_run_page:
        return run_page(store, grade["run_id"], review=typed, status=status)
    case, version, run = _test_of(store, grade)
    folder = lookup.folder(store, run["folder_id"])
    return test_page(store, folder, case, run["model"], version, run["try_no"], review=typed, status=status)


def _test_address(store: Store, grade: dict) -> str:
    case, version, run = _test_of(store, grade)
    page = addresses.test(run["folder_id"], case["slug"], run["model"], version["number"], run["try_no"])
    return f"{page}#grade-{grade['id']}"


def _test_of(store: Store, grade: dict) -> tuple[dict, dict, dict]:
    run = lookup.run(store, grade["run_id"])
    case = cases.get(store, run["case_id"] or 0)
    if case is None:  # a session has no page of a test
        raise Refused(NOT_A_FORM, 400)
    return case, store.one("SELECT * FROM folder_versions WHERE id = ?", (run["version_id"],)), run


@router.post("/grades/{grade_id}/check")
def check(store: StoreOf, grade_id: int, fields: SentFields):
    """An answer to a question of the Grader page."""
    lookup.grade(store, grade_id)
    answer, why = fields.one("answer"), fields.one("why").strip()
    if answer not in ("right", "wrong"):
        raise Refused(NOT_A_FORM, 400)
    if answer == "wrong" and not why:
        return grader_page(store, checked_grade={"id": grade_id, "problem": NEEDS_REASON}, status=400)

    def work() -> Landing:
        grading.review(store, grade_id, answer == "right", why)
        return Landing("/grader#to-check")

    return once(store, fields, "/grader#to-check", work)


# --- grading again


@router.post("/folders/{folder_id}/tests/{slug}/regrade")
def regrade_test(store: StoreOf, folder_id: str, slug: str, fields: SentFields):
    lookup.folder(store, folder_id)
    case, model = lookup.case(store, folder_id, slug), lookup.tested_model(store, folder_id, fields.one("model"))
    version = lookup.version(store, folder_id, fields.number("version"))
    run_ids = results.gradable_runs(store, version["id"], case["id"], model)
    page = addresses.test(folder_id, slug, model, version["number"], fields.number("try"))
    return _regrade(store, fields, place_of_test(case, version, model), run_ids, "these tries", page)


@router.post("/grader/regrade")
def regrade_folder(store: StoreOf, fields: SentFields):
    """The tries that count on the folder's Tests page."""
    folder = lookup.folder(store, fields.one("folder"))
    version = results.latest_results(store, folder["id"])["version"]
    run_ids = results.gradable_runs(store, version["id"])
    return _regrade(store, fields, PLACE, run_ids, f"the results of {folder['name']}", "/grader")


def _regrade(store: Store, fields: SentFields, place: str, run_ids: list[str], what: str, page: str):
    chosen = fields.one("grader_version")
    if chosen not in [version["id"] for version in grader.usable_versions()]:
        raise Refused("This version of the grader can't be used.", 400)
    if not run_ids:
        raise Refused("There is nothing here that could be graded again.")

    def work() -> Landing:
        background.start(
            store, place, f"Grading {what} again with {chosen}",
            lambda: grading.regrade_or_fail(store, run_ids, chosen), uses=run_ids,
        )  # fmt: skip
        return Landing(page)

    return once(store, fields, page, work)
