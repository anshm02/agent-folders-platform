"""What the agent did, in a few plain steps, and how each check came out."""

import json
import re
from dataclasses import dataclass, field

from markupsafe import Markup

from evalcore import cases, folders, results, sentences
from evalcore.bundle import output_files
from evalcore.drafting.guide import Guide
from evalcore.store import Store
from evalcore.trace import Step
from evalcore.ui import papers
from evalcore.web import markdown
from evalcore.web.run_view import RunView

ANSWER_LENGTH = 260  # what is shown of the agent's answer, unless somebody opens it
ABOUT_LENGTH = 140
MOST_STEPS = 6
MOST_FILES = 8
TOO_LONG_TO_NAME = 60
SKILL_FILE = re.compile(r"(^|/)SKILL\.md$|(^|/)(agents|commands)/[^/]+\.md$")
USES_THE_SKILL = "Use your folder’s skills"


@dataclass
class Line:
    what: str
    about: str = ""
    kind: str = ""  # lines of the same kind in a row become one
    names: list[str] = field(default_factory=list)  # of files


@dataclass(frozen=True)
class Check:
    """One line under "It should" or "It should not"."""

    text: str
    is_plain: bool  # it can follow "It should"
    avoid: bool
    verdict: str | None = None  # passed | failed
    grade_id: int | None = None
    reason: str = ""
    was_changed: bool = False  # a person disagreed with the mark


@dataclass
class Story:
    lines: list[Line]
    answer: str  # its start, or the sentence that shows the mistake
    is_wrong: bool  # `answer` is what a failed check is about
    whole_answer: Markup | None  # if there is more of it
    files: list[papers.Paper] = field(default_factory=list)
    error: str | None = None
    told: str = ""  # what went wrong, in a sentence or two

    @property
    def first(self) -> list[Line]:
        return self.lines if len(self.lines) <= MOST_STEPS else self.lines[: MOST_STEPS - 1]

    @property
    def rest(self) -> list[Line]:
        return self.lines[len(self.first) :]


def tell(store: Store, folder: dict, guide: Guide, found: dict) -> Story:
    """`found` is a try from results.py."""
    run = store.one("SELECT * FROM runs WHERE id = ?", (found["run_id"],))
    view = RunView(store, run, results.run_result(store, run["id"]), folder)
    given = {entry["path"] for entry in (view.doc or {}).get("files") or []}
    lines = _merged([line for step in view.steps if (line := _line(step, view, guide))])
    final = view.short(run["final_text"] or "").strip()
    quote = _wrong_part(found["grades"], final)
    made = [(name, path) for name, path in output_files(store.path("runs", run["id"])).items() if name not in given]
    readable = _as_text(final)
    answer = quote or _start(readable)
    return Story(
        lines=lines,
        answer=answer,
        is_wrong=bool(quote),
        whole_answer=markdown.to_html(final, under=1) if final and len(readable) > len(answer) + 1 else None,
        files=[papers.read(name, path) for name, path in made[:MOST_FILES] if not folders.is_hidden(name)],
        error=sentences.first_sentence(found["error"] or "") if found["status"] == "error" else None,
        told=_start(_as_text(found["summary"]["action"])) if found["summary"] else "",
    )


# --- the steps


def _line(step: Step, view: RunView, guide: Guide) -> Line | None:
    """None for what says nothing to somebody who doesn't know how agents work."""
    if step.kind == "agent":
        return Line("Handed part of the work to a helper", kind="agent")
    if step.kind != "tool":
        return None
    given = step.input or {}
    if step.fake:
        return _tool_line(step, given, guide)
    path = view.short(str(given.get("file_path") or given.get("path") or ""))
    if step.name == "Read":
        if SKILL_FILE.search(path):
            return None
        return Line("Read", kind="file", names=[_file_title(path, guide)])
    if step.name in ("Write", "Edit"):
        return None if step.is_error else Line("Wrote", kind="file", names=[_file_title(path, guide)])
    if step.name in ("Bash", "Grep", "Glob"):
        return Line("Worked with the files", kind="command")
    return None


def _tool_line(step: Step, given: dict, guide: Guide) -> Line:
    tool = guide.tool(step.name)
    title = tool["title"] if tool else sentences.readable(step.name.split("__")[-1])
    effect = tool["effect"] if tool else "reads"
    asked = [_short(value) for value in given.values() if value not in (None, "", [], {})]
    if step.is_error:
        return Line(f"Tried {title}, but it didn’t answer", sentences.first_sentence(step.output or "", ABOUT_LENGTH))
    if effect == "reads":
        found = _found(step.output)
        new = [one for one in asked if one.casefold() not in found.casefold()]  # what it asked for often comes back
        return Line(f"Looked in {title}", _cut(": ".join(filter(None, [", ".join(new), found])), ABOUT_LENGTH))
    did = "Sent something with" if effect == "sends" else "Made a change in"
    return Line(f"{did} {title}", _cut(", ".join(asked), ABOUT_LENGTH))


