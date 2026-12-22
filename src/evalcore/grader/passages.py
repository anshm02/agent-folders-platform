"""The texts of a run that can prove something, and where each one stands."""

import csv
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property

from evalcore.bundle import RunBundle
from evalcore.documents import cell_text
from evalcore.grader.normalise import CELL, LINE, ROW, is_json, json_fields, tight, uniform
from evalcore.grader.steps import TestedFolder, loaded_instructions, result_of
from evalcore.matching import PLAIN, json_text
from evalcore.trace import Step

MIN_LENGTH = 8  # characters; what is shorter counts only as a whole value, row or labelled value
TEXTS_APART = "\f"  # between texts that no quote may join
LABELLED = re.compile(r"\w[^:]*: \S")
WRITERS = ("Write", "Edit", "MultiEdit", "NotebookEdit")


Place = tuple[str, int, int]  # a text, and where in it something starts and ends


@dataclass
class Passage:
    """A quote never spans two passages."""

    where: str
    text: str  # in the uniform form
    compact: str = ""  # only for JSON: the text without the spaces between its parts
    is_table: bool = False
    is_input: bool = False
    is_call: bool = False  # the name of a tool, which proves that it was called
    can_prove: bool = True  # False: true to the run, but not enough for a pass on its own

    @cached_property
    def values(self) -> dict[str, Place]:
        """Short whole cells and fields, each with its first place. On their own they don't say what they are."""
        found = {}
        for start, line in self.lines():
            if CELL in line or self.is_table:
                for cell in re.finditer(f"[^{CELL}]+", line):
                    add_short(found, self.text, start + cell.start(), start + cell.end())
        for field in self.fields:
            quoted = field["value"].startswith('"')  # without its quotation marks
            add_short(found, self.plain_compact, field.start("value") + quoted, field.end("value") - quoted)
        return found

    @cached_property
    def named_values(self) -> dict[str, Place]:
        """Short whole rows, `label: value` lines and JSON fields with their name."""
        found = {}
        for start, line in self.lines():
            if CELL in line or LABELLED.match(line):
                add_short(found, self.text, start, start + len(line))
        for field in self.fields:
            if field["key"]:
                add_short(found, self.plain_compact, *field.span())
        return found

    def lines(self) -> Iterable[tuple[int, str]]:
        return ((line.start(), line[0]) for line in re.finditer(rf"[^{LINE}{ROW}{TEXTS_APART}]+", self.text))

    @cached_property
    def fields(self) -> list[re.Match]:
        """Taken before the quote marks get one style: a curly one inside a text would seem to end it."""
        return json_fields(self.compact)

    @cached_property
    def plain_compact(self) -> str:
        return self.compact.translate(PLAIN)  # character by character, so every place stays the same


def add_short(found: dict[str, Place], text: str, start: int, end: int) -> None:
    if end - start < MIN_LENGTH:
        found.setdefault(text[start:end], (text, start, end))


def passages_of(bundle: RunBundle) -> list[Passage]:
    """What the agent produced, then what it did and saw, then what can't prove a pass on its own.

    The user's words and the skill's instructions prove nothing.
    """
    passages = [passage for name in sorted(bundle.files) for passage in of_file(bundle, name)]
    folder = TestedFolder(bundle)
    steps = [step for step in bundle.trace.steps if step.kind != "prompt"]
    for step in sorted(steps, key=lambda step: step.kind != "final"):
        passages += of_step(step, folder.is_read_by(step))
    return sorted(passages, key=lambda passage: not passage.can_prove)


def task_passages(bundle: RunBundle) -> list[Passage]:
    prompts = [step.text for step in bundle.trace.steps if step.kind == "prompt"]
    return [passage for text in (bundle.case["prompt"], *prompts) for passage in of_text("task", text)]


def of_file(bundle: RunBundle, name: str) -> Iterator[Passage]:
    document = bundle.document(name)
    if document is None:
        return
    if document.sheets is not None:
        for sheet, rows in zip(document.sheet_names, document.sheets, strict=True):
            yield of_table(f"{name}, sheet {sheet}", rows)
    elif name.lower().endswith((".csv", ".tsv")):
        yield of_table(name, csv_rows(document.text, "\t" if name.lower().endswith(".tsv") else ","))
        yield Passage(name, uniform(document.text, only_rows=True))
    else:
        yield from of_text(name, document.text)


def of_table(where: str, rows: Iterable[list]) -> Passage:
    lines = ("\t".join(re.sub(r"[\s|]+", " ", cell_text(cell)) for cell in row) for row in rows)
    return Passage(where, uniform("\n".join(lines), only_rows=True), is_table=True)


def csv_rows(text: str, delimiter: str) -> Iterator[list[str]]:
    try:
        yield from csv.reader(text.splitlines(), delimiter=delimiter)
    except csv.Error:
        return  # damaged from here on: only the plain text counts


def of_step(step: Step, reads_folder: bool) -> Iterator[Passage]:
    if step.kind == "final":
        yield from of_text("final answer", step.text)
        return
    if step.text is not None:
        yield from of_text(f"step {step.i}, message", step.text)
    worked = step.output is not None and not step.is_error
    input_of = "" if worked else " of a failed call" if step.is_error else " of a call without a result"
    if step.name:
        yield Passage(f"step {step.i}, input{input_of}", uniform(step.name), is_call=True, can_prove=worked)
    # What was written counts as it stands in the final file: a draft may have been replaced.
    if step.input is not None and step.name not in WRITERS:
        where = f"step {step.i}, input{input_of}"
        yield from of_text(where, json_text(step.input), is_input=True, can_prove=worked)
    if step.output is not None and not loaded_instructions(step):
        where = f"step {step.i}, {'failed result' if step.is_error else 'result'}"
        where += " (the tested folder's own text)" if reads_folder else ""
        yield from of_text(where, result_of(step), can_prove=not reads_folder)


def of_text(where: str, text: str, **kind: bool) -> Iterator[Passage]:
    """The text and, if it is JSON, also without spaces between its parts and with its texts unescaped."""
    yield Passage(where, uniform(text), **kind)
    if is_json(text):
        compact = tight(text)
        whole = Passage(where, uniform(compact), compact, **kind)
        yield whole
        values = (field["value"] for field in whole.fields)
        escaped = [json.loads(value) for value in values if "\\" in value and len(value) > MIN_LENGTH]
        if escaped:
            yield Passage(where, TEXTS_APART.join(map(uniform, escaped)), **kind)
