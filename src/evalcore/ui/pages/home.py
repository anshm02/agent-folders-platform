"""All folders, and the name of the person who uses this computer."""

from fastapi import APIRouter, Request

from evalcore import approvals, folders, standing
from evalcore.ui import addresses as to
from evalcore.ui import rendering, wording
from evalcore.ui.pages import person_of
from evalcore.web.posting import Landing, SentFields, once

router = APIRouter()


@router.get("/")
def home(request: Request):
    store = request.app.state.store
    found = [standing.of(store, folder["id"]) for folder in folders.list_all(store)]
    if not found:
        return rendering.page(request, "connect.html", folder=None, active="home")
    rows = [{"now": now, "steps": wording.steps(now), "state": wording.in_short(now)} for now in found]
    return rendering.page(request, "home.html", rows=rows, active="home")


@router.get("/you")
def you(request: Request):
    return rendering.page(request, "you.html", name=person_of(request))


@router.post("/you")
def rename_you(request: Request, fields: SentFields):
    store = request.app.state.store

    def work() -> Landing:
        approvals.name_person(store, fields.one("name"))
        return Landing(to.HOME)

    return once(store, fields, to.PERSON, work)
