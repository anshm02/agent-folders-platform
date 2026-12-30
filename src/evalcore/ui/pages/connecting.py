"""Connecting a folder, and sending it again after it changed. The page's script sends the files."""

import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException

from evalcore import standing
from evalcore.drafting import guide
from evalcore.ui import addresses as to
from evalcore.ui import rendering, uploads
from evalcore.ui.pages import folder_at

router = APIRouter()
NOT_READABLE = "The browser didn’t send this folder as we expected. Reload the page and try again."


@router.get("/connect")
def connect_page(request: Request):
    return rendering.page(request, "connect.html", folder=None, active="connect")


@router.post("/connect")
async def connect(request: Request):
    store = request.app.state.store
    try:
        folder, is_new = uploads.connect(store, await _files_of(request))
    except ValueError as error:
        return _problem(error)
    if is_new:
        guide.start(store, folder["id"])
    return JSONResponse({"go": to.folder(folder["id"])})


@router.get("/folders/{folder_id}/update")
def update_page(request: Request, folder_id: str):
    return rendering.page(request, "connect.html", folder=folder_at(request.app.state.store, folder_id), active=folder_id)


@router.post("/folders/{folder_id}/update")
async def update(request: Request, folder_id: str):
    store = request.app.state.store
    folder = folder_at(store, folder_id)
    try:
        is_changed = uploads.update(store, folder, await _files_of(request), is_sure="sure" in request.query_params)
    except uploads.Unsure as doubt:
        return JSONResponse({"question": str(doubt)}, 409)
    except ValueError as error:
        return _problem(error)
    if is_changed or not guide.is_current(store, folder_id, guide.get(store, folder_id)):
        standing.take_up_change(store, folder_id)
    return JSONResponse({"go": to.folder(folder_id, said="updated" if is_changed else "same")})


async def _files_of(request: Request) -> dict[str, bytes]:
    """The contents of the sent files, by their paths. Browsers cut the path from a file's name, so a list has them."""
    try:
        async with request.form(max_files=uploads.MOST_FILES + 1) as form:
            sent = [one for one in form.getlist("file") if isinstance(one, UploadFile)]
            paths = json.loads(str(form.get("paths")))
            if not isinstance(paths, list) or len(paths) != len(sent) or not all(isinstance(one, str) for one in paths):
                raise ValueError(NOT_READABLE)
            return {path.strip("/"): await file.read() for path, file in zip(paths, sent, strict=True)}
    except json.JSONDecodeError as error:
        raise ValueError(NOT_READABLE) from error
    except HTTPException as error:  # what Starlette makes of a form that it can't read
        raise ValueError(uploads.TOO_MANY if "Too many files" in error.detail else NOT_READABLE) from error


def _problem(error: ValueError) -> JSONResponse:
    return JSONResponse({"problem": str(error)}, 400)
