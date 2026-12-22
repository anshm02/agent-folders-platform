"""Is a quote really in the run, and does it say there what it seems to say?

A quote may differ from the run in spacing, quote marks, dashes and Markdown emphasis, and may leave out words
with "...". Everything else must be the same. When in doubt a quote is refused, because a false pass is the worst
error.

The run's text is first brought into one form, in which exactly one character stands between two words:
a space, or CELL, LINE or ROW where a quote or an omission could join things that don't belong together.
"""

import csv
import json
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field

from evalcore.bundle import RunBundle
from evalcore.grader.render import loaded_instructions, safe
from evalcore.matching import PLAIN, json_text

MIN_LENGTH = 8  # of a quote, and of each part between "..."
MAX_OMISSION = 1_000  # characters that one "..." may stand for

CELL = "\t"  # between two cells of a table row
LINE = "\v"  # a line break that isn't just a wrapped sentence: nothing may be left out across it
ROW = "\n"  # between table rows, list items and paragraphs: a quote must copy this line break

EMPHASIS = re.compile(r"(?<![\w*])[*_]++(?=\S)|(?<=[^\s*_])[*_]++(?!\w)|`")
LETTER_OR_DIGIT = re.compile(r"[^\W_]")

# How a line looks that is a table row, starts a list item or heading, or goes on with the sentence or record before.
TABLE_ROW = re.compile(r"[|\t]|[^\s.!?:] {2,}\S|[,;](?!\s|$|\d{3}(?!\d))")
ITEM = re.compile(r"\s*(?:[-*+•#]+|\d+[.)]|\w[.)])\s")
CONTINUATION = re.compile(r"\s*(?:\"|[a-z](?![\w -]{0,30}:(?:\s|$)))")

ELLIPSIS = re.compile(r"[\[(]\.{3}[\])]|\.{3,}")
NOT = r"no|not|never|none|nobody|nothing|neither|nor|cannot|without|unless|except|hardly|barely|\w*n't"
AFTER_NOT = re.compile(rf"\b(?:{NOT})(?: \w+){{0,2}} $", re.IGNORECASE)  # "not yet been "
CHANGES_MEANING = re.compile(  # in what "..." leaves out
    rf"\b(?:{NOT}|fail\w*)\b"
    r"|[.!?][\"')\]]*(?=\s)|;"  # the end of a sentence
    r"|[{}]"  # the end of a JSON record
    rf"|[{LINE}{ROW}]",
    re.IGNORECASE,
)
INSIDE_A_WORD = (  # or a number, a date or "can't"
    r"(?:(?<=\w)(?=\w)|(?<=\w)(?=-\w)|(?<=\w-)(?=\w)|(?<=n)(?='t)"
    r"|(?<=\d)(?=[.,/:]\d)|(?<=\d[.,/:])(?=\d)|(?<=-)(?=[$€£¥]?\d)|(?<=-[$€£¥])(?=\d))"
)


@dataclass
class Passage:
    """A text of the run in which a quote may stand. A quote never spans two passages."""

    where: str
    text: str
    values: set[str] = field(default_factory=set)  # whole fields and cells: these count however short they are


def check_quotes(quotes: list[str], bundle: RunBundle) -> list[dict]:
    """For each quote {quote, where, verified}. `where` is empty if it isn't verified."""
    passages = list(passages_of(bundle)) if quotes else []
    checked = []
    for quote in quotes:
        where = find(quote, passages)
        checked.append({"quote": quote, "where": where or "", "verified": where is not None})
    return checked


# --- What counts as evidence


def passages_of(bundle: RunBundle) -> Iterator[Passage]:
    """What the agent produced, then what it did and saw. The user's words and the skill's instructions prove nothing."""
    for name in sorted(bundle.files):
        document = bundle.document(name)
        if document:
            is_csv = name.lower().endswith((".csv", ".tsv"))
            passages = list(read_text(name, document.text, only_rows=is_csv or document.sheets is not None))
            if is_csv:
                passages[0].values |= csv_values(document.text, CELL if name.lower().endswith(".tsv") else ",")
            yield from passages
    for step in sorted(bundle.trace.steps, key=lambda step: step.kind != "final"):
        where = "final answer" if step.kind == "final" else f"step {step.i}"
        if step.kind == "prompt":
            continue
        if step.name:
            yield Passage(where, uniform(step.name))
        if step.input is not None:
            yield from read_text(where, json_text(step.input))
        if step.output is not None and not loaded_instructions(step):
            yield from read_text(where, step.output)
        if step.text is not None:
            yield from read_text(where, step.text)


