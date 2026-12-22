"""How grading works, and how far the AI grader can be trusted."""

from fastapi import APIRouter

from evalcore import background, folders, grader, results
from evalcore.store import Store
from evalcore.web import rendering
from evalcore.web.pages import StoreOf
from evalcore.web.pages.tests import describe_regrading, grader_in_use

TO_CHECK = 10
PLACE = "the grader page"  # of the work in the background that it starts and shows
router = APIRouter()


@router.get("/grader")
def grader_overview(store: StoreOf):
    return grader_page(store)


def grader_page(store: Store, *, checked_grade: dict | None = None, status: int = 200):
    """`checked_grade` is a grade that somebody called wrong, with what is missing."""
    job = background.latest(store, PLACE)  # before what it changes
    checked = results.grader_stats(store)
    versions = grader.versions()
    current = grader_in_use()
    return rendering.page(
        "grader.html",
        status=status,
        checked_grade=checked_grade,
        job=job,
        regrading=_regrading(store),
        checked=checked,
        checked_by_version={one["version"]: one for one in checked["by_version"]},
        versions=versions[::-1],
        in_use=next((version for version in versions if version["id"] == current), None),
        scores=results.grader_scores(store),
        to_check=results.to_check(store, TO_CHECK),
        corrections=results.corrections(store),
    )


def _regrading(store: Store) -> dict | None:
    """The folders that have something to grade again, and the choices of the form."""
    choices, run_ids = [], []
    for folder in folders.list_all(store):
        version = results.latest_results(store, folder["id"])["version"]
        if found := results.gradable_runs(store, version["id"]):
            choices.append((folder["id"], folder["name"]))
            run_ids += found
    described = describe_regrading(store, run_ids)
    return described and {**described, "folders": choices}
