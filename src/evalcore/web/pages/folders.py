"""All folders, one folder's overview, and its history."""

import json
import re
from pathlib import Path

from fastapi import APIRouter, Depends

from evalcore import folders, results, workspace
from evalcore.store import Store
from evalcore.web import addresses, lookup, rendering
from evalcore.web.pages import StoreOf, read_inbox
from evalcore.web.posting import Landing, Notice, NoticeOf, SentFields, once

RECENT_VERSIONS = 5
SOURCE_LINE = re.compile(r"- (Repo|Path|Commit|License): *(.+)")
router = APIRouter(dependencies=[Depends(read_inbox)])


@router.get("/")
def home(store: StoreOf):
    return rendering.page("home.html", folders=[_in_short(store, folder) for folder in folders.list_all(store)])


def _in_short(store: Store, folder: dict) -> dict:
    return {
        **folder,
        "live": folders.current_version(store, folder["id"]),
        "latest": results.latest_results(store, folder["id"]),
        "last_run_at": results.last_run_at(store, folder["id"]),
        "hand_runs": results.hand_runs(store, folder["id"]),
    }


@router.get("/folders/{folder_id}")
def overview(store: StoreOf, folder_id: str, notice: NoticeOf):
    folder = lookup.folder(store, folder_id)
    live = lookup.version(store, folder_id, None)
    root = lookup.version_root(store, live)
    own_versions = [version for version in folders.versions(store, folder_id) if not version["from_copy"]]
    return rendering.page(
        "overview.html",
        notice=notice,
        folder=_in_short(store, folder),
        about=folders.describe(root),
        source=_source(folder),
        tools=folder["config"].get("tools") or {},
        left_out=workspace.left_out(root),
        versions=own_versions[:RECENT_VERSIONS],
    )


@router.post("/folders/{folder_id}/look-for-changes")
def look_for_changes(store: StoreOf, folder_id: str, fields: SentFields):
    lookup.folder(store, folder_id)
    page = addresses.folder(folder_id)
    return once(store, fields, page, lambda: Landing(page, _what_changed(store, folder_id)))


def _what_changed(store: Store, folder_id: str) -> Notice:
    try:
        version = folders.look_for_changes(store, folder_id)
    except ValueError as error:
        return Notice(str(error))
    if version is None:
        return Notice("Nothing changed since the live version.")
    return Notice(f"v{version['number']} is now the live version. Changed:", json.loads(version["files_changed"]))


def _source(folder: dict) -> dict[str, str]:
    """What SOURCE.md next to the folder says about where it is from."""
    record = Path(folder["path"]).parent / "SOURCE.md"
    try:
        text = record.read_text(errors="replace")
    except OSError:
        return {}
    return {name: value.strip().strip("`") for name, value in SOURCE_LINE.findall(text)}


@router.get("/folders/{folder_id}/history")
def history(store: StoreOf, folder_id: str):
    folder = lookup.folder(store, folder_id)
    versions = folders.versions(store, folder_id)
    own = [version for version in versions if not version["from_copy"]]
    before = {version["id"]: older for version, older in zip(own, own[1:], strict=False)}
    return rendering.page(
        "history.html",
        folder=folder,
        live=own[0],
        versions=[
            {
                **version,
                "files": json.loads(version["files_changed"] or "[]"),
                "models": results.batch_summary(store, version["id"]),
                "before": before.get(version["id"]),
            }
            for version in versions
        ],
    )
