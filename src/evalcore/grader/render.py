"""The run as text for the grader: steps, final answer and files.

What is too long is cut, and every cut leaves a <left_out/> mark with its size. `left_out` says the same in plain
sentences for the people who read the grade.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from itertools import accumulate

from evalcore.bundle import RunBundle
from evalcore.documents import sheet_line
from evalcore.grader.steps import TestedFolder, has_picture, loaded_instructions, result_of
from evalcore.grader.tags import CUT_MARK, cut, cut_block, is_cut, label, safe, wrap
from evalcore.matching import json_text, listed
from evalcore.trace import Step

MIN_SHOWN = 500  # characters of a file; with less room it is left out and named
FRAME = 500  # room for the tags around the parts of a run
NO_TEXT = "it can't be read as text, so what it holds is unknown"
PART_NO_TEXT = "some pages can't be read as text, so what they hold is unknown"


@dataclass
class Rendered:
    text: str
    left_out: list[str]  # what the grader did not see


def render_run(bundle: RunBundle, limits: dict) -> str:
    return render(bundle, limits).text


def render(bundle: RunBundle, limits: dict, mentioned: str = "") -> Rendered:
    """At most `total_chars` long. Files named in the task, the answer or `mentioned` get room before the others."""
    total = limits["total_chars"]
    left_out = []
    status = render_status(bundle, total // 20, left_out)
    folder = TestedFolder(bundle)
    shown = [step for step in bundle.trace.steps if step.kind != "final"]
    steps = [render_step(step, limits["step_chars"], folder) for step in shown]
    final = next((step.text for step in bundle.trace.steps if step.kind == "final"), None)
    answer = render_final_answer(final, min(limits["file_chars"], total // 4), left_out)

    steps_length = sum(len(step) + 1 for step in steps)
    files_room = max(total // 2, total - len(status) - len(answer) - steps_length - FRAME)
    mentioned = "\n".join([mentioned, bundle.case.get("prompt") or "", bundle.case.get("expected") or "", final or ""])
    files = render_files(bundle, limits["file_chars"], files_room, mentioned, left_out)

    def assemble(steps: str) -> str:
        return wrap("run", f"{status}{wrap('steps', steps)}\n{answer}\n{files}")

    return Rendered(assemble(keep_both_ends(shown, steps, total - len(assemble("")), left_out)), left_out)


def render_status(bundle: RunBundle, limit: int, left_out: list[str]) -> str:
    """What the grader must know about the record itself."""
    notes = [bundle.trace.error] if bundle.trace.error else []
    if bundle.trace.skipped_lines:
        notes.append(f"{bundle.trace.skipped_lines} lines of the record could not be read. What they held is unknown.")
        left_out.append(f"{bundle.trace.skipped_lines} damaged lines of the run's record could not be read.")
    return cut_block("run_status", "\n".join(notes), limit) + "\n" if notes else ""


def render_final_answer(final: str | None, limit: int, left_out: list[str]) -> str:
    if final is None:
        return wrap("final_answer", "", status="none: the run has no final answer")
    answer = cut_block("final_answer", final, limit)
    if is_cut(answer):
        left_out.append("The final answer was shown without its middle, because it is too long.")
    return answer


# --- Steps


def render_step(step: Step, limit: int, folder: TestedFolder) -> str:
    parts = []
    if step.text is not None:
        parts.append(cut_block("message", step.text, limit))
    if step.input is not None:
        parts.append(cut_block("input", json_text(step.input), limit))
    if loaded_instructions(step):
        parts.append(wrap("output", "", status="the skill's instructions were loaded; they are not shown"))
    elif step.output is not None:
        source = "tested folder" if folder.is_read_by(step) else None
        status = "failed" if step.is_error else "ok"
        unseen = "a picture; what it shows is unknown" if has_picture(step) else None
        parts.append(cut_block("output", result_of(step), limit, status=status, source=source, not_shown=unseen))
    elif step.kind == "tool" or step.input is not None:
        parts.append(wrap("output", "", status="no result was recorded"))
    names = {"number": step.i, "kind": step.kind, "name": step.name, "actor": step.actor, "stage": step.stage}
    return wrap("step", "\n".join(parts), **names)


def keep_both_ends(steps: list[Step], texts: list[str], room: int, left_out: list[str]) -> str:
    """All steps, or as many from the start and the end as there is room for."""
    first = last = len(texts)
    if sum(len(text) + 1 for text in texts) > room:
        room -= len(f'{CUT_MARK} steps="{len(texts)}"/>')
        first = how_many_fit(texts, room // 2)
        room -= sum(len(text) + 1 for text in texts[:first])
        last = len(texts) - how_many_fit(texts[first:][::-1], room)
    both = list(zip(steps, texts, strict=True))
    for step, text in both[:first] + both[last:]:
        if is_cut(text):
            left_out.append(f"Step {step.i} was shown without the middle of its input or result: it is too long.")
        if has_picture(step):
            left_out.append(f"Step {step.i} returned a picture, which the grader can't see.")
    if first == last:
        return "\n".join(texts)
    between = f"from step {steps[first].i} to step {steps[last - 1].i}"
    left_out.append(f"{last - first} steps ({between}) were not shown: the run is too long.")
    return "\n".join([*texts[:first], f'{CUT_MARK} steps="{last - first}"/>', *texts[last:]])


def how_many_fit(texts: list[str], room: int) -> int:
    return sum(size <= room for size in accumulate(len(text) + 1 for text in texts))


# --- Files


def render_files(bundle: RunBundle, limit: int, room: int, mentioned: str, left_out: list[str]) -> str:
    names = sorted({*bundle.files, *bundle.skipped})
    list_length = room // 10  # for the names of the files that don't fit
    room -= FRAME + list_length
    first = [name for name in names if is_mentioned(name, mentioned)]
    shown = fit_files(bundle, first, limit, room)
    room -= sum(len(text) + 1 for text in shown.values())
    shown |= fit_files(bundle, [name for name in names if name not in first], limit, room)

    parts = [shown[name] for name in names if name in shown]
    dropped = [name for name in names if name not in shown]
    if dropped:
        parts.append(cut_block("left_out", "\n".join(map(label, dropped)), list_length, files=len(dropped)))
        left_out.append(f"{len(dropped)} files were not shown, because there are too many: {label(listed(dropped))}")
    for name in names:
        if why := why_unseen(bundle, name, shown.get(name, "")):
            left_out.append(f"{label(name)} {why}.")
    return wrap("files", "\n".join(parts))


def is_mentioned(name: str, text: str) -> bool:
    """By its path or its bare name, not as part of a longer name."""
    bare = name.rsplit("/", 1)[-1]
    return bare in text and re.search(rf"(?<![\w.-]){re.escape(bare)}(?![\w-])", text) is not None


def why_unseen(bundle: RunBundle, name: str, shown: str) -> str | None:
    if name in bundle.skipped:
        return f"was too large to keep ({size_of(bundle.skipped[name])}), so its content is unknown"
    if bundle.document(name) is None:
        return "could not be read as text"
    if is_cut(shown):
        return "was shown without its middle, because it is too long"
    return None if bundle.document(name).complete else "has pages that could not be read as text"


def fit_files(bundle: RunBundle, names: list[str], limit: int, room: int) -> dict[str, str]:
    """Big files are cut until all fit. If there isn't even room for a small part of each, the smallest are kept."""
    texts = shrink([file_renderer(bundle, name) for name in names], limit, room, MIN_SHOWN)
    by_size = sorted(zip(names, texts, strict=True), key=lambda file: len(file[1]))
    return dict(by_size[: how_many_fit([text for _, text in by_size], room)])


