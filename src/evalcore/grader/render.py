"""The run as text for the grader: steps, final answer and files, each in a block that a run can't close.

What is too long is cut, and every cut leaves a <left_out/> mark with its size. A run can't write our tags, so it
can't fake a step, a file or a cut.
"""

import re
from itertools import accumulate

from evalcore.bundle import RunBundle
from evalcore.matching import json_text
from evalcore.trace import SKILL_BODY, Step

# Every tag that a prompt may contain.
TAGS = (
    "task", "expected_result", "criterion", "instructions", "rejected_quotes", "failed_checks",
    "run", "run_status", "steps", "step", "input", "output", "message", "final_answer", "files", "file", "left_out",
)  # fmt: skip
OUR_TAG = re.compile(rf"<(?=[^\w<]*(?:{'|'.join(TAGS)})\b)", re.IGNORECASE)


# --- Safe text


def safe(text: str) -> str:
    """Text from a run or a test. A tag like ours loses its bracket; broken characters become "?"."""
    return OUR_TAG.sub("‹", text.encode("utf-8", "replace").decode())


def block(tag: str, text: str, **attributes) -> str:
    return wrap(tag, safe(text), **attributes)


def wrap(tag: str, content: str, **attributes) -> str:
    """For content that is safe already."""
    return f"<{tag}{attribute_list(attributes)}>\n{content}\n</{tag}>"


def attribute_list(attributes: dict) -> str:
    harmless = str.maketrans({'"': "'", "<": "‹", ">": "›", "\n": " ", "\r": " "})
    given = {name: safe(str(value)).translate(harmless) for name, value in attributes.items() if value is not None}
    return "".join(f' {name}="{value}"' for name, value in given.items())


def cut_block(tag: str, text: str, limit: int, **attributes) -> str:
    return wrap(tag, cut(safe(text), limit), **attributes)


def cut(text: str, limit: int) -> str:
    """Start and end are kept."""
    half = limit // 2
    if len(text) <= limit:
        return text
    return f'{text[:half]}\n<left_out characters="{len(text) - 2 * half}"/>\n{text[-half:]}'


# --- The run


def render_run(bundle: RunBundle, limits: dict) -> str:
    """At most `total_chars` long. The final answer and the files come first; the steps get the room that is left."""
    total = limits["total_chars"]
    status = render_status(bundle, total // 20)
    answer = render_final_answer(bundle, min(limits["file_chars"], total // 4))
    files = render_files(bundle, limits["file_chars"], total // 2)
    steps = [render_step(step, limits["step_chars"]) for step in bundle.trace.steps if step.kind != "final"]

    def assemble(steps: str) -> str:
        return wrap("run", "\n".join([*status, wrap("steps", steps), answer, files]))

    return assemble(keep_both_ends(steps, total - len(assemble(""))))


def render_status(bundle: RunBundle, limit: int) -> list[str]:
    """What the grader must know about the record itself."""
    notes = [bundle.trace.error] if bundle.trace.error else []
    if bundle.trace.skipped_lines:
        notes.append(f"{bundle.trace.skipped_lines} lines of the record could not be read. What they held is unknown.")
    return [cut_block("run_status", "\n".join(notes), limit)] if notes else []


def render_final_answer(bundle: RunBundle, limit: int) -> str:
    final = next((step for step in bundle.trace.steps if step.kind == "final"), None)
    if final is None:
        return wrap("final_answer", "", status="none: the run has no final answer")
    return cut_block("final_answer", final.text, limit)


def render_step(step: Step, limit: int) -> str:
    parts = []
    if step.text is not None:
        parts.append(cut_block("message", step.text, limit))
    if step.input is not None:
        parts.append(cut_block("input", json_text(step.input), limit))
    if loaded_instructions(step):
        parts.append(wrap("output", "", status="the skill's instructions were loaded; they are not shown"))
    elif step.output is not None:
        parts.append(cut_block("output", step.output, limit, status="failed" if step.is_error else "ok"))
    elif step.kind == "tool" or step.input is not None:
        parts.append(wrap("output", "", status="no result was recorded"))
    label = {"number": step.i, "kind": step.kind, "name": step.name, "actor": step.actor, "stage": step.stage}
    return wrap("step", "\n".join(parts), **label)


def loaded_instructions(step: Step) -> bool:
    """The folder's own words say what the agent should do, not what it did. They also show which version ran."""
    return step.kind == "skill" and (step.output or "").startswith(SKILL_BODY)


def keep_both_ends(steps: list[str], room: int) -> str:
    """All steps, or as many from the start and the end as there is room for."""
    everything = "\n".join(steps)
    if len(everything) <= room:
        return everything
    room -= len(f'<left_out steps="{len(steps)}"/>')
    first = how_many_fit(steps, room // 2)
    room -= sum(len(step) + 1 for step in steps[:first])
    last = len(steps) - how_many_fit(steps[first:][::-1], room)
    return "\n".join([*steps[:first], f'<left_out steps="{last - first}"/>', *steps[last:]])


def how_many_fit(texts: list[str], room: int) -> int:
    return sum(size <= room for size in accumulate(len(text) + 1 for text in texts))


def render_files(bundle: RunBundle, limit: int, room: int) -> str:
    """The small files first when there isn't room for all, so that as many as possible are shown."""
    files = {name: render_file(bundle, name, limit) for name in sorted(bundle.files)}
    by_size = sorted(files, key=lambda name: len(files[name]))
    shown = set(by_size[: how_many_fit([files[name] for name in by_size], room)])
    parts = [files[name] for name in files if name in shown]
    left_out = [name for name in files if name not in shown]
    if left_out:
        parts.append(cut_block("left_out", "\n".join(left_out), room // 10, files=len(left_out)))
    return wrap("files", "\n".join(parts))


def render_file(bundle: RunBundle, name: str, limit: int) -> str:
    document = bundle.document(name)
    if document is None:
        return wrap("file", "", path=name, status="it can't be read as text, so what it holds is unknown")
    status = None if document.complete else "some pages can't be read as text, so what they hold is unknown"
    return cut_block("file", document.text, limit, path=name, status=status)
