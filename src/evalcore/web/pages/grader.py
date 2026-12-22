"""How grading works, and how far the AI grader can be trusted."""

from fastapi import APIRouter

from evalcore import grader, results
from evalcore.web import rendering
from evalcore.web.pages import StoreOf

TO_CHECK = 10
router = APIRouter()


@router.get("/grader")
def grader_page(store: StoreOf):
    checked = results.grader_stats(store)
    versions = grader.versions()
    current = _current()
    return rendering.page(
        "grader.html",
        checked=checked,
        checked_by_version={one["version"]: one for one in checked["by_version"]},
        versions=versions[::-1],
        in_use=next((version for version in versions if version["id"] == current), None),
        scores=results.grader_scores(store),
        to_check=results.to_check(store, TO_CHECK),
        corrections=results.corrections(store),
    )


def _current() -> str | None:
    try:
        return grader.current()
    except grader.GraderError:
        return None
