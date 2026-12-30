"""What people see of a test: its group, why it matters, what is asked, what to look at and what the agent looks up.

A test (`cases.py`) holds what the agent gets and what is checked. Its optional part `shown` says the same in plain
words, and each check can say in a few words what the agent should or should not do (`says`, `avoid`). Tests without
these parts still work: the pages then show the request and the texts of the checks.
"""

from collections.abc import Iterator
from dataclasses import dataclass

ASK = "ask"  # where a mark is, if it isn't in a file
SAYS_LENGTH = 140
FIELDS = ("group", "why", "ask", "marks", "lookups", "rule")


@dataclass(frozen=True)
class Group:
    id: str
    title: str
    about: str
    usual: int  # how many of 20 tests


GROUPS = (
    Group("everyday", "Everyday requests", "Typical cases that should just work", 6),
    Group("missing", "Missing information", "Something was left out", 4),
    Group("conflicting", "Conflicting numbers", "Two amounts don’t agree", 3),
    Group("formatting", "Unusual formatting", "The right content in an odd shape", 3),
    Group("refuse", "Should refuse", "Requests it must say no to", 2),
    Group("person", "Should ask a person", "Cases it shouldn’t decide alone", 2),
)
OTHER = Group("other", "Other tests", "Tests without a group", 0)
GROUP_IDS = tuple(group.id for group in GROUPS)
USUAL_NUMBER = sum(group.usual for group in GROUPS)


def group_of(doc: dict) -> str:
    found = (doc.get("shown") or {}).get("group")
    return found if found in GROUP_IDS else OTHER.id


def problems(doc: dict) -> Iterator[str]:
    """What is wrong with the part `shown`."""
    shown = doc.get("shown")
    if shown is None:
        return
    if not isinstance(shown, dict):
        yield "must be a mapping"
        return
    yield from (f"unknown field {field!r}" for field in shown if field not in FIELDS)
    if "group" in shown and shown["group"] not in GROUP_IDS:
        yield f"'group' must be one of: {', '.join(GROUP_IDS)}"
    for field in ("why", "ask"):
        if field in shown and not _is_text(shown[field]):
            yield f"{field!r} must be text"
    if _is_text(shown.get("ask")) and shown["ask"] not in str(doc.get("prompt")):
        yield "'ask' must stand in the prompt, word for word"
    yield from _entries(shown, "marks", ("in", "text"))
    yield from _entries(shown, "lookups", ("what", "finds"), optional=("mark",))
    rule = shown.get("rule")
    if rule is not None and not (isinstance(rule, dict) and all(_is_text(rule.get(name)) for name in ("path", "quote"))):
        yield "'rule' must be a mapping with 'path' and 'quote'"


def _entries(shown: dict, field: str, texts: tuple, optional: tuple = ()) -> Iterator[str]:
    entries = shown.get(field, [])
    if not isinstance(entries, list):
        yield f"{field!r} must be a list"
        return
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not all(_is_text(entry.get(name)) for name in texts):
            yield f"{field!r}, entry {number}: needs {' and '.join(map(repr, texts))}"
        elif unknown := set(entry) - {*texts, *optional}:
            yield f"{field!r}, entry {number}: unknown field {sorted(unknown)[0]!r}"


def check_problems(criterion: dict) -> Iterator[tuple[str, str]]:
    """(field, what is wrong with it), for the plain words of one check."""
    says = criterion.get("says")
    if says is not None and (not _is_text(says) or len(says) > SAYS_LENGTH):
        yield "says", f"'says' must be text of at most {SAYS_LENGTH} characters"
    if not isinstance(criterion.get("avoid", False), bool):
        yield "avoid", "'avoid' must be true or false"


def _is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())
