"""Does a quote say what the run says there? It may not hide a word that turns the meaning around, cut a number or
a word short, or leave out that a box is not ticked.

The rules look only at the quote's own sentence, line or table row. What stands beside it shows in the context.
"""

import re

from evalcore.grader.normalise import CELL, LINE, ROW

MAX_OMISSION = 200  # characters that one "..." may stand for

# --- Words that turn the meaning around

NOT = r"no|not|never|none|nobody|nothing|neither|nor|cannot|\w*n't|without|hardly|barely"
REJECTED = r"false|fail\w*|reject\w*|den(?:y|ied|ies)|declin\w*|refus\w*|pending"
CONDITION = r"if|unless|except|only when|subject to|provided|until|as long as|but not"
SENTENCE_END = r"[.!?][\"')\]]*(?=\s)"

BEFORE = re.compile(  # "not yet been |approved", "failed to |post the entry"
    rf"\b(?:(?:{NOT}|unless|except)(?: \w+){{0,2}}|(?:{REJECTED})(?: (?:to|that|by|the|a))*) $", re.IGNORECASE
)
CONDITION_AFTER = re.compile(rf"[,;]? (?:only )?(?:{CONDITION}|pending)\b", re.IGNORECASE)  # "approved| only if"
VALUE_AFTER = re.compile(  # "Approved|: no", '"cleared":| false', "| Approved |no |"
    rf"(?::|(?<=:)) ?\"?(?:{NOT}|{REJECTED})\b|{CELL}(?:no|not|none|never|false)\b", re.IGNORECASE
)
ENDED = re.compile(r"(?<=[.!?])|(?<=[.!?][\"')\]])")  # the quote has its whole sentence
LEFT_OUT = re.compile(  # in what "..." stands for: also the end of a sentence, line or JSON record, and an open box
    rf"\b(?:{NOT}|{REJECTED}|{CONDITION})\b|{SENTENCE_END}|[;{{}}{LINE}{ROW}☐]|\[ \]", re.IGNORECASE
)

BOX = re.compile(r"\[(.)\]|[☐☑☒]")
OPEN_BOXES = ("[ ]", "☐")

# --- Places where a quote may not start or end. In the examples, | is the place.

WORD = r"(?<=\w)(?=\w)|(?<=\w)(?=-\w)|(?<=\w-)(?=\w)|(?<=n)(?='t)"  # dis|approved, non-|compliant, can|'t
NUMBER = (
    r"(?<=\d)(?=[./:']\d)|(?<=\d[./:'])(?=\d)"  # 1250|.75, 21/|12/2026
    r"|(?<=\d)(?=[, ]\d{3}(?!\d))|(?<=\d[, ])(?=\d{3}(?!\d))"  # 1|,250 and 1 |250
    r"|(?<=\d)(?=,\d\d?(?!\d))|(?<=\d,)(?=\d\d?(?!\d))"  # 250|,00
)
SIGN = r"(?<=-)(?=[$€£¥]?\d)|(?<=-[$€£¥])(?=\d)|(?<=\d)(?=-(?!\w))"  # -|500, -$|500, 500|-
UNIT = r"(?<=\d)(?= ?(?:%|(?i:thousand|million|billion|trillion|[km]|[bmt]n)\b))"  # 50|%, 5| million
CUTS = re.compile(f"{WORD}|{NUMBER}|{SIGN}|{UNIT}")


def may_start_at(text: str, start: int) -> bool:
    before = text[max(0, start - 60) : start]
    return not CUTS.match(text, start) and not BEFORE.search(before) and not hides_open_box(text, start)


def hides_open_box(text: str, start: int) -> bool:
    """The last box before the quote on its line, unless the quote brings its own."""
    near = max(0, start - 1_000)
    line_start = max(near, *(text.rfind(end, near, start) for end in (LINE, ROW)))
    open_box = max(text.rfind(box, line_start, start) for box in OPEN_BOXES)
    return open_box >= 0 and not BOX.search(text, open_box + 1, start) and not BOX.match(text, start)


def may_end_at(text: str, end: int) -> bool:
    if CUTS.match(text, end) or VALUE_AFTER.match(text, end):
        return False
    return bool(ENDED.match(text, end)) or not CONDITION_AFTER.match(text, end)


def may_leave_out(text: str, start: int, end: int) -> bool:
    if CUTS.match(text, start) or CUTS.match(text, end):
        return False
    omitted = text[start:end]
    if omitted.strip() == "...":  # the run's own dots
        return True
    return len(omitted) <= MAX_OMISSION and not LEFT_OUT.search(text[start - 1 : end])
