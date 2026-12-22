"""The files of a folder version, to read only."""

from pathlib import PurePosixPath

from fastapi import APIRouter

from evalcore import folders
from evalcore.store import Store
from evalcore.web import addresses, content, lookup, rendering
from evalcore.web.pages import StoreOf

OPENED_FIRST = ("README.md", "SKILL.md")  # at the top of the folder, or else the first skill in it
router = APIRouter()


@router.get("/folders/{folder_id}/files")
@router.get("/folders/{folder_id}/files/{name:path}")
def read(store: StoreOf, folder_id: str, name: str = "", version: int | None = None):
    folder = lookup.folder(store, folder_id)
    chosen = lookup.version(store, folder_id, version)
    root = lookup.version_root(store, chosen)
    names = folders.files(root)
    if name and name not in names:
        raise lookup.not_found(f"There is no such file in v{chosen['number']} of this folder.")

    def link_to(target: str) -> str | None:
        found = content.beside(name, target)
        return addresses.file(folder_id, found, version) if found in names else None

    name = name or _opened_first(names)
    return rendering.page(
        "files.html",
        folder=folder,
        live=folders.current_version(store, folder_id),
        chosen=chosen,
        asked_version=version,
        versions=_with_address(store, folder_id, name),
        tree=_tree(names),
        name=name,
        file=content.show(name, root / name, link_to) if name else None,
    )


def _opened_first(names: list[str]) -> str:
    skills = [name for name in names if name.endswith("/SKILL.md")]
    return next((name for name in [*OPENED_FIRST, *skills] if name in names), "")


def _with_address(store: Store, folder_id: str, name: str) -> list[dict]:
    """Each version, with the address of this file in it, or of all its files if it doesn't have this one."""
    versions = folders.versions(store, folder_id)
    for version in versions:
        has_file = name and (store.path("versions", version["hash"]) / name).is_file()
        number = version["number"]
        version["address"] = addresses.file(folder_id, name, number) if has_file else addresses.files(folder_id, number)
    return versions


def _tree(names: list[str]) -> dict:
    """{folder: its own tree, file: its whole path}"""
    tree: dict = {}
    for name in names:
        *parents, last = PurePosixPath(name).parts
        place = tree
        for parent in parents:
            place = place.setdefault(parent, {})
        place[last] = name
    return tree
