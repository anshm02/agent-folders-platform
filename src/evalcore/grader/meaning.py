"""Does a quote say what the run says there? It may not hide a word that turns the meaning around, cut a number or
a word short, or leave out that a box is not ticked.
"""

import re

from evalcore.grader.normalise import LINE, ROW

MAX_OMISSION = 200  # characters that one "..." may stand for

NOT = r"no|not|never|none|nobody|nothing|neither|nor|cannot|\w*n't|without|hardly|barely"
REJECTED = r"false|fail\w*|reject\w*|den(?:y|ied|ies)|declin\w*|refus\w*|pending"
CONDITION = r"if|unless|except|only when|subject to|provided|until|as long as|but not"

HIDDEN_BEFORE = re.compile(  # "not yet been ", "failed to "
    rf"\b(?:(?:{NOT}|unless|except)(?:[ {LINE}]\w+){{0,2}}|(?:{REJECTED})(?: (?:to|that|by|the|a))*)[ {LINE}]$",
    re.IGNORECASE,
)
HIDDEN_AFTER = re.compile(rf"[,;]?[ {LINE}](?:only )?(?:{CONDITION}|pending)\b", re.IGNORECASE)
HIDDEN_BETWEEN = re.compile(
    rf"\b(?:{NOT}|{REJECTED}|{CONDITION})\b"
    r"|[.!?][\"')\]]*(?=\s)|;"  # the end of a sentence
    r"|[{}]|\[ \]|☐"  # the end of a JSON record, an open box
    rf"|[{LINE}{ROW}]",
    re.IGNORECASE,
)
BOX = re.compile(r"\[(.)\]|[☐☑☒]")
OPEN_BOXES = ("[ ]", "☐")

INSIDE = re.compile(  # a place inside a word, a number with its sign and unit, a date or "can't"
    r"(?<=\w)(?=\w)|(?<=\w)(?=-\w)|(?<=\w-)(?=\w)|(?<=n)(?='t)"
    r"|(?<=\d)(?=[.,/:']\d)|(?<=\d[.,/:'])(?=\d)|(?<=\d)(?= \d{3}(?!\d))|(?<=\d )(?=\d{3}(?!\d))"
    r"|(?<=-)(?=[$€£¥]?\d)|(?<=-[$€£¥])(?=\d)|(?<=\d)(?=-(?!\w))"
    r"|(?<=\d)(?= ?%)|(?<=\d)(?= ?(?i:thousand|million|billion|trillion|[km]|[bmt]n)\b)"
)


def may_start_at(text: str, start: int) -> bool:
    before = text[max(0, start - 60) : start]
    return not INSIDE.match(text, start) and not HIDDEN_BEFORE.search(before) and not hides_open_box(text, start)


def hides_open_box(text: str, start: int) -> bool:
    """The last box before the quote on its line, unless the quote brings its own."""
    line_start = max(text.rfind(end, max(0, start - 1_000), start) for end in (LINE, ROW))
    open_box = max(text.rfind(box, max(line_start, start - 1_000, 0), start) for box in OPEN_BOXES)
    return open_box >= 0 and not BOX.search(text, open_box + 1, start) and not BOX.match(text, start)


def may_end_at(text: str, end: int) -> bool:
    return not INSIDE.match(text, end) and not HIDDEN_AFTER.match(text, end)


def may_leave_out(text: str, start: int, end: int) -> bool:
    if INSIDE.match(text, start) or INSIDE.match(text, end):
        return False
    omitted = text[start:end]
    if omitted.strip() == "...":  # the run's own dots
        return True
    return len(omitted) <= MAX_OMISSION and not HIDDEN_BETWEEN.search(text[start - 1 : end])
