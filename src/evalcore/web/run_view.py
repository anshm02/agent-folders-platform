"""One run in detail: what a test's page shows for a try, and a run's own page. Read from the run's files."""

import json
import os
import re
from dataclasses import dataclass
from functools import cached_property
from itertools import groupby, islice
from pathlib import Path

from markupsafe import Markup

from evalcore import bundle, cases, results, trace
from evalcore.bundle import RunBundle
from evalcore.store import Store
from evalcore.trace import DENIED, Step
from evalcore.web import content, markdown, words

MAX_STEP_TEXT = 20_000  # of one input or answer; the full log has all
MAX_FILES, MAX_FILES_TEXT = 20, 1_000_000  # what is shown of the files that a run made
STEP_NUMBER = re.compile(r"step (\d{1,6})\b")
MARKS = re.compile(r"\*\*|`|^#+ ")  # of Markdown
BOLD = re.compile(r"(?<![\w/*])\*\*(?![\s/*])(.+?)(?<![\s/*])\*\*(?![\w/*])")  # not 2**31, f(**options) or src/**/x
HEADING = re.compile(r"^#{1,6} +", re.MULTILINE)
DONE_WITH = {  # the built-in tools, in words
    "Bash": "Ran a command",
    "Edit": "Changed a file",
    "Glob": "Looked for files",
    "Grep": "Searched in files",
    "Read": "Read a file",
    "Write": "Wrote a file",
}
DONE = {"prompt": "Got the request", "text": "Said", "final": "Answered"}
WHY_NOT_KEPT = {  # what the hook notes
    "too_large": "too large to keep",
    "credentials": "it may hold passwords or keys",
    "missing": "it was gone at the end",
    "link": "it is a link",
    "unreadable": "it couldn't be read",
}


@dataclass
class ShownText:
    label: str
    text: str
    is_cut: bool


@dataclass
class ShownStep:
    number: int
    what: str
    about: str
    who: str | None  # the subagent
    is_fake: bool
    trouble: str | None
    parts: list[ShownText]


@dataclass
class RunView:
    store: Store
    run: dict
    result: dict  # from results.py
    folder: dict

    @cached_property
    def doc(self) -> dict | None:
        """The test as it was when it ran, or when a hand run was checked with it."""
        return cases.docs_of_runs(self.store, [self.run["id"]])[self.run["id"]]

    @cached_property
    def version(self) -> dict | None:
        return self.store.one("SELECT * FROM folder_versions WHERE id = ?", (self.run["version_id"],))

    @cached_property
    def is_outdated(self) -> bool:
        return results.is_outdated(self.store, self.run)

    @property
    def is_hand_run(self) -> bool:
        return self.run["kind"] == "hand"

    @property
    def has_ended(self) -> bool:
        return self.run["status"] not in ("queued", "running")

    # --- what the run left on disk

    @property
    def _dir(self) -> Path:
        return self.store.path("runs", self.run["id"])

    @cached_property
    def _material(self) -> RunBundle | None:
        """None if the log can't be read: anything can be in it, or the permission is missing."""
        try:
            return bundle.load(self._dir, self.doc or {}, self._stages)
        except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError):
            return None

    @property
    def _stages(self) -> list[dict]:
        return self.folder["config"].get("stages") or []

    @property
    def has_log(self) -> bool:
        """One that can be opened."""
        return os.access(self._dir / "raw.jsonl", os.R_OK)

    @cached_property
    def steps(self) -> list[Step]:
        return self._material.trace.steps if self.has_log and self._material else []

    @property
    def lost_lines(self) -> int:
        return self._material.trace.skipped_lines if self._material else 0

    @cached_property
    def stretches(self) -> list[tuple[str | None, list[ShownStep]]]:
        """The steps in their order, with the title of the stage that they belong to."""
        titles = {stage["id"]: stage.get("title") or stage["id"] for stage in self._stages}
        return [
            (titles.get(stage), [self._shown(step) for step in steps])
            for stage, steps in groupby(self.steps, key=lambda step: step.stage)
        ]

    def _shown(self, step: Step) -> ShownStep:
        what = _in_words(step)
        parts = [("Text", step.text), ("Input", _input_text(step.input)), ("Answer", _indented(step.output))]
        return ShownStep(
            number=step.i,
            what=what,
            about=self._about(step),
            who=None if step.actor == trace.MAIN else step.actor,
            is_fake=step.fake,
            trouble=_trouble(step),
            parts=[ShownText(label, text[:MAX_STEP_TEXT], len(text) > MAX_STEP_TEXT) for label, text in parts if text],
        )

    def _about(self, step: Step) -> str:
        """In one line: what the agent said that the step is for, or what it is about."""
        if step.kind == "skill":
            return ""
        if step.kind not in ("tool", "agent"):
            return trace.first_line(MARKS.sub("", self.short(step.text)))
        given = {name: self.short(value) for name, value in (step.input or {}).items() if isinstance(value, str)}
        title = trace.title_of(step.name, given)
        return "" if title == step.name else title

    @cached_property
    def files(self) -> list[content.Content]:
        """What the run created or changed: the first ones, as many as a page can hold."""
        shown, size = [], 0
        for name, path in islice(self._output_files.items(), MAX_FILES):
            file = content.show(name, path)
            size += len(file.text) + len(file.html or "")
            if shown and size > MAX_FILES_TEXT:
                break
            shown.append(file)
        return shown

    @property
    def other_files(self) -> list[str]:
        """The names of the rest."""
        return list(self._output_files)[len(self.files) :]

    @cached_property
    def _output_files(self) -> dict[str, Path]:
        return bundle.output_files(self._dir)

    @cached_property
    def left_out(self) -> list[str]:
        """Parts of the folder that a test run did without."""
        return [] if self.is_hand_run else list(map(str, self._noted_left_out))

    @cached_property
    def not_kept(self) -> list[tuple[str, str]]:
        """Files that the run made and that were not stored, with the reason."""
        noted = self._noted_left_out if self.is_hand_run else []
        files = [(str(entry.get("path")), str(entry.get("reason"))) for entry in noted if isinstance(entry, dict)]
        files += [(name, "too_large") for name in bundle.read_skipped(self._dir)]
        return [(self.short(name), WHY_NOT_KEPT.get(reason, reason)) for name, reason in files]

    @property
    def _noted_left_out(self) -> list:
        meta = trace.read_json(self._dir / "meta.json")
        noted = meta.get("left_out") if isinstance(meta, dict) else None
        return noted if isinstance(noted, list) else []

    # --- as text

    @cached_property
    def answer(self) -> Markup:
        return markdown.to_html(self.short(self.run["final_text"] or ""))

    def short(self, text: str | None) -> str:
        """Without the place on this computer where the run worked, which holds its id and says nothing."""
        return self._own_paths.sub("", text or "") if self._own_paths else text or ""

    @cached_property
    def _own_paths(self) -> re.Pattern | None:
        work = self._material.cwd if self._material else None
        if not work:
            return None
        work = re.escape(work.removeprefix("/private"))
        parent = work.rpartition("/")[0]
        places = f"{work}/" if self.is_hand_run else f"(?:{work}/|{parent}/plugin/|{parent}(?=/))"
        return re.compile(f"(?:/private)?{places}")


