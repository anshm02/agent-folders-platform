"""The results of a folder's tests, and one test with its tries."""

from typing import Annotated

from fastapi import APIRouter, Query

from evalcore import cases, folders, jobs, results
from evalcore.store import Store
from evalcore.web import lookup, rendering, setup
from evalcore.web.pages import StoreOf
from evalcore.web.run_view import RunView

router = APIRouter()


@router.get("/folders/{folder_id}/tests")
def all_tests(store: StoreOf, folder_id: str, version: int | None = None):
    folder = lookup.folder(store, folder_id)
    if version is None:
        latest = results.latest_results(store, folder_id)
    else:
        chosen = lookup.version(store, folder_id, version)
        latest = {"version": chosen, "models": results.batch_summary(store, chosen["id"])}
    return rendering.page(
        "tests.html",
        folder=folder,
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
    model: str | None = None,
    version: int | None = None,
    number: Annotated[int | None, Query(alias="try")] = None,
):
    folder, case = lookup.folder(store, folder_id), lookup.case(store, folder_id, slug)
    if version is None:
        chosen = results.latest_version_of_test(store, folder_id, case["id"])
    else:
        chosen = lookup.version(store, folder_id, version)
    if model is not None and model not in results.models_used(store, folder_id):
        raise lookup.not_found("No test of this folder has run with that model.")
    by_model = results.results_by_model(store, chosen["id"], case["id"])
    model = model or next(iter(by_model), None)
    result = by_model.pop(model, None)
    shown_try = _choose_try(result, number)
    view = None
    if shown_try:
        view = RunView(store, lookup.run(store, shown_try["run_id"]), shown_try, folder)
    doc = view.doc if view else case["doc"]
    return rendering.page(
        "test.html",
        folder=folder,
        case=case,
        doc=doc,
        model=model,
        version=chosen,
        result=result,
        others=by_model,
        view=view,
        criteria=shown_try["grades"] if shown_try else results.ungraded_criteria(store, folder_id, doc),
        setup=describe_setup(store, doc, chosen),
    )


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
