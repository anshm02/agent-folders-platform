"""The results of a folder's tests, and one test with its tries."""

from typing import Annotated

from fastapi import APIRouter, Query

from evalcore import background, cases, estimates, folders, grader, jobs, results
from evalcore.store import Store
from evalcore.web import lookup, rendering, setup
from evalcore.web.pages import StoreOf
from evalcore.web.posting import NoticeOf
from evalcore.web.run_view import RunView

router = APIRouter()


@router.get("/folders/{folder_id}/tests")
def all_tests(store: StoreOf, folder_id: str, notice: NoticeOf, version: int | None = None):
    folder = lookup.folder(store, folder_id)
    if version is None:
        latest = results.latest_results(store, folder_id)
    else:
        chosen = lookup.version(store, folder_id, version)
        latest = {"version": chosen, "models": results.batch_summary(store, chosen["id"])}
    return rendering.page(
        "tests.html",
        folder=folder,
        notice=notice,
        live=folders.current_version(store, folder_id),
        version=latest["version"],
        models=latest["models"],
        last_run_at=results.last_test_at(store, latest["version"]["id"]),
        approved=cases.list_cases(store, folder_id, "approved"),
        batches=[{**one, **jobs.progress(store, one["id"])} for one in results.open_batches(store, folder_id)],
        drafts=results.drafts_waiting(store, folder_id),
        checked=results.grader_stats(store),
    )


@router.get("/folders/{folder_id}/tests/{slug}")
def one_test(
    store: StoreOf,
    folder_id: str,
    slug: str,
    notice: NoticeOf,
    model: str | None = None,
    version: int | None = None,
    number: Annotated[int | None, Query(alias="try")] = None,
):
    folder, case = lookup.folder(store, folder_id), lookup.case(store, folder_id, slug)
    if version is None:
        chosen = results.latest_version_of_test(store, folder_id, case["id"])
    else:
        chosen = lookup.version(store, folder_id, version)
    if model is not None:
        lookup.tested_model(store, folder_id, model)
    return test_page(store, folder, case, model, chosen, number, notice=notice)


def test_page(
    store: Store, folder: dict, case: dict, model: str | None, version: dict, number: int | None,
    *, notice: dict | None = None, review: dict | None = None, status: int = 200,
):  # fmt: skip
    """`review` is a person's grade as it was typed, with what is wrong with it."""
    model = model or next(iter(results.results_by_model(store, version["id"], case["id"])), None)
    job = background.latest(store, place_of_test(case, version, model))  # before what it changes
    by_model = results.results_by_model(store, version["id"], case["id"])
    result = by_model.pop(model, None)
    shown_try = _choose_try(result, number)
    view = None
    if shown_try:
        view = RunView(store, lookup.run(store, shown_try["run_id"]), shown_try, folder)
    doc = view.doc if view else case["doc"]
    regradable = results.gradable_runs(store, version["id"], case["id"], model) if model else []
    return rendering.page(
        "test.html",
        status=status,
        notice=notice,
        review=review,
        folder=folder,
        case=case,
        doc=doc,
        model=model,
        version=version,
        result=result,
        others=by_model,
        view=view,
        criteria=shown_try["grades"] if shown_try else results.ungraded_criteria(store, folder["id"], doc),
        setup=describe_setup(store, doc, version),
        job=job,
        regrading=describe_regrading(store, regradable),
    )


test_page.__test__ = False  # pytest would take it for a test


def place_of_test(case: dict, version: dict, model: str | None) -> str:
    """Of the work in the background that this page starts and shows."""
    return f"test {case['id']} with version {version['id']} on {model}"


def describe_regrading(store: Store, run_ids: list[str]) -> dict | None:
    """What the form needs for grading these runs again. None if there is nothing to grade."""
    versions = grader.usable_versions()
    if not run_ids or not versions:
        return None
    return {
        "tries": len(run_ids),
        "versions": [(one["id"], f"{one['id']}: {one['note']}" if one["note"] else one["id"]) for one in versions],
        "in_use": grader_in_use(),
        "last_cost": estimates.last_grading_cost(store, run_ids),
    }


def grader_in_use() -> str | None:
    try:
        return grader.current()
    except grader.GraderError:
        return None


def _choose_try(result: dict | None, number: int | None) -> dict | None:
    """The one asked for, or else the first that failed, since that is what people look for."""
    tries = result["tries"] if result else []
    if number is None:
        return next((one for one in tries if one["result"] == "failed"), tries[0] if tries else None)
    for one in tries:
        if one["try_no"] == number:
            return one
    raise lookup.not_found("This test has no try with that number.")


def describe_setup(store: Store, doc: dict, version: dict) -> dict:
    return {
        "files": setup.files(store, doc, store.path("versions", version["hash"])),
        "tables": setup.tables(doc),
        "answers": setup.fixed_answers(doc),
        "named_skill": setup.named_skill(doc),
        "timeout_ms": setup.timeout_ms(doc),
    }
