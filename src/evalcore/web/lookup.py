"""What an address names. Anything unknown gives a 404 page. Paths are looked up in the list of the folder's files,
so none can lead out of it."""

from pathlib import Path

from fastapi import HTTPException

from evalcore import cases, folders, measures, results
from evalcore.store import Store


def not_found(what: str) -> HTTPException:
    return HTTPException(404, what)


def no_permission(what: str) -> HTTPException:
    return HTTPException(403, f"{what} can't be read, because this app has no permission to open it.")


def folder(store: Store, folder_id: str) -> dict:
    found = folders.get(store, folder_id)
    if found is None:
        raise not_found("There is no folder at this address.")
    return found


def version(store: Store, folder_id: str, number: int | None) -> dict:
    """The version with the number that people see, or the live one."""
    if number is None:
        return folders.current_version(store, folder_id)
    for row in folders.versions(store, folder_id):
        if row["number"] == number:
            return row
    raise not_found("This folder has no version with that number.")


def version_root(store: Store, row: dict) -> Path:
    """The stored copy."""
    root = store.path("versions", row["hash"])
    if not root.is_dir():
        raise not_found(f"The stored copy of v{row['number']} is not there any more.")
    return root


def case(store: Store, folder_id: str, slug: str) -> dict:
    found = cases.find(store, folder_id, slug)
    if found is None or found["source"] == cases.RUN_CHECKS:
        raise not_found("This folder has no test at this address.")
    return found


def tested_model(store: Store, folder_id: str, name: str) -> str:
    if name not in results.models_used(store, folder_id):
        raise not_found("No test of this folder has run with that model.")
    return name


def run(store: Store, run_id: str) -> dict:
    found = store.one("SELECT * FROM runs WHERE id = ?", (run_id,))
    if found is None:
        raise not_found("There is no run at this address.")
    return measures.usable(found)


def batch(store: Store, folder_id: str, batch_id: int) -> dict:
    found = store.one("SELECT * FROM batches WHERE id = ? AND folder_id = ?", (batch_id, folder_id))
    if found is None:
        raise not_found("There are no such test runs in this folder.")
    return found


def grade(store: Store, grade_id: int) -> dict:
    found = store.one("SELECT * FROM grades WHERE id = ?", (grade_id,))
    if found is None:
        raise not_found("There is no such grade.")
    return found
