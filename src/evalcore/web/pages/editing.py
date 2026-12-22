"""Writing a test and changing one."""

from fastapi import APIRouter

from evalcore import cases, drafting
from evalcore.store import Store
from evalcore.web import addresses, lookup, rendering, test_form, words
from evalcore.web.pages import StoreOf
from evalcore.web.posting import Landing, Notice, Refused, SentFields, once
from evalcore.web.test_form import TestForm

NOT_IN_FORM = {"workspace": "its workspace", "start": "how it started"}  # what a test has that can't be changed here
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

    try:
        return once(store, fields, addresses.folder(folder_id, "write-test"), work)
    except Refused as refusal:
        return _page(store, folder, form, {"": [refusal.detail]}, status=409)


@router.get("/folders/{folder_id}/tests/{slug}/edit")
def edit(store: StoreOf, folder_id: str, slug: str):
    folder, case = lookup.folder(store, folder_id), _editable(store, folder_id, slug)
    return _page(store, folder, test_form.shown(store, case["doc"]), case=case)


@router.post("/folders/{folder_id}/tests/{slug}/edit")
def save(store: StoreOf, folder_id: str, slug: str, fields: SentFields):
    folder = lookup.folder(store, folder_id)
    if fields.one("add"):
        return _save(store, folder, slug, fields)
    try:
        return once(store, fields, addresses.edit_test(folder_id, slug), lambda: _save(store, folder, slug, fields))
    except Refused as refusal:
        return _save(store, folder, slug, fields, refusal.detail)


def _save(store: Store, folder: dict, slug: str, fields: SentFields, refusal: str | None = None):
    """Store the changes, or show the form again. `opened` is the content that the form was filled from, `seen` the
    newest that the person has seen. Both are hashes, since another test can have this address by now."""
    case = cases.find(store, folder["id"], slug)
    before = cases.with_hash(store, case["id"], fields.one("opened")) if case else None
    if before is None or case["status"] == "retired" or case["source"] == cases.RUN_CHECKS:
        return _save_as_new(store, folder, fields)
    form = test_form.typed(fields, before["doc"])
    is_changed = case["hash"] != fields.one("seen")
    newer = _what_differs(store, case, form) if is_changed else None
    versions = {"case": case, "opened": before["hash"], "newer": newer}
    if _asks_for_a_row(fields, form):
        return _page(store, folder, form, **versions)
    found = test_form.to_doc(store, form, before["doc"], folder["config"])
    if refusal is not None or found.problems:
        problems = {**found.problems, "": [refusal]} if refusal is not None else found.problems
        return _page(store, folder, form, problems, status=400, **versions)
    if is_changed and found.doc != case["doc"]:
        return _page(store, folder, form, status=409, **versions)
    _store_files(store, found)
    saved = cases.save(store, folder["id"], found.doc, source="hand", case_id=case["id"])
    return _after_saving(folder["id"], saved, is_new=saved["hash"] != case["hash"])


def _what_differs(store: Store, case: dict, form: TestForm) -> list[tuple[str, str | None]]:
    return test_form.differences(test_form.shown(store, case["doc"]), form)


def _save_as_new(store: Store, folder: dict, fields: SentFields):
    """The test is gone, but what was typed isn't: it comes back as a new test."""
    form = test_form.typed(fields, {})
    lost = test_form.detach(form)
    text = "The test that you opened was deleted meanwhile. Here is what you typed. You can save it as a new test."
    not_kept = [NOT_IN_FORM[name] for name in fields.all("has") if name in NOT_IN_FORM]
    if not_kept:
        text += f" Not kept: {' and '.join(not_kept)}."
    if lost:
        text += f" These files have to be added again: {', '.join(lost)}."
    return _page(store, folder, form, {"": [text]}, status=404)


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


def _page(store: Store, folder: dict, form: TestForm, problems=None, *, case=None, opened=None, newer=None,
          status: int = 200):  # fmt: skip
    return rendering.page(
        "edit_test.html",
        status=status,
        folder=folder,
        form=form,
        case=case,
        not_ready=cases.why_not_ready(store, case) if case and case["status"] == "draft" else None,
        opened=opened or (case and case["hash"]),
        newer=newer,
        not_in_form=[name for name in NOT_IN_FORM if case and case["doc"].get(name)],
        problems=problems or {},
        stages=[(stage["id"], stage.get("title") or stage["id"]) for stage in folder["config"].get("stages") or []],
        rule_choices=[(name, label) for name, (label, _) in words.RULES.items()],
    )
