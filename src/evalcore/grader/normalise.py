"""One form for all texts, so that a quote can be compared with the run.

Quote marks, dashes, dots and Markdown emphasis get one style. Exactly one character stands between two words: a
space, or CELL, LINE or ROW where a quote or an omission could join things that don't belong together.
"""

import json
import re
import unicodedata

from evalcore.grader.tags import safe
from evalcore.matching import PLAIN

CELL = "\t"  # between two cells of a table row; an empty cell leaves two in a row
LINE = "\v"  # a line break that isn't just a wrapped sentence: nothing may be left out across it
ROW = "\n"  # between table rows and list items: a quote must copy this line break
PARAGRAPH = "\n\n"  # an empty line; for a quote it is the same as ROW

LINE_BREAK = re.compile(r"\r\n?|[\v\f\x1c-\x1e\x85\u2028\u2029]")
EMPHASIS = re.compile(r"(?<![\w*])[*_]++(?=\S)|(?<=[^\s*_])[*_]++(?!\w)|`")
RULER = re.compile(r"^(?=[^\n]*\|)(?=[^\n]*-)[ \t|:+-]++$\n?", re.MULTILINE)  # |---|---|

# How a line looks that is a table row, starts a list item or heading, or goes on with the sentence or record before.
TABLE_ROW = re.compile(r"[|\t]|[^\s.!?:] {2,}\S|[,;](?!\s|$|\d{3}(?!\d))")
ITEM = re.compile(r"\s*(?:[-*+•#]+|\d+[.)]|\w[.)])\s")
CONTINUATION = re.compile(r"\s*(?:\"|[a-z](?![\w -]{0,30}:(?:\s|$)))")

STRING = r'"(?:[^"\\]|\\.)*+(?:"|$)'
OUTSIDE_STRINGS = re.compile(rf"({STRING})|\s+", re.DOTALL)
JSON_FIELD = re.compile(
    rf'(?:(?P<key>{STRING}):)?(?P<value>{STRING}|[^\s"{{}}\[\],:]++)(?!:)|{STRING}:|.', re.DOTALL
)  # fmt: skip


def uniform(text: str, only_rows: bool = False) -> str:
    """`only_rows`: every line is a table row."""
    text = unicodedata.normalize("NFC", safe(text)).replace("…", "...")
    if "—" in text:
        text = re.sub(" ?— ?", " - ", text)  # it separates like a space does; other dashes can join a word or a range
    text = EMPHASIS.sub("", text).translate(PLAIN)
    text = RULER.sub("", LINE_BREAK.sub("\n", text))

    parts, blank, row_before = [], False, False
    for line in text.split("\n"):
        words = line.strip(" \t|\u00a0")  # without a row's outer bars
        if not words:
            blank = True
            continue
        row = only_rows or TABLE_ROW.search(line) is not None
        if parts:
            if blank and not only_rows:
                parts.append(PARAGRAPH)
            elif blank or (row and row_before) or ITEM.match(line):
                parts.append(ROW)
            else:
                parts.append(" " if CONTINUATION.match(line) else LINE)
        parts.append(words)
        blank, row_before = False, row
    text = re.sub(r"[^\S\t\n\v]+", " ", "".join(parts))
    return re.sub(r" ?[|\t] ?", CELL, text)


def tight(json_like: str) -> str:
    """JSON, or a part of it, without the spaces between its parts."""
    return OUTSIDE_STRINGS.sub(lambda found: found[1] or "", json_like)


def json_fields(tight_json: str) -> list[re.Match]:
    """Every text, number or word in it that isn't a name, as matches with a `value` and, if it has one, a `key`."""
    return [field for field in JSON_FIELD.finditer(tight_json) if field["value"]]


def is_json(text: str) -> bool:
    try:
        return isinstance(json.loads(text), (dict, list))
    except (ValueError, RecursionError):
        return False
