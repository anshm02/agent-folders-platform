"""Writing a test and changing one."""

from fastapi import APIRouter

from evalcore import cases, drafting
from evalcore.store import Store
from evalcore.web import addresses, lookup, rendering, test_form, words
from evalcore.web.pages import StoreOf
from evalcore.web.posting import NOT_A_FORM, Landing, Notice, Refused, SentFields, once
from evalcore.web.test_form import TestForm

router = APIRouter()


@router.get("/folders/{folder_id}/write-test")
def write(store: StoreOf, folder_id: str):
    folder = lookup.folder(store, folder_id)
    return _page(store, folder, test_form.shown(store, _empty_test(store, folder_id)))


def _empty_test(store: Store, folder_id: str) -> dict:
    """It already checks that the folder is used, because every test must."""
    try:
        used = drafting.read_folder(store, folder_id).skill_rule()
    except drafting.DraftingError as error:
        raise Refused(str(error)) from error
    return {"id": "test", "title": "", "prompt": "", "expected": "", "criteria": [used]}


@router.post("/folders/{folder_id}/write-test")
def add(store: StoreOf, folder_id: str, fields: SentFields):
    folder = lookup.folder(store, folder_id)
    was = _empty_test(store, folder_id)
    form = test_form.typed(fields, was)
    if _asks_for_a_row(fields, form):
        return _page(store, folder, form)
    found = test_form.to_doc(store, form, was, folder["config"])
    if found.problems:
        return _page(store, folder, form, found.problems, status=400)

    def work() -> Landing:
        _store_files(store, found)
        doc = {**found.doc, "id": cases.slug_of(found.doc["title"])}
        cases.add(store, folder_id, doc, source="hand")
        return Landing(addresses.drafts(folder_id), Notice("Saved as a draft. Approve it when it is ready."))

    return once(store, fields, work)


@router.get("/folders/{folder_id}/tests/{slug}/edit")
def edit(store: StoreOf, folder_id: str, slug: str):
    folder, case = lookup.folder(store, folder_id), _editable(store, folder_id, slug)
    return _page(store, folder, test_form.shown(store, case["doc"]), case=case)


@router.post("/folders/{folder_id}/tests/{slug}/edit")
def save(store: StoreOf, folder_id: str, slug: str, fields: SentFields):
    """`opened` is the version that the form was filled from, `version` the newest one that the person has seen."""
    folder, case = lookup.folder(store, folder_id), _editable(store, folder_id, slug)
    opened, version = fields.number("opened"), fields.number("version")
    before = cases.get(store, case["id"], opened)
    if before is None:
        raise Refused(NOT_A_FORM, 400)
    form = test_form.typed(fields, before["doc"])
    versions = {"case": case, "opened": opened, "version": version}
    if _asks_for_a_row(fields, form):
        return _page(store, folder, form, **versions)
    found = test_form.to_doc(store, form, before["doc"], folder["config"])
    if found.problems:
        return _page(store, folder, form, found.problems, status=400, **versions)

    def work() -> Landing:
        _store_files(store, found)
        saved = cases.save(store, folder_id, found.doc, source="hand", case_id=case["id"], seen=version)
        return _after_saving(folder_id, saved, is_new=saved["version"] != version)

    try:
        return once(store, fields, work)
    except Refused as refusal:
        newest = cases.get(store, case["id"])
        if newest["version"] == version:
            return _page(store, folder, form, {"": [refusal.detail]}, status=400, **versions)
        versions["version"] = newest["version"]  # so that saving once more replaces it
        return _page(store, folder, form, status=409, newer=newest["doc"], **versions)


def _editable(store: Store, folder_id: str, slug: str) -> dict:
    case = lookup.case(store, folder_id, slug)
    if case["status"] == "retired":
        raise lookup.not_found("This test was deleted, so it can't be changed any more.")
    return case


def _asks_for_a_row(fields: SentFields, form: TestForm) -> bool:
    asked = fields.one("add")
    if asked == "file":
        form.add_file()
    elif asked == "check":
        form.add_check()
    return bool(asked)


def _store_files(store: Store, found: test_form.Result) -> None:
    for name, data in found.contents:
        cases.add_file(store, name, data)


def _after_saving(folder_id: str, case: dict, is_new: bool) -> Landing:
    if case["status"] == "draft":
        text = "Saved. Approve it when it is ready." if is_new else "Nothing was changed."
        return Landing(addresses.drafts(folder_id), Notice(f"{case['doc']['title']}: {text}"))
    text = "Saved. The results below are of the test as it was. Run it again to see how it does now."
    return Landing(addresses.test(folder_id, case["slug"]), Notice(text if is_new else "Nothing was changed."))


def _page(store: Store, folder: dict, form: TestForm, problems=None, *, case=None, opened=None, version=None,
          newer=None, status: int = 200):  # fmt: skip
    current = case["version"] if case else None
    return rendering.page(
        "edit_test.html",
        status=status,
        folder=folder,
        form=form,
        case=case,
        not_ready=cases.why_not_ready(store, case) if case and case["status"] == "draft" else None,
        opened=opened or current,
        version=version or current,
        newer=newer,
        problems=problems or {},
        stages=[(stage["id"], stage.get("title") or stage["id"]) for stage in folder["config"].get("stages") or []],
        rule_choices=[(name, label) for name, (label, _) in words.RULES.items()],
    )
