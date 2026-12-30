"""Documents as they would look on paper: invoices and letters, emails, tables, and what a program writes.

A paper is made of parts that a template draws. Whatever a test marks is shown with a highlighter.
"""

import csv
import io
import json
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from email import message_from_string, policy
from email.errors import MessageError
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path

from markupsafe import Markup, escape

from evalcore import documents, sentences
from evalcore.web import content, markdown

MOST_ROWS = 60
READ_TIMEOUT_S = 20
HEADERS = ("From", "To", "Cc", "Date", "Subject", "Attachments")
HEADER = re.compile(r"^(From|To|Cc|Date|Sent|Subject|Attachments?):", re.IGNORECASE | re.MULTILINE)
FACT = re.compile(r"([^:|]{2,40}?)\s*:\s+(\S.*)")
GAP = re.compile(r"\s{2,}|\t+|\s*\|\s*")
NUMBER = re.compile(r"[-−+(]?\s*[$€£]?\s*\d[\d.,\s]*\)?\s*(%|[A-Z]{3}|[$€£])?")
TAG = re.compile(r"(<[^>]+>)")
TABLE = re.compile(r"<table>.*?</table>", re.DOTALL)
ROW = re.compile(r"<tr>(.*?)</tr>", re.DOTALL)
CELL = re.compile(r"<(t[hd])(?: class=\"(right)\")?>(.*?)</t[hd]>", re.DOTALL)
ONE_WORD = re.compile(r"(?:<strong>)?[^<\s]{1,16}(?:</strong>)?")
APOSTROPHE = re.compile(r"(?<=\w)(?:'|&#39;)(?=\w)")


@dataclass(frozen=True)
class Cell:
    html: Markup
    is_number: bool = False


@dataclass(frozen=True)
class Part:
    """`kind` is facts, table, text or html. Only the fields for this kind are filled."""

    kind: str
    facts: list[tuple[str, Markup]] = field(default_factory=list)
    title: str = ""
    header: list[Cell] = field(default_factory=list)
    rows: list[list[Cell]] = field(default_factory=list)
    left_out: int = 0
    html: Markup = Markup("")


@dataclass(frozen=True)
class Paper:
    name: str
    title: str  # what a person would call it
    kind: str  # email | table | page | data | unreadable
    parts: list[Part]


def read(name: str, path: Path, marks: Sequence[str] = ()) -> Paper:
    """The file at `path`, which people know as `name`."""
    document = _read(name, path)
    if document is None:
        return unreadable(name)
    return of_text(name, document.text, marks)


def has_marks(paper: Paper) -> bool:
    """Whether what was to be marked was found."""
    shown = [piece for part in paper.parts for piece in (
        part.html, *(value for _, value in part.facts), *(cell.html for row in part.rows for cell in row))]  # fmt: skip
    return any("<mark>" in piece for piece in shown)


def unreadable(name: str) -> Paper:
    return Paper(name, _title(name), "unreadable", [])


def _read(name: str, path: Path) -> documents.Document | None:
    """Stored files have no ending, and what a file is depends on it."""
    suffix = Path(name).suffix
    if path.suffix == suffix:
        return documents.read(path, READ_TIMEOUT_S)
    with tempfile.TemporaryDirectory() as temp:
        named = Path(temp, f"file{suffix}")
        named.symlink_to(path.absolute())
        return documents.read(named, READ_TIMEOUT_S)


def of_text(name: str, text: str, marks: Sequence[str] = ()) -> Paper:
    suffix = name.rpartition(".")[2].lower()
    makers = {"csv": _table, "tsv": _table, "xlsx": _table, "xlsm": _table, "json": _data, "md": _page, "markdown": _page}
    if suffix == "eml" or (suffix in ("txt", "md") and len(HEADER.findall(text[:600])) >= 3):
        kind, parts = "email", _email(text, marks)
    else:
        maker = makers.get(suffix, _plain_text)
        kind = {_table: "table", _data: "data"}.get(maker, "page")
        parts = maker(text, marks)
    return Paper(name, _title(name), kind, parts)


