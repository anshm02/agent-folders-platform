"""The app: its pages, its static files and its error pages."""

import logging
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp

from evalcore import background
from evalcore.store import Store
from evalcore.ui import rendering
from evalcore.ui.pages import asking, connecting, folder, home, reading, testing
from evalcore.web import posting, security

NOTHING_HERE = "There is nothing here."
BROKEN = "This page has a mistake in it. The terminal that runs the app says more."
log = logging.getLogger(__name__)


def create_app(store: Store, worker=None) -> FastAPI:
    """The caller starts and stops the worker, and stops what pages have started (`background.stop`)."""
    background.open_again()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.worker = store, worker
    for page in (home, connecting, folder, testing, reading, asking):
        app.include_router(page.router)
    app.mount("/static", StaticFiles(directory=rendering.STATIC), name="static")
    app.add_middleware(security.Guard, refusal=_refusal)
    app.add_exception_handler(HTTPException, _refused)
    app.add_exception_handler(posting.SentBefore, _sent_before)
    app.add_exception_handler(RequestValidationError, _unreadable_address)
    app.add_exception_handler(Exception, _broken)
    return app


def _error(status: int, message: str, back: str | None = None, headers: dict | None = None) -> HTMLResponse:
    title = "This page isn’t here" if status == 404 else "That didn’t work"
    return rendering.bare("error.html", status=status, headers=headers, title=title, message=message, back=back)


def _refusal(status: int, message: str) -> ASGIApp:
    return _error(status, message)


def _refused(request: Request, error: HTTPException) -> HTMLResponse:
    is_ours = error.detail != HTTPStatus(error.status_code).phrase  # what Starlette itself says
    return _error(error.status_code, error.detail if is_ours else NOTHING_HERE)


def _sent_before(request: Request, error: posting.SentBefore) -> HTMLResponse:
    return _error(error.status_code, "You sent this already, with something else in it. Nothing was done this time.",
                  error.page)  # fmt: skip


def _unreadable_address(request: Request, error: RequestValidationError) -> HTMLResponse:
    return _error(404, NOTHING_HERE)


def _broken(request: Request, error: Exception) -> HTMLResponse:
    """Starlette logs the error. This answer doesn't pass through `Guard`."""
    return _error(500, BROKEN, headers=security.HEADERS)