def read_text(where: str, text: str, only_rows: bool = False) -> Iterator[Passage]:
    """The text itself and, if it is JSON, each text in it without its escapes."""
    whole = uniform(text, only_rows)
    fields = json_values(text)
    cells = {
        cell for line in re.split(f"[{LINE}{ROW}]", whole) if CELL in line or only_rows for cell in line.split(CELL)
    }
    yield Passage(where, whole, cells | {uniform(value) for value in fields})
    for value in fields:
        if "\\" in json_text(value):
            yield Passage(where, uniform(value))


def json_values(text: str) -> list[str]:
    try:
        waiting = [json.loads(text, parse_int=str, parse_float=str)]
    except (ValueError, RecursionError):
        return []
    values = []
    while waiting:
        item = waiting.pop()
        if isinstance(item, (dict, list)):
            waiting += item.values() if isinstance(item, dict) else item
        else:
            values.append(item if isinstance(item, str) else json_text(item))
    return values


def csv_values(text: str, delimiter: str) -> set[str]:
    values = set()
    try:
        for row in csv.reader(text.splitlines(), delimiter=delimiter):
            values.update(uniform(cell) for cell in row)
    except csv.Error:
        pass  # damaged from here on: its short cells don't count
    return values


# --- One form for all texts


def same_style(text: str) -> str:
    """One style of quote marks, dashes and dots, and no emphasis."""
    text = unicodedata.normalize("NFC", safe(text)).replace("…", "...")
    text = re.sub(" ?— ?", " - ", text)  # it separates like a space does; other dashes can join a word or a range
    return EMPHASIS.sub("", text).translate(PLAIN)


def uniform(text: str, only_rows: bool = False) -> str:
    """`only_rows`: every line is a table row."""
    parts, before = [], None
    for line in same_style(text).splitlines():
        words = re.sub(r"[^\S\t]+", " ", line)
        words = re.sub(r" ?[|\t][ |\t]*", CELL, words).strip(f" {CELL}")
        if words and parts:
            parts.append(ROW if only_rows else break_between(before, line))
        if words:
            parts.append(words)
        before = line
    return "".join(parts)


def break_between(before: str, line: str) -> str:
    both_rows = TABLE_ROW.search(before) and TABLE_ROW.search(line)
    if not before.strip() or both_rows or ITEM.match(line):
        return ROW
    return " " if CONTINUATION.match(line) else LINE


# --- Finding a quote


def find(quote: str, passages: list[Passage]) -> str | None:
    """Where it stands, or None."""
    quote = same_style(quote).strip("| \t\r\n")
    if not LETTER_OR_DIGIT.search(quote):
        return None
    value = " ".join(quote.split())
    readings = [[quote]]  # the dots may be the run's own
    if ELLIPSIS.search(quote):
        readings.append([part for part in (p.strip("| \t\r\n") for p in ELLIPSIS.split(quote)) if part])
    patterns = [[pattern(part) for part in parts] for parts in readings if min(map(text_length, parts)) >= MIN_LENGTH]
    for passage in passages:
        if value in passage.values or any(stands_in(passage.text, parts) for parts in patterns):
            return passage.where
    return None


def text_length(part: str) -> int:
    return len(" ".join(part.replace("|", " ").split()))


def pattern(part: str) -> re.Pattern:
    regex = ""
    for piece in re.split(r"([\s|]+)", part):
        if not piece.strip(" |\t\r\n"):
            regex += f"[ {CELL}{LINE}{ROW}]" if "\n" in piece else f"[ {CELL}{LINE}]"
        else:
            regex += re.escape(piece)
    return re.compile(f"(?!{INSIDE_A_WORD}){regex}(?!{INSIDE_A_WORD})")


def stands_in(text: str, parts: list[re.Pattern]) -> bool:
    """All parts in order, with nothing important before the first or between two of them."""
    if not all(part.search(text) for part in parts):
        return False
    first, *others = parts
    for start in first.finditer(text):
        if AFTER_NOT.search(text[max(0, start.start() - 60) : start.start()]):
            continue
        end = start.end()
        for part in others:
            # The nearest place is enough: what is left out before a later one would include this omission.
            found = part.search(text, end, end + MAX_OMISSION + len(part.pattern))
            if not found or not may_leave_out(text, end, found.start()):
                break
            end = found.end()
        else:
            return True
    return False


def may_leave_out(text: str, start: int, end: int) -> bool:
    omitted = text[start:end]
    if omitted.strip() == "...":  # the run's own dots
        return True
    return len(omitted) <= MAX_OMISSION and not CHANGES_MEANING.search(text[start - 1 : end])
