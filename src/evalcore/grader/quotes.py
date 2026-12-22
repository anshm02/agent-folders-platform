"""Is a quote really in the run, and does it prove something?

A quote may differ from the run in spacing, quote marks, dashes, Markdown emphasis and the spaces of JSON, may join
neighbouring table cells with " | ", ", " or ",", and may leave out words with "...". Everything else must be the same.
When in doubt a quote is refused, because a false pass is the worst error.
"""

import re
from dataclasses import dataclass

from evalcore.bundle import RunBundle
from evalcore.grader.context import context_of
from evalcore.grader.meaning import MAX_OMISSION, may_end_at, may_leave_out, may_start_at
from evalcore.grader.normalise import CELL, LINE, PARAGRAPH, ROW, tight, uniform
from evalcore.grader.passages import MIN_LENGTH, Passage, passages_of, task_passages
from evalcore.matching import as_number

LETTER_OR_DIGIT = re.compile(r"[^\W_]")
ELLIPSIS = re.compile(r"[\[(]\.{3}[\])]|\.{3,}|[\[(]…[\])]|…")
IN_QUOTATION_MARKS = re.compile(r"\s*[\"“„«](.*)[\"”“»]\s*", re.DOTALL)
SPACING = {  # in a quote: what it may stand for in the run
    " ": f"[ {CELL}{LINE}]",
    ROW: f"(?:[ {CELL}{LINE}]|{ROW}{{1,2}})",
    ", ": f"(?:, |,{LINE}|{CELL})",
    ",": f"(?:,|{CELL})",
}
PIECES = re.compile(rf"(, |,(?!\d{{3}}(?!\d))| |{ROW})")  # a comma that groups a number stays as it is
ONE_WORD = re.compile(r"\W*(?:[\w./:'+$€£¥%-]|,(?=\d{3}(?!\d)))+\W*")
DATE = re.compile(r"\W*(?:\d\d?\.? [^\W\d]+|[^\W\d]+ \d\d?,?) \d{4}\W*")  # 21 December 2026, December 21, 2026


@dataclass
class Evidence:
    quote: str
    where: str = ""  # empty if the quote isn't in the run
    context: str = ""
    is_proof: bool = False  # verified, and enough for a pass on its own

    @property
    def verified(self) -> bool:
        return bool(self.where)

    def to_dict(self) -> dict:
        return {"quote": self.quote, "where": self.where, "verified": self.verified, "context": self.context}


def check_quotes(quotes: list[str], bundle: RunBundle) -> list[dict]:
    """For each quote {quote, where, verified, context}."""
    return [evidence.to_dict() for evidence in look_up(quotes, bundle)]


def look_up(quotes: list[str], bundle: RunBundle) -> list[Evidence]:
    if not quotes:
        return []
    passages, task = passages_of(bundle), task_passages(bundle)
    return [look_up_one(quote, passages, task) for quote in quotes]


def look_up_one(quote: str, passages: list[Passage], task: list[Passage]) -> Evidence:
    """The first place that proves something, or else the first place."""
    if not LETTER_OR_DIGIT.search(quote):
        return Evidence(quote)
    forms = [Form(quote)]
    if inner := IN_QUOTATION_MARKS.fullmatch(quote):
        forms.append(Form(inner[1]))
    from_task = any(form.find_in(passage) for form in forms for passage in task)
    best = Evidence(quote)
    for passage in passages:
        if passage.is_input and from_task:  # the agent only passed it on
            continue
        found = next(filter(None, (form.find_in(passage) for form in forms)), None)
        if found:
            text, start, end, is_bare = found
            is_proof = passage.can_prove and (passage.is_call or not (is_bare or is_bare_value(quote)))
            if is_proof or not best.verified:
                best = Evidence(quote, passage.where, context_of(text, start, end), is_proof)
            if is_proof:
                break
    return best


def is_bare_value(quote: str) -> bool:
    """One word, number or date: without its name, label or row it doesn't say what it is about."""
    return bool(ONE_WORD.fullmatch(quote) or DATE.fullmatch(quote)) or as_number(quote) is not None


class Form:
    """A quote made ready for the search. Its dots may be the run's own or stand for left-out words."""

    def __init__(self, quote: str):
        whole = uniform(quote, only_rows=True)
        parts = [part for part in (uniform(p, only_rows=True) for p in ELLIPSIS.split(quote)) if part]
        readings = [[whole]] if len(parts) == 1 and parts[0] == whole else [[whole], parts]
        self.short = {whole, tight(whole)}
        self.plain = as_patterns(readings)
        self.tight = as_patterns([[tight(part) for part in reading] for reading in readings])

    def find_in(self, passage: Passage) -> tuple[str, int, int, bool] | None:
        """The text, start and end, and whether it is only a bare short value."""
        for parts in self.tight if passage.compact else self.plain:
            if place := find_parts(passage.text, parts):
                return passage.text, *place, False
        for values, is_bare in ((passage.named_values, False), (passage.values, True)):
            for quote in self.short:
                if quote in values:
                    return *values[quote], is_bare
        return None


def as_patterns(readings: list[list[str]]) -> list[list[re.Pattern]]:
    long_enough = (parts for parts in readings if all(length_of(part) >= MIN_LENGTH for part in parts) and parts)
    return [[pattern(part) for part in parts] for parts in long_enough]


def length_of(part: str) -> int:
    return len(" ".join(part.split()))


def pattern(part: str) -> re.Pattern:
    pieces = PIECES.split(part.replace(PARAGRAPH, ROW))
    return re.compile("".join(SPACING.get(piece) or re.escape(piece) for piece in pieces))


def find_parts(text: str, parts: list[re.Pattern]) -> tuple[int, int] | None:
    """All parts in order, with nothing important hidden before, between or after them."""
    if not all(part.search(text) for part in parts):
        return None
    first, *others = parts
    for start in first.finditer(text):
        if not may_start_at(text, start.start()):
            continue
        end = start.end()
        for part in others:
            # The nearest place is enough: what is left out before a later one would include this omission.
            found = part.search(text, end, end + MAX_OMISSION + len(part.pattern))
            if not found or not may_leave_out(text, end, found.start()):
                break
            end = found.end()
        else:
            if may_end_at(text, end):
                return start.start(), end
    return None
