"""Comparing what a run holds with what a rule expects: file globs, values, numbers, phrases and regexes.

Everything here works on plain values and text and knows nothing about rules or runs. When in doubt, two things
don't match, because a false pass is the worst error. The last part quotes the place where something was found.
"""

import json
import math
import posixpath
import re
import subprocess
import sys
import unicodedata
from decimal import Decimal

from evalcore.bundle import CannotCheck
from evalcore.documents import cell_text

REGEX_TIMEOUT_S = 10


# --- File globs


def matching(glob: str, names) -> list[str]:
    return sorted(name for name in names if glob_matches(glob, name))


def glob_matches(glob: str, name: str) -> bool:
    """`*` stays inside one folder and `**` crosses folders."""
    glob, name = (unicodedata.normalize("NFC", posixpath.normpath(path)) for path in (glob, name))
    return glob == name or re.fullmatch(glob_regex(glob), name, re.DOTALL) is not None


def glob_regex(glob: str) -> str:
    special = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    regex = ""
    for part in re.split(r"(\*\*/|\*\*|\*|\?|\[!?\]?[^\]]*\])", glob):
        if part in special:
            regex += special[part]
        elif part.startswith("[") and part.endswith("]"):
            inside = part[1:-1].replace("\\", r"\\").replace("[", r"\[")
            inside = "^" + inside[1:] if inside.startswith("!") else inside.replace("^", r"\^")
            regex += f"(?!/)[{inside}]"
        else:
            regex += re.escape(part)
    return regex


# --- Values


def same(actual, expected, tolerance: float | None = None) -> bool:
    """Numbers are compared as numbers; text without regard to case, spacing and the style of quote marks."""
    if actual is None or expected is None:
        return actual is expected
    if isinstance(actual, bool) or isinstance(expected, bool):
        return plain(str(actual)) == plain(str(expected))
    if isinstance(expected, (int, float)):
        number = as_number(actual)
        return number is not None and is_near(number, expected, tolerance)
    if isinstance(expected, str):
        return not isinstance(actual, (list, dict)) and plain(cell_text(actual)) == plain(expected)
    return actual == expected


def is_near(number: float, expected: float, tolerance: float | None) -> bool:
    """Without a tolerance, a number may differ by rounding: half a cent, or less if more decimals are expected."""
    if tolerance is None:
        decimals = max(2, -Decimal(repr(expected)).as_tuple().exponent)
        tolerance = 0.5 * 10**-decimals
    return abs(number - expected) <= tolerance + max(1e-9, abs(expected) * 1e-12)


STYLES = {'"': '"“”„«»', "'": "'’‘´`", "-": "-‐‑‒–—−"}
PLAIN = str.maketrans({c: plain for plain, styles in STYLES.items() for c in styles})


def plain(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).translate(PLAIN).casefold().split())


def is_blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def loose(text: str) -> str:
    """Words only: no accents, case or punctuation."""
    letters = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", letters.casefold()))


# --- Numbers


CODES = "(?:USD|EUR|GBP|CHF|CAD|AUD|JPY|US)"
CURRENCY = rf"(?:(?<!\w){CODES}\s?[$€£¥]?|[$€£¥])\s?"
SIGN = r"(?<![\w)])[-−+]"

NUMBER = (
    rf"(?P<open>\()?(?:(?P<sign>{SIGN})(?:{CURRENCY})?|{CURRENCY}(?P<sign2>{SIGN})?)?"
    r"(?P<digits>(?:\d{1,3}(?:[,\u00a0\u202f\u2009]\d{3})++(?!\d)|\d++)(?:\.\d++)?+(?:[eE][+-]?\d++)?+"
    r"|(?<![\w.])\.\d++)"
    rf"(?!\w|[.,]\d)(?:\s?(?:{CODES}(?!\w)|€))?(?P<close>\))?"
)

