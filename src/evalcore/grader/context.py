"""What stands around a quote, so that a person sees what the quote leaves open: its sentence, table row, list item
or JSON record, and above it the heading, the table's header, the line that introduces the list or the record's key.
"""

import re

from evalcore.grader.meaning import SENTENCE_END
from evalcore.grader.normalise import CELL, ITEM, LINE, PARAGRAPH, ROW

MAX_CONTEXT = 1_000
MAX_LOOK_BACK = 20_000  # characters, for the start of a list
END_OF_SENTENCE = re.compile(SENTENCE_END)
HEADING = re.compile(rf"(?:^|(?<=[{LINE}{ROW}]))#{{1,6}} [^{LINE}{ROW}]+")
KEY = re.compile(r'"[^"]*" ?: ?$')


def context_of(text: str, start: int, end: int) -> str:
    """`text` is in the uniform form."""
    if record := record_around(text, start, end):
        first, last = record
        above = [key_above(text, first)]
    else:
        first, last = unit_around(text, start, end)
        above = [heading_above(text, first), header_above(text, first, last) or introduction_above(text, first)]

    quote = readable(text[start:end])[:MAX_CONTEXT]
    before, after = readable(text[first:start]), readable(text[end:last])
    room = MAX_CONTEXT - len(quote)
    before = before[max(0, len(before) - max(room // 2, room - len(after))) :]
    context = f"{before}{quote}{after[: room - len(before)]}".strip()
    for line in filter(None, reversed(above)):  # the nearest first, as far as there is room
        if len(line) + 1 + len(context) <= MAX_CONTEXT:
            context = f"{readable(line)}\n{context}"
    return context[:MAX_CONTEXT]


def readable(text: str) -> str:
    return text.replace(CELL, " | ").replace(LINE, "\n")


# --- The sentence, row, item or record


def unit_around(text: str, start: int, end: int) -> tuple[int, int]:
    """The whole row, or the sentence within its line."""
    first, last = max(0, start - MAX_CONTEXT), min(len(text), end + MAX_CONTEXT)
    first = max(first, *(text.rfind(mark, first, start) + 1 for mark in (LINE, ROW)))
    last = min(place if place >= 0 else last for place in (text.find(mark, end, last) for mark in (LINE, ROW)))
    if CELL in text[first:last]:
        return first, last
    ends_before = [found.end() for found in END_OF_SENTENCE.finditer(text, first, start)]
    end_after = END_OF_SENTENCE.search(text, max(start, end - 1), last)
    return ends_before[-1] if ends_before else first, end_after.end() if end_after else last


def record_around(text: str, start: int, end: int) -> tuple[int, int] | None:
    """The innermost {...} that holds the quote, if both its ends are near."""
    first = opener_before(text, start, MAX_CONTEXT)
    while first is not None and text[first] == "[":
        first = opener_before(text, first, MAX_CONTEXT)
    if first is None:
        return None
    depth = 0
    for last in range(first, min(len(text), end + MAX_CONTEXT)):
        depth += {"{": 1, "}": -1}.get(text[last], 0)
        if depth == 0 and last >= end - 1:
            return first, last + 1
    return None


def opener_before(text: str, position: int, reach: int) -> int | None:
    """The bracket that opens what `position` stands in."""
    closed = 0
    for i in range(position - 1, max(-1, position - reach), -1):
        if text[i] in "}]":
            closed += 1
        elif text[i] in "{[":
            if not closed:
                return i
            closed -= 1
    return None


# --- What stands above it


def key_above(text: str, record: int) -> str | None:
    """The name of the record, or of the list that holds it."""
    position = record
    while position is not None:
        if key := KEY.search(text, max(0, position - 100), position):
            return key[0]
        position = opener_before(text, position, MAX_LOOK_BACK)
        if position is not None and text[position] == "{":
            return None
    return None


def heading_above(text: str, unit: int) -> str | None:
    if text.startswith("#", unit):
        return None
    heading = None
    for heading in HEADING.finditer(text, 0, unit):
        pass
    return heading[0] if heading else None


def header_above(text: str, unit: int, unit_end: int) -> str | None:
    """The first row of the table that holds this row."""
    if CELL not in text[unit:unit_end]:
        return None
    table = text.rfind(PARAGRAPH, 0, unit) + 1
    for line in re.finditer(f"[^{LINE}{ROW}]+", text[table:unit]):
        if CELL in line[0]:
            return line[0]
    return None


def introduction_above(text: str, unit: int) -> str | None:
    """The line with a colon that introduces the list."""
    if not ITEM.match(text, unit):
        return None
    lines = re.split(f"[{LINE}{ROW}]+", text[max(0, unit - MAX_LOOK_BACK) : unit].rstrip())
    before = next((line for line in reversed(lines) if not ITEM.match(line)), "")
    return before if before.endswith(":") else None