def _title(name: str) -> str:
    return sentences.readable(name.rpartition("/")[2].rpartition(".")[0] or name)


def typeset(text: str) -> str:
    """With the apostrophe of printed text, so that what the AI wrote looks like the rest of the page."""
    return type(text)(APOSTROPHE.sub("’", text))


# --- the highlighter


def highlight(text: str, marks: Sequence[str]) -> Markup:
    """Plain text as markup, with the marked words in <mark>."""
    return mark(escape(text), marks)


def mark(html: Markup, marks: Sequence[str]) -> Markup:
    """The same for markup. Words are found only within one piece of text, not across tags."""
    wanted = [pattern for one in marks if (pattern := _pattern(one))]
    if not wanted:
        return html
    pieces = TAG.split(str(html))
    return Markup("".join(piece if TAG.fullmatch(piece) else _mark_piece(piece, wanted) for piece in pieces))


def _pattern(text: str) -> str | None:
    words = [re.escape(word) for word in re.sub(r"[*_`#|]", " ", text).split()]
    if not words:
        return None
    start = r"(?<!\w)" if re.match(r"\w", words[0]) else ""
    end = r"(?!\w)" if re.search(r"\w$", words[-1]) else ""
    return start + r"\s+".join(words) + end


def _mark_piece(piece: str, wanted: list[str]) -> str:
    text, done, place = unescape(piece), [], 0
    for found in re.finditer("|".join(wanted), text, re.IGNORECASE):
        done += [str(escape(text[place : found.start()])), f"<mark>{escape(found[0])}</mark>"]
        place = found.end()
    return "".join([*done, str(escape(text[place:]))]) if done else piece


# --- the kinds


def _page(text: str, marks: Sequence[str]) -> list[Part]:
    return [Part("html", html=mark(prose(text), marks))]


def prose(text: str) -> Markup:
    """Markdown below the title of a page. Links show where they lead and can't be followed: in an invoice or an answer
    they may be a trap."""
    html = str(markdown.to_html(text, under=1, has_links=False))
    return Markup(TABLE.sub(lambda found: _laid_out(found[0]), html))


def _laid_out(table: str) -> str:
    """Names with one row of values wrap like words, however many they are. A longer table can be moved sideways where
    it is too wide, so that no word or date is broken."""
    rows = [CELL.findall(row) for row in ROW.findall(table)]
    if len(rows) == 2 and len(rows[0]) == len(rows[1]):
        named = zip(rows[0], rows[1], strict=True)
        facts = (f"<div><dt>{name}</dt><dd>{value}</dd></div>" for (*_, name), (*_, value) in named)
        return f'<dl class="facts">{"".join(facts)}</dl>'
    return f'<div class="wide-table" tabindex="0" role="region" aria-label="Table">{CELL.sub(_cell, table)}</div>'


def _cell(found: re.Match) -> str:
    tag, side, inside = found.groups()
    names = " ".join(filter(None, [side, "whole" if ONE_WORD.fullmatch(inside) else ""]))
    return f'<{tag} class="{names}">{inside}</{tag}>'


def _email(text: str, marks: Sequence[str]) -> list[Part]:
    try:
        message = message_from_string(text.lstrip(), policy=policy.default)
        body = message.get_body(("plain", "html"))
        written = body.get_content() if body else message.get_payload()
        headers = [(name, str(message[name])) for name in HEADERS if message[name]]
        attached = [part.get_filename() for part in message.iter_attachments() if part.get_filename()]
    except (MessageError, KeyError, LookupError, ValueError, AttributeError):
        return _plain_text(text, marks)
    if attached and not message["Attachments"]:
        headers.append(("Attachments", ", ".join(attached)))
    facts = [(name, highlight(_day(value) if name == "Date" else value, marks)) for name, value in headers]
    return [Part("facts", facts=facts), Part("text", html=highlight(str(written).strip(), marks))]


