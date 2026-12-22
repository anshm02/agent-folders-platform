"""A folder's runs, and one run with its log and files."""

import os
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse

from evalcore import background, bundle, cases, drafting, grading, results
from evalcore.store import Store
from evalcore.web import addresses, lookup, rendering
from evalcore.web.pages import StoreOf, read_inbox
from evalcore.web.pages.tests import describe_setup
from evalcore.web.posting import NOT_A_FORM, Landing, Refused, SentFields, once
from evalcore.web.run_view import RunView

LAST_PAGE = 100_000
router = APIRouter(dependencies=[Depends(read_inbox)])


@router.get("/folders/{folder_id}/runs")
def all_runs(
    store: StoreOf,
    folder_id: str,
    show: Literal["all", "hand", "tests", "errors"] = "all",
    page: Annotated[int, Query(ge=1, le=LAST_PAGE)] = 1,
):
    folder = lookup.folder(store, folder_id)
    found = results.list_runs(store, folder_id, show, page)
    return rendering.page("runs.html", folder=folder, show=show, page=page, **found)


@router.get("/runs/{run_id}")
def one_run(store: StoreOf, run_id: str):
    return run_page(store, run_id)


def run_page(store: Store, run_id: str, *, review: dict | None = None, status: int = 200):
    """`review` is a person's grade as it was typed, with what is wrong with it."""
    job = background.latest(store, _place(run_id))  # before what it changes
    run = lookup.run(store, run_id)
    result = results.run_result(store, run_id)
    folder = lookup.folder(store, run["folder_id"])
    view = RunView(store, run, result, folder)
    is_test = view.doc and not view.is_hand_run
    return rendering.page(
        "run.html",
        status=status,
        review=review,
        job=job,
        tests_to_check_with=_approved(store, folder["id"]) if view.is_hand_run else [],
        folder=folder,
        view=view,
        case=cases.get(store, run["case_id"] or run["checked_case_id"] or 0),
        doc=view.doc,
        criteria=result["grades"],
        setup=describe_setup(store, view.doc, view.version) if is_test else None,
    )


def _approved(store: Store, folder_id: str) -> list[tuple[str, str]]:
    return [(case["slug"], case["doc"]["title"]) for case in cases.list_cases(store, folder_id, "approved")]


def _place(run_id: str) -> str:
    """Of the work in the background that a run's page starts and shows."""
    return f"run {run_id}"


# --- what a person does with a run


@router.post("/runs/{run_id}/check")
def check(store: StoreOf, run_id: str, fields: SentFields):
    run = _own_session(store, run_id)
    case = cases.find(store, run["folder_id"], fields.one("test"))
    if case is None or case["status"] != "approved":
        raise Refused(NOT_A_FORM, 400)
    task = f"Checking this session with the test “{case['doc']['title']}”"
    return _in_background(store, fields, run_id, task, lambda: grading.check_run(store, run_id, case["id"]))


@router.post("/runs/{run_id}/make-checks")
def make_checks(store: StoreOf, run_id: str, fields: SentFields):
    _own_session(store, run_id)
    task = "Making checks for this session, and checking it with them"
    return _in_background(store, fields, run_id, task, lambda: grading.check_by_itself(store, run_id))


@router.post("/runs/{run_id}/turn-into-test")
def turn_into_test(store: StoreOf, run_id: str, fields: SentFields):
    run = lookup.run(store, run_id)

    def draft(with_checks: bool) -> str:
        case = drafting.case_from_run(store, run_id, with_checks)
        return addresses.edit_test(run["folder_id"], case["slug"])

    if fields.one("with_checks"):
        task = "Turning this run into a test"
        return _in_background(store, fields, run_id, task, lambda: {"draft": draft(with_checks=True)})
    return once(store, fields, addresses.run(run_id), lambda: Landing(draft(with_checks=False)))


def _own_session(store: Store, run_id: str) -> dict:
    run = lookup.run(store, run_id)
    if run["kind"] != "hand":
        raise Refused("Only your own sessions can be checked. This run belongs to a test already.")
    return run


def _in_background(store: Store, fields: SentFields, run_id: str, task: str, work: Callable[[], dict | None]):
    def start() -> Landing:
        background.start(store, _place(run_id), task, work)
        return Landing(addresses.run(run_id))

    return once(store, fields, addresses.run(run_id), start)


# --- its files


@router.get("/runs/{run_id}/log")
def full_log(store: StoreOf, run_id: str):
    """As it was recorded, a JSON object on each line."""
    path = store.path("runs", lookup.run(store, run_id)["id"], "raw.jsonl")
    if not path.is_file():
        raise lookup.not_found("There is no log of this run.")
    return _file(path, "The log of this run", "text/plain")


@router.get("/runs/{run_id}/files/{name:path}")
def run_file(store: StoreOf, run_id: str, name: str):
    """To save. A browser must never open what an agent wrote as a page of this app."""
    path = bundle.output_files(store.path("runs", lookup.run(store, run_id)["id"])).get(name)
    if path is None:
        raise lookup.not_found("This run made no such file.")
    return _file(path, "This file", "application/octet-stream", filename=path.name)


def _file(path: Path, what: str, media_type: str, filename: str | None = None) -> FileResponse:
    if not os.access(path, os.R_OK):
        raise lookup.no_permission(what)
    return FileResponse(path, media_type=media_type, filename=filename)