# Dates, times and names with digits (SEC-1, 10k) are recognised so that their digits don't count as numbers.
TOKEN = re.compile(
    r"\d{4}-\d\d?-\d\d?(?:[T ]\d\d?:\d\d[\d:.]*Z?)?(?!\w)"
    r"|\d{1,4}/\d{1,2}/\d{1,4}(?!\w)"
    r"|\d{1,2}:\d\d(?::\d\d)?(?!\w)"
    rf"|(?P<number>{NUMBER})"
    r"|[^\W\d_]\w*(?:[-./]\w+|(?<=\d),\d+)*"
    r"|\d\w*(?:[.,]\w+)*"
)


def numbers_in(text: str) -> list[tuple[float, re.Match]]:
    """The numbers in a text, each with its place. (5) is -5."""
    return [(value_of(m), m) for m in TOKEN.finditer(text) if m["number"]]


def as_number(value) -> float | None:
    """A value that is a number, or a text that is one and nothing else."""
    if isinstance(value, str):
        match = re.fullmatch(NUMBER, value.strip())
        value = value_of(match) if match else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def value_of(match) -> float:
    value = float(re.sub(r"[,\s]", "", match["digits"]))
    sign = match["sign"] or match["sign2"]
    negative = sign in ("-", "−") or (match["open"] and match["close"])
    return -value if negative else value


# --- Phrases and regexes


def phrase_regex(phrase: str, whole: bool) -> re.Pattern:
    """The phrase in any case, spacing and style of quote marks, also with Markdown emphasis between its words.

    `whole`: not as part of a longer word or number.
    """
    words = unicodedata.normalize("NFC", phrase).translate(PLAIN).split()
    patterns = ("".join(f"[{re.escape(STYLES[c])}]" if c in STYLES else re.escape(c) for c in word) for word in words)
    regex = r"[\s*_`\u200b]+".join(patterns)
    if whole and phrase.strip()[0].isalnum():
        regex = r"(?<![^\W_])(?<!\d[.,])" + regex
    if whole and phrase.strip()[-1].isalnum():
        regex += r"(?![^\W_]|[.,]\d)"
    return re.compile(regex, re.IGNORECASE)


# Runs in a process of its own, because a bad pattern can take for ever and Python can't interrupt it.
SEARCH = """
import json, re, sys
spans = [(m := re.search(regex, text)) and m.span() for regex, text in json.load(sys.stdin)]
print(json.dumps(spans))
"""


def search_all(pairs: list[tuple[str, str]]) -> list[list[int] | None]:
    """Where each regex is first found in its text: [start, end] or None."""
    if not pairs:
        return []
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-S", "-c", SEARCH],
            input=json.dumps(pairs), capture_output=True, text=True, env={}, timeout=REGEX_TIMEOUT_S, check=True,
        )  # fmt: skip
    except subprocess.TimeoutExpired as error:
        raise CannotCheck(f"The regex took longer than {REGEX_TIMEOUT_S} seconds. Make it simpler.") from error
    except subprocess.CalledProcessError as error:
        raise CannotCheck("The regex could not be run.") from error
    return json.loads(done.stdout)


# --- Quotes and wording


def quote_of(body: str, forms: list[str], name: str) -> list[dict]:
    """The first of these forms that the file really has, or nothing if it is written differently."""
    found = next((form for form in (clip(form, 300, "").strip() for form in forms) if form and form in body), None)
    return [{"quote": found, "where": name}] if found else []


def snippet(body: str, start: int, end: int, name: str) -> list[dict]:
    """A match with some text around it."""
    quote = body[max(0, start - 60) : min(end, start + 300) + 60].strip()
    return [{"quote": quote, "where": name}] if quote else []


def clip(value: str, length: int = 300, mark: str = "...") -> str:
    return value if len(value) <= length else value[:length] + mark


def listed(names, separator: str = ", ") -> str:
    names = list(names)
    more = f" and {len(names) - 10} more" if len(names) > 10 else ""
    return separator.join(names[:10]) + more


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False)
