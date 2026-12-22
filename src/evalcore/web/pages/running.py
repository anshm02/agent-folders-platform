"""Starting test runs and stopping them."""

from fastapi import APIRouter

from evalcore import cases, folders, runqueue, starting
from evalcore.starting import Choice
from evalcore.store import Store
from evalcore.web import addresses, lookup, rendering, run_form, words
from evalcore.web.pages import StoreOf
from evalcore.web.posting import Landing, Notice, QueryFields, Refused, SentFields, go_to, once
from evalcore.web.run_form import RunForm

router = APIRouter()


@router.get("/folders/{folder_id}/run-tests")
def ask(store: StoreOf, folder_id: str, fields: QueryFields):
    """Also with the choices in the address, to see what they would take."""
    folder = lookup.folder(store, folder_id)
    if "tries" in fields:
        form = run_form.typed(fields)
        return _page(store, folder, form, run_form.choice_of(store, folder_id, form)[1])
    case = cases.find(store, folder_id, fields.one("test"))
    is_chosen = case and case["status"] == "approved"
    return _page(store, folder, run_form.opened(store, folder_id, case if is_chosen else None))


@router.post("/folders/{folder_id}/run-tests")
def start(store: StoreOf, folder_id: str, fields: SentFields):
    folder = lookup.folder(store, folder_id)
    form = run_form.typed(fields)

    def work():
        choice, problems = run_form.choice_of(store, folder_id, form)
        if problems:
            return _page(store, folder, form, problems, status=400)
        starting.start(store, folder_id, choice)
        return Landing(addresses.tests(folder_id), _comparison(folder_id, form))

    try:
        return once(store, fields, addresses.run_tests(folder_id), work)
    except Refused as refusal:
        return _page(store, folder, form, {"": [refusal.detail]}, status=400)


def _comparison(folder_id: str, form: RunForm) -> Notice | None:
    if not form.also:
        return None
    link = f"Compare v{form.also} with v{form.version}"
    address = addresses.compare(folder_id, int(form.also), int(form.version), form.models[0])
    return Notice("The tests run on both versions. When they are done, you can compare them.", link=(link, address))


def _page(store: Store, folder: dict, form: RunForm, problems: dict | None = None, status: int = 200):
    choice: Choice | None = run_form.choice_of(store, folder["id"], form)[0]
    versions = run_form.own_versions(store, folder["id"])
    live = folders.current_version(store, folder["id"])
    return rendering.page(
        "run_tests.html",
        status=status,
        folder=folder,
        form=form,
        problems=problems or {},
        version_choices=[
            (str(one["number"]), f"v{one['number']}" + (", live" if one["id"] == live["id"] else ""))
            for one in versions
        ],
        model_choices=[(name, words.model(name)) for name in starting.models_to_offer(store, folder["id"])],
        tests=[(case["slug"], case["doc"]["title"]) for case in cases.list_cases(store, folder["id"], "approved")],
        estimate=starting.estimate(store, folder["id"], choice) if choice else None,
    )


@router.post("/folders/{folder_id}/batches/{batch_id}/cancel")
def cancel(store: StoreOf, folder_id: str, batch_id: int, fields: SentFields):
    lookup.folder(store, folder_id)
    lookup.batch(store, folder_id, batch_id)
    runqueue.cancel(store, batch_id)
    return go_to(addresses.tests(folder_id))
