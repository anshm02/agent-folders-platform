"""What the model is asked for, and one chance to repair what can't be used."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from evalcore import asking
from evalcore.asking import object_schema
from evalcore.cases import RULE_FIELDS
from evalcore.grader.tags import block
from evalcore.runqueue import valid_text

MODEL = "claude-sonnet-5-6"
EFFORT = "high"
TIMEOUT_S = 1800  # three tests take about three minutes
PROMPTS = Path(__file__).parent / "prompts"

TEXT, OBJECT = {"type": "string"}, {"type": "object"}
CRITERION = {
    **object_schema(
        id=TEXT,
        because=TEXT,  # first the sentence of the folder, then what is checked
        text=TEXT,
        kind={"type": "string", "enum": ["rule", "ai"]},
        stage=TEXT,
        rule={"type": "object", "properties": {"type": {"enum": list(RULE_FIELDS)}}, "required": ["type"]},
        instructions=TEXT,
    ),
    "required": ["id", "because", "text", "kind"],
}
CRITERIA = {"type": "array", "items": CRITERION}
FILES = {"type": "array", "items": object_schema(path=TEXT, text=TEXT)}
TEST = object_schema(
    id=TEXT, title=TEXT, prompt=TEXT, files=FILES, tools=OBJECT, expected=TEXT, criteria=CRITERIA
)  # fmt: skip
SCHEMAS = {
    "tests": object_schema(tests={"type": "array", "items": TEST}),
    "criteria": object_schema(criteria=CRITERIA),
}


class DraftingError(Exception):
    """Nothing could be drafted. The message says why."""


@dataclass(frozen=True)
class Question:
    wanted: str  # tests | criteria
    system: str
    prompt: str
    model: str
    schema: dict | None = None  # another one than SCHEMAS has for what is wanted


@dataclass
class Item:
    """One test or criterion as the model wrote it, and what is wrong with it."""

    written: object
    problems: list[str]


def fill(name: str, **parts: str) -> str:
    """A prompt with its {places} filled in, in one pass, so that one inside a folder's text stays text."""
    template = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    return re.sub(r"\{(\w+)\}", lambda found: parts.get(found[1], found[0]), template)


def ask(question: Question) -> tuple[list, float]:
    """The tests or criteria as written, and the cost."""

    def problem_with(answer) -> str | None:
        found = answer.get(question.wanted) if isinstance(answer, dict) else None
        return None if isinstance(found, list) and found else f"it has no list of {question.wanted}"

    answer, cost = asking.ask(
        who="Drafting", error=DraftingError, model=question.model, effort=EFFORT, system=question.system,
        prompt=question.prompt, schema=question.schema or SCHEMAS[question.wanted], problem_with=problem_with,
        timeout_s=TIMEOUT_S,
    )  # fmt: skip
    return without_broken_characters(answer[question.wanted]), cost


def without_broken_characters(value):
    """Models can write half an emoji, which no file and no run can hold."""
    return json.loads(valid_text(json.dumps(value, ensure_ascii=False)))


def check_and_repair(
    question: Question, written: list, problems_with: Callable[[object], list[str]], enough: int | None = None
) -> tuple[list[Item], float | None]:
    """Every item, with what is still wrong after one repair request. `enough` good ones need no repair.

    The cost is None if it isn't known, because the request got no usable answer.
    """
    items = [Item(one, problems_with(one)) for one in written]
    broken = [item for item in items if item.problems]
    if not broken or (enough is not None and len(items) - len(broken) >= enough):
        return items, 0.0
    try:
        repaired, cost = ask(repair_of(question, broken))
    except DraftingError:  # the good ones still count
        return items, None
    if len(repaired) == len(broken):  # otherwise nobody can tell which is which
        for item, new in zip(broken, repaired, strict=True):
            item.written, item.problems = new, problems_with(new)
    return items, cost


def repair_of(question: Question, broken: list[Item]) -> Question:
    rejected = "\n\n".join(
        f"{json.dumps(item.written, ensure_ascii=False)}\nWhat is wrong with it:\n"
        + "\n".join(f"- {problem}" for problem in item.problems)
        for item in broken
    )
    request = fill("repair", wanted=question.wanted, rejected=block("output", rejected))
    return Question(question.wanted, question.system, f"{question.prompt}\n\n{request}", question.model, question.schema)
