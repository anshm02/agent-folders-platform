"""The templates. They escape everything; markup comes only from `papers.py` and `web/markdown.py`."""

from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from evalcore import approvals, folders, shown
from evalcore.ui import addresses, papers, person, wording
from evalcore.ui.reasons import plain
from evalcore.web import posting

HERE = Path(__file__).parent
STATIC = HERE / "static"

_templates = Environment(
    loader=FileSystemLoader(HERE / "templates"),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
_templates.globals |= {
    "to": addresses,
    "count": wording.count,
    "highlight": papers.highlight,
    "new_key": posting.new_key,
    "EFFECTS": wording.EFFECTS,
    "SAID": wording.SAID,
    "USUAL_NUMBER": shown.USUAL_NUMBER,
}
_templates.filters |= {"day": wording.day, "typeset": papers.typeset, "plain": plain}


def bare(template: str, *, status: int = 200, headers: dict | None = None, **values) -> HTMLResponse:
    """A page without the list of folders: for a guest, a single test, or when something is wrong."""
    html = _templates.get_template(template).render(values)
    return HTMLResponse(html.encode(errors="replace"), status, headers)


def page(request: Request, template: str, *, active: str = "", status: int = 200, **values) -> HTMLResponse:
    """`active` is the id of the folder that the page belongs to."""
    store = request.app.state.store
    around = {"all_folders": folders.list_all(store), "active": active}
    return bare(template, status=status, **around, person=approvals.person_here(store, person.of_this_computer()), **values)