def _found(output: str | None) -> str:
    """The one thing that came back, or how many."""
    try:
        answer = json.loads(output or "")
    except (ValueError, RecursionError):
        return _cut(output or "", ABOUT_LENGTH)
    rows = next((value for value in answer.values() if isinstance(value, list)), None) if isinstance(answer, dict) else None
    if rows is None:
        return ""
    if not rows:
        return "nothing found"
    if len(rows) > 1 or not isinstance(rows[0], dict):
        return f"{len(rows)} found"
    return ", ".join(_short(value) for value in rows[0].values() if isinstance(value, (str, int, float)) and value != "")


def _short(value) -> str:
    if isinstance(value, float):
        return f"{value:,.2f}"  # most are amounts
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return _cut(" ".join(text.split()), TOO_LONG_TO_NAME)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _file_title(path: str, guide: Guide) -> str:
    known = next((one["title"] for one in guide.files if path.endswith(one["path"])), None)
    name = path.rpartition("/")[2]
    return known or sentences.readable(name.rpartition(".")[0] or name)


def _merged(lines: list[Line]) -> list[Line]:
    """Files that were read in a row are one step, and so are commands."""
    merged: list[Line] = []
    for line in lines:
        last = merged[-1] if merged else None
        if last and line.kind and (line.kind, line.what) == (last.kind, last.what):
            last.names += [name for name in line.names if name not in last.names]
        else:
            merged.append(line)
    return [_with_names(line) for line in merged]


def _with_names(line: Line) -> Line:
    """`Read Invoice and Vendor list`, or below each other if there are more."""
    if not line.names:
        return line
    if len(line.names) <= 2:
        return Line(f"{line.what} {' and '.join(line.names)}")
    return Line(f"{line.what} {len(line.names)} files", _cut(", ".join(line.names), ABOUT_LENGTH))


# --- the answer


def _as_text(answer: str) -> str:
    """Without the signs of Markdown, on one line."""
    return re.sub(r"\s+", " ", re.sub(r"\*\*|__|`|^\s*#+\s+|^\s*[-*]\s+|^\s*>\s?", "", answer, flags=re.MULTILINE)).strip()


def _start(text: str) -> str:
    if len(text) <= ANSWER_LENGTH:
        return text
    cut = text[:ANSWER_LENGTH]
    end = max(cut.rfind(sign) for sign in (". ", "! ", "? "))
    return cut[: end + 1] if end > ANSWER_LENGTH // 3 else cut.rsplit(" ", 1)[0] + "…"


def _wrong_part(grades: list[dict], final: str) -> str | None:
    """What a failed check quotes from the answer itself."""
    for grade in grades:
        if grade["verdict"] != "failed":
            continue
        for evidence in grade["evidence"]:
            quote = str(evidence.get("quote") or "").strip()
            if len(quote) > 12 and "final" in str(evidence.get("where")) and sentences.place(quote, final):
                return _start(_as_text(quote))
    return None


# --- the checks


def checks_of(doc: dict, grades: list[dict] | None = None) -> list[Check]:
    """In the order of the test. That a skill of the folder was used goes without saying, unless it wasn't."""
    marks = {grade["criterion_id"]: grade for grade in grades or []}
    found = []
    for criterion in doc["criteria"]:
        grade = marks.get(criterion["id"])
        is_skill = cases.is_skill_rule(criterion)
        if is_skill and not (grade and grade["verdict"] == "failed"):
            continue
        says = USES_THE_SKILL if is_skill else criterion.get("says")
        found.append(Check(
            text=says or criterion["text"], is_plain=bool(says), avoid=bool(criterion.get("avoid")),
            verdict=grade and grade["verdict"], grade_id=grade and grade["id"],
            reason=(grade["reason"] or "") if grade and grade["kind"] == "ai" else "",  # a rule's is technical
            was_changed=bool(grade and grade["review"] and grade["verdict"] != grade["graded_as"]),
        ))  # fmt: skip
    return found


def in_short(checks: list[Check]) -> str:
    """Why a test failed, in one line for a list."""
    failed = sorted((check for check in checks if check.verdict == "failed"), key=lambda check: (not check.is_plain, check.avoid))
    if not failed:
        return "It didn’t finish"
    first = failed[0]
    if not first.is_plain:
        return f"Not met: {first.text}"
    said = first.text[:1].lower() + first.text[1:] if first.text[1:2].islower() else first.text
    return f"Shouldn’t {said}, but did" if first.avoid else f"Didn’t {said}"
