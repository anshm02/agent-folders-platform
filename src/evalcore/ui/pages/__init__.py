"""What each address answers."""

from fastapi import HTTPException, Request

from evalcore import approvals, cases, folders
from evalcore.store import Store
from evalcore.ui import person


def not_found(what: str) -> HTTPException:
    return HTTPException(404, what)


def folder_at(store: Store, folder_id: str) -> dict:
    found = folders.get(store, folder_id)
    if found is None:
        raise not_found("This folder isn’t connected.")
    return found


def test_at(store: Store, folder_id: str, slug: str) -> dict:
    found = cases.find(store, folder_id, slug)
    if found is None or found["source"] == cases.RUN_CHECKS:
        raise not_found("This folder has no such test.")
    if found["status"] == "retired":
        raise not_found("This test was removed.")
    return found


test_at.__test__ = False  # pytest would take it for a test


def person_of(request: Request) -> str:
    return approvals.person_here(request.app.state.store, person.of_this_computer())
