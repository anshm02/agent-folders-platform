"""The sentence, table row, list item or record around a quote, so that a person sees what the quote leaves open."""

import re

from evalcore.grader.normalise import CELL, ITEM, LINE, ROW

MAX_CONTEXT = 1_000
SENTENCE_END = re.compile(r"[.!?][\"')\]]*(?=\s)")


def context_of(text: str, start: int, end: int) -> str:
    """`text` is in the uniform form. Only the text near the quote is looked at, however long the whole is."""
    first, last = record_around(text, start, end) or unit_around(text, start, end)
    quote = readable(text[start:end])[:MAX_CONTEXT]
    room = MAX_CONTEXT - len(quote)
    before, after = readable(text[first:start]), readable(text[end:last])
    before = before[max(0, len(before) - max(room // 2, room - len(after))) :]
    context = f"{before}{quote}{after[: room - len(before)]}"
    introduction = introduction_of(text, first)
    if introduction and len(introduction) + 1 + len(context) <= MAX_CONTEXT:
        context = f"{introduction}\n{context}"
    return context.strip() or quote


def readable(text: str) -> str:
    return text.replace(CELL, " | ").replace(LINE, "\n")


def record_around(text: str, start: int, end: int) -> tuple[int, int] | None:
    """The innermost {...} that holds the quote, if both its ends are near."""
    first = depth = 0
    for first in range(start - 1, max(-1, start - MAX_CONTEXT), -1):
        depth += {"{": 1, "}": -1}.get(text[first], 0)
        if depth == 1:
            break
    if depth != 1:
        return None
    for last in range(first, min(len(text), end + MAX_CONTEXT)):
        depth -= {"{": 1, "}": -1}.get(text[last], 0)
        if depth == 1 and last >= end - 1:
            return first, last + 1
    return None


def unit_around(text: str, start: int, end: int) -> tuple[int, int]:
    """The whole row, or the sentence within its line."""
    first = max(0, start - MAX_CONTEXT)
    last = min(len(text), end + MAX_CONTEXT)
    first = max(first, *(text.rfind(mark, first, start) + 1 for mark in (LINE, ROW)))
    last = min(place if place >= 0 else last for place in (text.find(mark, end, last) for mark in (LINE, ROW)))
    if CELL in text[first:last]:
        return first, last
    ends_before = [found.end() for found in SENTENCE_END.finditer(text, first, start)]
    end_after = SENTENCE_END.search(text, max(start, end - 1), last)
    return ends_before[-1] if ends_before else first, end_after.end() if end_after else last


def introduction_of(text: str, first: int) -> str | None:
    """The line with a colon that introduces the list, if the unit is a list item."""
    if not ITEM.match(text, first):
        return None
    for line in reversed(re.split(f"[{LINE}{ROW}]", text[max(0, first - 3 * MAX_CONTEXT) : first].rstrip())):
        if not ITEM.match(line):
            return readable(line) if line.endswith(":") else None
    return None
