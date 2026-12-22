"""Marked blocks for the prompt that a run can't open or close, and cuts that a run can't fake."""

import re

# Every tag that a prompt may contain.
TAGS = (
    "task", "expected_result", "criterion", "instructions", "rejected_quotes", "failed_checks", "run", "run_status",
    "steps", "step", "input", "output", "message", "final_answer", "files", "file", "sheet", "left_out",
)  # fmt: skip
OUR_TAG = re.compile(rf"<(?=[^\w<]*(?:{'|'.join(TAGS)})\b)", re.IGNORECASE)
CUT_MARK = "<left_out"
HARMLESS = str.maketrans({'"': "'", "<": "‹", ">": "›", "\n": " ", "\r": " "})


def safe(text: str) -> str:
    """Text from a run or a test. A tag like ours loses its bracket; broken characters become "?"."""
    return OUR_TAG.sub("‹", text.encode("utf-8", "replace").decode())


def label(text: str) -> str:
    """A name from a run, on one line and without anything that could end an attribute or look like a tag."""
    return safe(text).translate(HARMLESS)


def block(tag: str, text: str, **attributes) -> str:
    return wrap(tag, safe(text), **attributes)


def cut_block(tag: str, text: str, limit: int, **attributes) -> str:
    return wrap(tag, cut(safe(text), limit), **attributes)


def wrap(tag: str, content: str, **attributes) -> str:
    """For content that is safe already."""
    given = "".join(f' {name}="{label(str(value))}"' for name, value in attributes.items() if value is not None)
    return f"<{tag}{given}>\n{content}\n</{tag}>"


def cut(text: str, limit: int) -> str:
    """Start and end are kept."""
    half = limit // 2
    if len(text) <= limit:
        return text
    return f'{text[:half]}\n{CUT_MARK} characters="{len(text) - 2 * half}"/>\n{text[-half:]}'


def is_cut(rendered: str) -> bool:
    return CUT_MARK in rendered
