"""A folder's runs, and one run with its log and files."""

import os
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse

from evalcore import bundle, cases, results
from evalcore.web import lookup, rendering
from evalcore.web.pages import StoreOf, read_inbox
from evalcore.web.pages.tests import describe_setup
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
    run = lookup.run(store, run_id)
    result = results.run_result(store, run_id)
    folder = lookup.folder(store, run["folder_id"])
    view = RunView(store, run, result, folder)
    is_test = view.doc and not view.is_hand_run
    return rendering.page(
        "run.html",
        folder=folder,
        view=view,
        case=cases.get(store, run["case_id"] or run["checked_case_id"] or 0),
        doc=view.doc,
        criteria=result["grades"],
        setup=describe_setup(store, view.doc, view.version) if is_test else None,
    )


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
