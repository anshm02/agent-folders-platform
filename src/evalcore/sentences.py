"""Finding a sentence that somebody quoted in the text of a folder, whatever its line breaks and Markdown signs."""

import re

SIGNS = re.compile(r"[*_`#>|]+")
SPACES = re.compile(r"\s+")
SAME = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "\xa0": " "})
SOURCE = re.compile(r'\s*`?([^\s`:][^`:\n]*?)`?\s*:\s*["“](.+)["”]\s*', re.DOTALL)


def plain(text: str) -> str:
    return SPACES.sub(" ", SIGNS.sub("", text.translate(SAME))).strip().casefold()


def without_signs(text: str) -> str:
    """Without the signs of Markdown, on one line, as people read it."""
    return SPACES.sub(" ", SIGNS.sub("", text)).strip()


def place(quote: str, text: str) -> tuple[int, int] | None:
    """Where the quote stands in `plain(text)`. None if it doesn't."""
    wanted = plain(quote)
    start = plain(text).find(wanted) if wanted else -1
    return None if start < 0 else (start, start + len(wanted))


def overlap(one: tuple[int, int] | None, other: tuple[int, int] | None) -> bool:
    return bool(one and other) and one[0] < other[1] and other[0] < one[1]


def source_of(because: str | None) -> tuple[str, str] | None:
    """(file, quote) of what a check rests on: `skills/x/SKILL.md: "Never pay twice."`. None if it names no file."""
    found = SOURCE.fullmatch(because or "")
    return (found[1].strip(), found[2].strip()) if found and "." in found[1] else None


def readable(name: str) -> str:
    """A name of a file or skill as a person would say it: `flag-exceptions` becomes `Flag exceptions`."""
    words = SPACES.sub(" ", re.sub(r"[-_.]+", " ", name)).strip()
    return words[:1].upper() + words[1:] if words else name


def first_sentence(text: str, limit: int = 160) -> str:
    text = SPACES.sub(" ", text).strip()
    sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    if len(sentence) <= limit:
        return sentence
    return sentence[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"