def by_stage(grades: list[dict]) -> list[tuple[str | None, list[dict]]]:
    """`results.py` has put them in the order of the stages."""
    return [(title, list(group)) for title, group in groupby(grades, key=lambda grade: grade["stage_title"])]


def step_of(where: str) -> int | None:
    """The number of the step that a piece of evidence is from."""
    found = STEP_NUMBER.match(where or "")
    return int(found[1]) if found else None


def around(evidence: dict) -> tuple[str, str, str]:
    """The quote, with what stands before and after it in the run, without the signs of bold text and headings. Two
    empty texts if nothing more is known."""
    quote, context = str(evidence.get("quote") or ""), str(evidence.get("context") or "")
    before, found, after = context.partition(quote) if quote else ("", "", "")
    parts = (before, quote, after) if found else ("", quote, "")
    return _without_signs(parts, content.is_markdown(str(evidence.get("where") or "")))


def _without_signs(parts: tuple[str, str, str], is_markdown: bool) -> tuple[str, str, str]:
    """The two signs of a pair can stand in different parts, so they are looked for in the whole."""
    start, end = len(parts[0]), len(parts[0]) + len(parts[1])
    marked = BOLD.sub(r"\0\0\1\0\0", "".join(parts))  # as long as it was, so that it can be divided again
    if is_markdown:
        marked = HEADING.sub(lambda sign: "\0" * len(sign[0]), marked)
    before, quote, after = (part.replace("\0", "") for part in (marked[:start], marked[start:end], marked[end:]))
    return before, quote, after


def _in_words(step: Step) -> str:
    if step.kind == "skill":
        return f"Used the skill {step.name}"
    if step.kind == "agent":
        return f"Handed work to {step.name}"
    if step.kind == "tool":
        name = words.tool_names(step.name)
        return DONE_WITH.get(name, f"Called {name}")
    return DONE[step.kind]


def _trouble(step: Step) -> str | None:
    if step.is_error:
        return "Not allowed" if DENIED.match(step.output or "") else "Failed"
    is_call = step.kind in ("tool", "agent", "skill") and step.input is not None
    return "No answer was recorded" if is_call and step.output is None else None


def _input_text(given: dict | None) -> str:
    """Each argument with its name, so that nobody has to read JSON."""
    return "\n".join(
        f"{name}:\n{value}" if "\n" in value else f"{name}: {value}"
        for name, value in ((name, _plain(value)) for name, value in (given or {}).items())
    )


def _plain(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


def _indented(output: str | None) -> str:
    """An answer in JSON gets a line for each value."""
    if not output or output[0] not in "[{":
        return output or ""
    try:
        return json.dumps(json.loads(output), ensure_ascii=False, indent=2)
    except (ValueError, RecursionError):
        return output
