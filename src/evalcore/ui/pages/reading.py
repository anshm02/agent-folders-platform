"""What is in the folder, to read: a skill with its rules and which of them have a test, and any other file."""

import json
from dataclasses import dataclass

from fastapi import APIRouter, Request

from evalcore import folders, sentences, standing
from evalcore.standing import Standing, State, Test
from evalcore.store import Store
from evalcore.ui import addresses as to
from evalcore.ui import papers, rendering, uploads
from evalcore.ui.pages import folder_at, not_found

router = APIRouter()


@dataclass(frozen=True)
class Rule:
    text: str
    quote: str
    tests: list[Test]
    is_being_written: bool
    is_marked: bool

    @property
    def failed(self) -> list[Test]:
        return [test for test in self.tests if test.state == State.FAILED]

    @property
    def first(self) -> Test:
        """The one to open: a failed one, if there is any."""
        return (self.failed or self.tests)[0]


@router.get("/folders/{folder_id}/skills/{path:path}")
def skill_page(request: Request, folder_id: str, path: str, test: str | None = None):
    store = request.app.state.store
    folder = folder_at(store, folder_id)
    now = standing.of(store, folder_id)
    skill = now.guide.skill(path)
    if skill is None:
        raise not_found("This folder has no such skill.")
    failed = next((one for one in now.failed if one.slug == test), None)
    wanted = (failed.case["doc"].get("shown") or {}).get("rule") if failed else None
    sections = _sections(store, now, skill, wanted)
    is_found = any(rule.is_marked for _, rules in sections for rule in rules)
    return rendering.page(
        request, "skill.html", active=folder_id, folder=folder, skill=skill, sections=sections, failed=failed,
        quote=sentences.without_signs(wanted["quote"]) if wanted and not is_found else None, is_found=is_found,
        is_uploaded=uploads.is_uploaded(store, folder),
        is_live=any(rule.is_being_written for _, rules in sections for rule in rules),
    )  # fmt: skip


def _sections(store: Store, now: Standing, skill: dict, wanted: dict | None) -> list[tuple[str, list[Rule]]]:
    text = _text_of(store, now.folder["id"], skill["path"])
    places = {test.id: [sentences.place(quote, text) for path, quote in _sources(test) if path == skill["path"]]
              for test in now.tests}  # fmt: skip
    writing = [sentences.place(rule["quote"], text) for brief in now.writing if brief["rule_json"]
               if (rule := json.loads(brief["rule_json"]))["path"] == skill["path"]]  # fmt: skip
    marked = sentences.place(wanted["quote"], text) if wanted and wanted["path"] == skill["path"] else None

    def shown(rule: dict) -> Rule:
        place = sentences.place(rule["quote"], text)
        return Rule(
            text=rule["text"], quote=rule["quote"],
            tests=[test for test in now.tests if any(sentences.overlap(place, one) for one in places[test.id])],
            is_being_written=any(sentences.overlap(place, one) for one in writing),
            is_marked=sentences.overlap(place, marked),
        )  # fmt: skip

    return [(section["title"], [shown(rule) for rule in section["rules"]]) for section in skill["sections"]]


def _sources(test: Test) -> list[tuple[str, str]]:
    """(file, quote) of every sentence of the folder that the test rests on."""
    doc = test.case["doc"]
    rule = (doc.get("shown") or {}).get("rule")
    found = [sentences.source_of(criterion.get("because")) for criterion in doc["criteria"]]
    return [*([(rule["path"], rule["quote"])] if rule else []), *filter(None, found)]


def _text_of(store: Store, folder_id: str, path: str) -> str:
    root = store.path("versions", folders.current_version(store, folder_id)["hash"])
    try:
        return folders.read_file(root, path).decode("utf-8", errors="replace")
    except OSError:  # the guide is of an older version, which had this file
        return ""


@router.get("/folders/{folder_id}/files/{path:path}")
def file_page(request: Request, folder_id: str, path: str, test: str | None = None):
    """A file of the folder as a person would read it, with the rule that this test failed for. Hidden files may hold
    keys, so they aren't shown."""
    store = request.app.state.store
    folder = folder_at(store, folder_id)
    root = store.path("versions", folders.current_version(store, folder_id)["hash"])
    if path not in folders.files(root) or folders.is_hidden(path):
        raise not_found("This folder has no such file.")
    guide = standing.guide.get(store, folder_id)
    skill = guide.skill(path)
    known = skill or next((one for one in guide.files if one["path"] == path), None)
    failed = next((one for one in standing.of(store, folder_id).failed if one.slug == test), None) if test else None
    rule = ((failed.case["doc"].get("shown") or {}).get("rule") or {}) if failed else {}
    quote = sentences.without_signs(rule["quote"]) if rule.get("path") == path else None
    paper = papers.read(path, root / path, [quote] if quote else [])
    if skill:
        _, body = folders.split_front_matter(_text_of(store, folder_id, path))
        paper = papers.Paper(path, paper.title, "page", [papers.Part("html", html=papers.prose(body))])
    back = (skill["title"], to.skill(folder_id, path)) if skill else (folder["name"], to.folder(folder_id))
    return rendering.page(request, "file.html", active=folder_id, folder=folder, paper=paper, back=back,
                          failed=failed, quote=quote, is_found=papers.has_marks(paper),
                          is_uploaded=uploads.is_uploaded(store, folder),
                          title="The whole text" if skill else known["title"] if known else paper.title,
                          about=known["about"] if known and not skill else "")  # fmt: skip