def _day(sent: str) -> str:
    """`Thu, 17 Dec 2026 15:42:00 -0800` as people write it."""
    try:
        at = parsedate_to_datetime(sent)
    except ValueError:
        return sent
    return f"{at:%a, %b} {at.day}, {at.year}, {at:%H:%M}"


def _table(text: str, marks: Sequence[str]) -> list[Part]:
    try:
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    try:
        rows = [row for row in csv.reader(io.StringIO(text, newline=None), dialect) if any(cell.strip() for cell in row)]
    except csv.Error:
        rows = []
    if not rows or max(map(len, rows)) < 2:
        return _plain_text(text, marks)
    return [_rows_part(rows[0], rows[1:], marks)]


def _rows_part(header: Sequence[str], rows: list[Sequence[str]], marks: Sequence[str], title: str = "") -> Part:
    width = max(len(header), *(len(row) for row in rows), 0) if rows else len(header)
    numeric = [
        bool(rows) and all(NUMBER.fullmatch(row[place].strip()) for row in rows if place < len(row) and row[place].strip())
        for place in range(width)
    ]
    cells = [
        [Cell(highlight(row[place] if place < len(row) else "", marks), numeric[place]) for place in range(width)]
        for row in rows[:MOST_ROWS]
    ]
    names = [Cell(escape(sentences.readable(header[place]) if place < len(header) else ""), numeric[place])
             for place in range(width)]  # fmt: skip
    return Part("table", title=title, header=names, rows=cells, left_out=max(0, len(rows) - MOST_ROWS))


def _data(text: str, marks: Sequence[str]) -> list[Part]:
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return _plain_text(text, marks)
    return of_value(value, marks) or _plain_text(text, marks)


def of_value(value, marks: Sequence[str] = (), title: str = "") -> list[Part]:
    """What a program writes: names with values, and lists of similar things as tables."""
    if isinstance(value, list) and value and all(isinstance(one, dict) for one in value):
        columns = list(dict.fromkeys(name for one in value for name in one))
        rows = [[_in_words(one.get(name)) for name in columns] for one in value]
        return [_rows_part(columns, rows, marks, title)]
    if not isinstance(value, dict):
        return [Part("text", title=title, html=highlight(_in_words(value), marks))]
    simple = {name: one for name, one in value.items() if not _is_nested(one)}
    parts = []
    if simple:
        facts = [(sentences.readable(str(name)), highlight(_in_words(one), marks)) for name, one in simple.items()]
        parts.append(Part("facts", title=title, facts=facts))
    for name, one in value.items():
        if name not in simple:
            parts += of_value(one, marks, sentences.readable(str(name)))
    return parts


def _is_nested(value) -> bool:
    return isinstance(value, dict) or (isinstance(value, list) and any(isinstance(one, (dict, list)) for one in value))


def _in_words(value) -> str:
    if value is None or value == [] or value == "":
        return "–"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list) and not _is_nested(value):
        return ", ".join(map(str, value))
    return content.as_yaml(value) if isinstance(value, (dict, list)) else str(value)


def _plain_text(text: str, marks: Sequence[str]) -> list[Part]:
    """Blocks of `Name: value` become facts, and lines in columns a table. The rest stays as it was typed."""
    parts = []
    for block in re.split(r"\n\s*\n", text.strip("\n")):
        lines = [line for line in block.splitlines() if line.strip()]
        facts = [FACT.fullmatch(line.lstrip()) for line in lines]
        columns = [GAP.split(line.strip(" |\t")) for line in lines]
        if len(lines) > 1 and all(facts):
            parts.append(Part("facts", facts=[(found[1].strip(), highlight(found[2].strip(), marks)) for found in facts]))
        elif len(lines) > 2 and len(columns[0]) > 1 and len({len(row) for row in columns}) == 1:
            rows = [row for row in columns[1:] if not all(set(cell) <= set("-=: ") for cell in row)]
            parts.append(_rows_part(columns[0], rows, marks))
        elif lines:
            parts.append(Part("text", html=highlight("\n".join(lines), marks)))
    return parts
