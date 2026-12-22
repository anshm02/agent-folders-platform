"""Two versions of a folder: how the files differ, and what that did to the tests."""

from fastapi import APIRouter

from evalcore import folders, results
from evalcore.store import Store
from evalcore.web import content, lookup, rendering, words
from evalcore.web.pages import StoreOf

router = APIRouter()


@router.get("/folders/{folder_id}/compare")
def compare(store: StoreOf, folder_id: str, base: int | None = None, new: int | None = None, model: str | None = None):
    folder = lookup.folder(store, folder_id)
    versions = folders.versions(store, folder_id)
    after = lookup.version(store, folder_id, new)
    before = lookup.version(store, folder_id, base) if base is not None else _own_version_before(versions, after)
    models = results.models_used(store, folder_id)
    if model is None:
        model = _model_of_both(store, before, after) or next(iter(models), None)
    else:
        lookup.tested_model(store, folder_id, model)
    return rendering.page(
        "compare.html",
        folder=folder,
        before=before,
        after=after,
        version_choices=[(one["number"], f"v{one['number']}") for one in versions],
        model_choices=[(name, words.model(name)) for name in models],
        model=model,
        tests=results.compare(store, before["id"], after["id"], model) if model else None,
        files=_differences(store, before, after),
    )


def _own_version_before(versions: list[dict], after: dict) -> dict:
    """`versions` has the newest first. The first version is compared with itself."""
    older = (one for one in versions if one["number"] < after["number"] and not one["from_copy"])
    return next(older, after)


def _model_of_both(store: Store, before: dict, after: dict) -> str | None:
    tried = [{one["model"] for one in results.batch_summary(store, side["id"])} for side in (before, after)]
    return min(tried[0] & tried[1], default=None)


def _differences(store: Store, before: dict, after: dict) -> list[content.Difference]:
    old_root, new_root = (lookup.version_root(store, version) for version in (before, after))
    old_names, new_names = set(folders.files(old_root)), set(folders.files(new_root))
    return [
        content.difference(
            name, old_root / name if name in old_names else None, new_root / name if name in new_names else None
        )
        for name in folders.changed_files(store, before["hash"], after["hash"])
    ]