def shrink(renderers: list[Callable[[int], str]], limit: int, room: int, least: int) -> list[str]:
    """Each text with the same limit: the largest one, down to `least`, with which they fit into the room."""
    while True:
        texts = [render(limit) for render in renderers]
        if limit <= least or sum(len(text) + 1 for text in texts) <= room:
            return texts
        limit = max(least, limit * 3 // 4)


def file_renderer(bundle: RunBundle, name: str) -> Callable[[int], str]:
    """Gives the file's block with at most so many characters of its text."""
    if name in bundle.skipped:
        size = size_of(bundle.skipped[name])
        status = f"it exists, but it was too large to keep ({size}), so what it holds is unknown"
        return lambda limit: wrap("file", "", path=name, status=status)
    document = bundle.document(name)
    if document is None:
        return lambda limit: wrap("file", "", path=name, status=NO_TEXT)
    if document.sheets is not None:
        sheets = [
            partial(render_sheet, sheet, safe("\n".join(map(sheet_line, rows))))
            for sheet, rows in zip(document.sheet_names, document.sheets, strict=True)
        ]
        return lambda limit: wrap("file", "\n".join(shrink(sheets, limit, limit, MIN_SHOWN // 10)), path=name)
    text = safe(document.text)
    status = None if document.complete else PART_NO_TEXT
    return lambda limit: wrap("file", cut(text, limit), path=name, status=status)


def render_sheet(name: str, text: str, limit: int) -> str:
    return wrap("sheet", cut(text, limit), name=name)


def size_of(count: int) -> str:
    return f"{count / 1_000_000:,.1f} MB" if count >= 100_000 else f"{count:,} bytes"
