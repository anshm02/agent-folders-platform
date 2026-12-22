"""The app: its pages, its static files and its error pages."""

from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from evalcore.store import Store
from evalcore.web import posting, rendering, security
from evalcore.web.pages import compare, drafts, editing, files, folders, grader, grading, running, runs, tests

NOTHING_HERE = "There is nothing at this address."


def create_app(store: Store, worker=None) -> FastAPI:
    """The caller starts and stops the worker, and stops what pages have started (`background.stop`)."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.worker = store, worker
    for page in (folders, files, tests, runs, compare, grader, running, drafts, editing, grading):
        app.include_router(page.router)
    app.mount("/static", StaticFiles(directory=rendering.STATIC), name="static")
    app.add_middleware(security.Guard)
    app.add_exception_handler(HTTPException, _refused)
    app.add_exception_handler(posting.SentBefore, _sent_before)
    app.add_exception_handler(RequestValidationError, _unreadable_address)
    app.add_exception_handler(Exception, _broken)
    return app


def _refused(request: Request, error: HTTPException) -> HTMLResponse:
    is_ours = error.detail != HTTPStatus(error.status_code).phrase  # what Starlette itself says
    return rendering.page(
        "error.html",
        status=error.status_code,
        message=error.detail if is_ours else NOTHING_HERE,
        was_sent=request.method == "POST",
    )


def _sent_before(request: Request, error: posting.SentBefore) -> HTMLResponse:
    return rendering.page(
        "sent_before.html",
        status=error.status_code,
        message=error.detail,
        address=request.url.path,
        fields=[(name, value) for name in error.fields if name != "key" for value in error.fields.all(name)],
    )


def _unreadable_address(request: Request, error: RequestValidationError) -> HTMLResponse:
    return rendering.page("error.html", status=404, message=NOTHING_HERE, was_sent=False)


def _broken(request: Request, error: Exception) -> HTMLResponse:
    """Starlette logs the error. This answer doesn't pass through `Guard`."""
    message = "This page couldn't be built, which is a mistake in the app. The terminal says more."
    return rendering.page("error.html", status=500, headers=security.HEADERS, message=message, was_sent=False)
