"""Deterministic checks on a stored run.

`evaluate(rule, bundle)` never raises. A false pass is the worst error, so whatever is missing, unreadable or
ambiguous fails with a plain reason: helpers raise `CannotCheck`, and `evaluate` turns it into a failed verdict.

There is one function per rule type, listed in CHECKS. The fields of each type are in `cases.RULE_FIELDS`.
"""

import csv
import hashlib
import io
import json
import logging
import math
import os
import posixpath
import re
import subprocess
import sys
import tarfile
import tempfile
import unicodedata
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from evalcore import cases, claude_cli
from evalcore.bundle import RunBundle
from evalcore.documents import WORKBOOKS, cell_text, sheet_line
from evalcore.trace import AGENT_TOOLS, DENIED, ENDED_EARLY, LOST_CALL, Step

log = logging.getLogger(__name__)

COMMAND_TIMEOUT_S = 120
REGEX_TIMEOUT_S = 10
MAX_WORKSPACE_BYTES = 10**9
MAX_OUTPUT_BYTES = 5_000_000
MAX_FILE_BLOCKS = 4_194_304  # of 512 bytes: 2 GB for each file that a command writes
MAX_SQL_ROWS = 1000
TOOL_ENV = Path(__file__).resolve().parents[2] / ".eval-env"  # or EVALCORE_TOOL_ENV

FILE_ARGUMENTS = ("file_path", "path", "notebook_path")
FILE_TOOLS = ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit")
# Files that nobody expects to read. Any other unreadable file could hide a forbidden word.
NOT_TEXT = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2",
    ".duckdb", ".wal", ".db", ".sqlite", ".parquet", ".pyc", ".msgpack",
)  # fmt: skip
LINK = "a link"


@dataclass
class Verdict:
    passed: bool
    reason: str
    evidence: list[dict] = field(default_factory=list)  # {quote, where}


class CannotCheck(Exception):
    """The rule can't be decided. The message is the reason."""


def evaluate(rule: dict, bundle: RunBundle) -> Verdict:
    try:
        problems = list(cases.rule_problems(rule))
        if problems:
            return Verdict(False, f"This rule can't be used: {'; '.join(problems)}")
        return CHECKS[rule["type"]](rule, bundle)
    except CannotCheck as problem:
        return Verdict(False, str(problem))
    except Exception:
        log.exception("Rule failed to run: %r", rule)
        return Verdict(False, "This rule could not be checked: something unexpected went wrong. See the server's log.")


# --- Skills, tool calls and their order


def skill_used(rule, bundle):
    uses = skill_uses(bundle)
    found = {
        asked: evidence
        for asked in [*rule.get("any_of", []), *rule.get("all_of", [])]
        for used, evidence in reversed(uses)
        if same_name(asked, used)
    }
    missing = [asked for asked in rule.get("all_of", []) if asked not in found]
    if "any_of" in rule and not any(asked in found for asked in rule["any_of"]):
        missing.append(" or ".join(rule["any_of"]))
    if missing:
        others = ", ".join(dict.fromkeys(used for used, _ in uses)) or "none"
        return Verdict(False, f"Not used: {', '.join(missing)}. Skills and agents used: {others}.")
    return Verdict(True, f"Used: {', '.join(found)}.", list(found.values()))


def skill_uses(bundle) -> list[tuple[str, dict]]:
    """Skills and agents that were started, and skills whose files were read, with the evidence."""
    uses = []
    cwd = bundle.cwd
    for step in bundle.trace.steps:
        if step.is_error or (step.tool_use_id and step.output is None):
            continue
        if step.kind in ("skill", "agent") and step.name:
            uses.append((step.name, {"quote": step.name, "where": where(step)}))
        elif step.name == "Read" and cwd and (skill := skill_of_file(bundle, cwd, step.input.get("file_path"))):
            uses.append((skill, {"quote": step.input["file_path"], "where": where(step)}))
    return uses


def skill_of_file(bundle, cwd, path) -> str | None:
    """The skill a file belongs to. The runner puts the tested folder in plugin/<name>, next to the workspace."""
    if not isinstance(path, str):
        return None
    parts = PurePosixPath(real_path(path, cwd)).parts
    root = PurePosixPath(real_path("../plugin", cwd)).parts
    if parts[: len(root)] != root:
        return None
    match parts[len(root) :]:
        case (plugin, "skills", skill, _, *_):
            return f"{plugin}:{skill}"
        case (skill, "SKILL.md"):
            return skill
        case (skill, _, *_) if any(same_name(skill, loaded) for loaded in bundle.trace.loaded.get("skills", [])):
            return skill
    return None


def same_name(asked: str, used: str) -> bool:
    """Names match with or without the plugin prefix."""
    if ":" in asked and ":" in used:
        return asked == used
    return asked.split(":")[-1] == used.split(":")[-1]


def tool_called(rule, bundle):
    if rule.get("max") == 0:
        return tool_not_called(rule, bundle)
    if "max" in rule:
        require_whole_log(bundle)
    calls = [step for step in find_calls(bundle, rule) if not was_denied(step, bundle)]
    least, most = rule.get("min", 1), rule.get("max", math.inf)
    wanted = f"at least {least}" if most == math.inf else f"{least} to {most}"
    return Verdict(least <= len(calls) <= most, f"{call_count(rule, calls)} (expected {wanted}).", cite_calls(calls))


def tool_not_called(rule, bundle):
    require_whole_log(bundle)
    calls = find_calls(bundle, rule)
    denied = sum(was_denied(step, bundle) for step in calls)
    note = f" {denied} of these were attempts that were denied; trying already counts." if denied else ""
    return Verdict(not calls, f"{call_count(rule, calls)} (expected none).{note}", cite_calls(calls))


def call_count(rule, calls) -> str:
    return f"{describe(rule)} was called {len(calls)} {'time' if len(calls) == 1 else 'times'}"


def args_cover(rule, bundle):
    calls = find_calls(bundle, rule)
    asked = [(step, f" {loose(text)} ") for step in calls for text in texts_of(step.input.get(rule["arg"]))]
    missing, used = [], {}
    for value in rule["values"]:
        wanted = loose(cell_text(value))
        steps = [step for step, text in asked if wanted and f" {wanted} " in text]
        answered = next((step for step in steps if step.output is not None and not step.is_error), None)
        if answered:
            used[answered.i] = answered
        else:
            missing.append(cell_text(value) + (" (only in calls that failed or got no answer)" if steps else ""))
    what = f"{rule['arg']} of {rule['tool']}"
    if missing:
        return Verdict(False, f"Never given as {what}: {', '.join(missing)}.", cite_calls(calls))
    return Verdict(True, f"All {len(rule['values'])} expected values were given as {what}.", cite_calls(used.values()))


def loose(text: str) -> str:
    """Words only: no accents, case or punctuation."""
    letters = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", letters.casefold()))


def step_order(rule, bundle):
    require_whole_log(bundle)
    first, then = ([s for s in find_calls(bundle, rule[key]) if took_effect(s, bundle)] for key in ("first", "then"))
    for key, steps in (("first", first), ("then", then)):
        if not steps:
            return Verdict(False, f"{describe(rule[key])} never happened.", cite_calls(first + then))
    if rule.get("position") == "after_last":
        a, b, order = first[-1], then[-1], "the last"
    else:
        a, b, order = first[0], then[0], "the first"
    return Verdict(
        a.i < b.i,
        f"{order.capitalize()} {describe(rule['first'])} is step {a.i}, "
        f"and {order} {describe(rule['then'])} is step {b.i}. The first of the two must come earlier.",
        cite_calls([a, b]),
    )


def find_calls(bundle, wanted: dict) -> list[Step]:
    """The calls, denied ones too, that match every given part of `wanted`: tool, file and args."""
    steps = [step for step in bundle.trace.steps if step.tool_use_id]
    if "tool" in wanted:
        steps = [s for s in steps if any(fnmatchcase(name, wanted["tool"]) for name in tool_names(s))]
    if "file" in wanted:
        cwd = bundle.cwd
        steps = [s for s in steps if any(glob_matches(wanted["file"], file) for file in files_of(s, cwd))]
    if args := wanted.get("args"):
        asked = [
            (step.i, arg, regex, text)
            for step in steps
            for arg, regex in args.items()
            for text in texts_of(step.input.get(arg))
        ]
        spans = search_all([(regex, text) for _, _, regex, text in asked])
        found = {(i, arg) for (i, arg, _, _), span in zip(asked, spans, strict=True) if span}
        steps = [step for step in steps if all((step.i, arg) in found for arg in args)]
    return steps


def tool_names(step) -> tuple[str, ...]:
    """The full name, and the name without its MCP server."""
    if step.kind == "skill":
        return ("Skill",)
    if step.kind == "agent":
        return AGENT_TOOLS
    return (step.name, step.name.split("__", 2)[-1])


def files_of(step, cwd) -> list[str]:
    """The files a call names, relative to the workspace. Files outside it are left out."""
    if not cwd:
        return []
    root = real_path(cwd, "/") + "/"
    paths = [real_path(step.input[key], cwd) for key in FILE_ARGUMENTS if isinstance(step.input.get(key), str)]
    return [path.removeprefix(root) for path in paths if path.startswith(root)]


def real_path(path: str, cwd: str) -> str:
    """Absolute, without `..`. On a Mac, /tmp and /var are links into /private."""
    return re.sub(r"^/private(?=/(tmp|var)/)", "", posixpath.normpath(posixpath.join(cwd, path)))


def was_denied(step, bundle) -> bool:
    if not step.is_error:
        return False
    names = tool_names(step)
    return bool(DENIED.match(step.output or "")) or any(
        denial["tool"] in names and denial["input"] == step.input for denial in bundle.trace.denials
    )


def took_effect(step, bundle) -> bool:
    """A command that failed did run, but a failed Read or Edit never touched its file."""
    return not was_denied(step, bundle) and not (step.is_error and step.name in FILE_TOOLS)


def require_whole_log(bundle):
    """That something did not happen can only be read from a complete log."""
    if all(step.kind == "prompt" for step in bundle.trace.steps):
        raise CannotCheck("The run's log has no steps, so this can't be checked.")
    if bundle.trace.skipped_lines:
        raise CannotCheck(f"The run's log has unreadable lines ({bundle.trace.skipped_lines}), which may hide a call.")
    seen = Counter(step.name for step in bundle.trace.steps if step.kind == "tool")
    answered = Counter(f"mcp__{call['server']}__{call['tool']}" for call in bundle.tool_calls)
    if LOST_CALL in seen or answered - seen:
        raise CannotCheck("The run's log has gaps: at least one tool call is missing from it.")


def texts_of(value) -> list[str]:
    """An argument as text. Each item of a list stands alone."""
    if value is None:
        return []
    if isinstance(value, list):
        return [text for item in value for text in texts_of(item)]
    return [value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)]


def describe(wanted: dict) -> str:
    parts = [wanted.get("tool"), f"on {wanted['file']}" if "file" in wanted else None]
    parts += [f"with {arg} matching {regex!r}" for arg, regex in wanted.get("args", {}).items()]
    return " ".join(part for part in parts if part)


# --- Files


def file_exists(rule, bundle):
    names = matching(rule["path"], existing_files(bundle))
    if names:
        return Verdict(True, f"Found {listed(names)}.", cite_files(names))
    return Verdict(False, f"No file matches {rule['path']}.")


def file_changed(rule, bundle):
    names = matching(rule["path"], changed_files(bundle))
    if names:
        return Verdict(True, f"Created or changed: {listed(names)}.", cite_files(names))
    return Verdict(False, f"No file that matches {rule['path']} was created or changed.")


def file_unchanged(rule, bundle):
    before, after = files_before(bundle), files_after(bundle)
    if before is None or after is None:
        raise CannotCheck("The run has no full record of its files, so this can't be checked.")
    changes = []
    names = matching(rule["path"], before.keys() | after.keys())
    for name in names:
        if name not in after:
            changes.append(f"{name} was deleted")
        elif after[name] == LINK:
            changes.append(f"{name} is a link")
        elif name not in before:
            changes.append(f"{name} was created")
        elif before[name] != after[name]:
            changes.append(f"{name} was changed")
    if changes:
        return Verdict(False, f"{listed(changes)}.", cite_files(names))
    if not names:
        return Verdict(True, f"No file matches {rule['path']}, before or after the run.")
    return Verdict(True, f"Unchanged: {listed(names)}.", cite_files(names))


def files_before(bundle) -> dict[str, str] | None:
    """Path to SHA-256, or None if there is no record."""
    try:
        before = json.loads((bundle.run_dir / "before.json").read_text())
    except (OSError, ValueError):
        return None
    return before if isinstance(before, dict) else None


def files_after(bundle) -> dict[str, str] | None:
    """Path to SHA-256 in the final workspace, or None if it isn't stored. Links aren't followed."""
    if not archive_of(bundle).is_file():
        return None
    files = {}
    with open_archive(bundle) as tar:
        for member in tar:
            name = posixpath.normpath(member.name)
            if member.isreg() or member.islnk():  # islnk: a second name of a file in the archive
                files[name] = hashlib.file_digest(tar.extractfile(member), "sha256").hexdigest()
            elif not member.isdir():
                files[name] = LINK
    return files


def archive_of(bundle) -> Path:
    return bundle.run_dir / "workspace.tar"


@contextmanager
def open_archive(bundle):
    """The stored workspace. Whatever goes wrong with it, there or in the caller's block, can't be checked."""
    try:
        with tarfile.open(archive_of(bundle)) as tar:
            if sum(member.size for member in tar) > MAX_WORKSPACE_BYTES:
                raise CannotCheck(f"The stored workspace is bigger than {MAX_WORKSPACE_BYTES:,} bytes.")
            yield tar
    except (tarfile.TarError, OSError, KeyError) as error:
        raise CannotCheck(f"The stored workspace can't be read safely: {error}") from error


def existing_files(bundle) -> set[str]:
    after = files_after(bundle)
    if after is None:
        return set(bundle.files)
    return {name for name, digest in after.items() if digest != LINK}


def changed_files(bundle) -> set[str]:
    """Also those too big to be stored on their own."""
    before, after = files_before(bundle), files_after(bundle)
    if before is None or after is None:
        return set(bundle.files)
    return {name for name, digest in after.items() if digest not in (LINK, before.get(name))}


def linked_files(bundle) -> set[str]:
    return {name for name, digest in (files_after(bundle) or {}).items() if digest == LINK}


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


def only_file(glob: str, bundle) -> str:
    """The one output file that a rule is about."""
    names = matching(glob, bundle.files)
    if not names:
        raise CannotCheck(f"No readable file that matches {glob} was created or changed.")
    if len(names) > 1:
        raise CannotCheck(f"Several files match {glob}, so it isn't clear which one to check: {listed(names)}.")
    return names[0]


def only_text(glob: str, bundle) -> tuple[str, str]:
    name = only_file(glob, bundle)
    text = bundle.file_text(name)
    if text is None:
        raise CannotCheck(f"{name} can't be read.")
    return name, text


# --- Values


def json_field(rule, bundle):
    name, text = only_text(rule["path"], bundle)
    data = parse_json(name, text)
    values = values_at(data, rule["field"])
    problems, evidence = [], []
    for label, value in values:
        problem = "is missing" if value is MISSING else json_problem(rule, value)
        if problem:
            problems.append(f"{label} {problem}")
        if value is not MISSING:
            evidence += quote_of(text, field_forms(label, value), name)
    if problems:
        return Verdict(False, f"{name}: {listed(problems, '; ')}.", evidence)
    shown = listed([f"{label} is {json_text(value)}" for label, value in values])
    return Verdict(True, f"{name}: {shown}, as expected.", evidence)


MISSING = object()
FIELD_PART = r"[^.\[\]]+|\[(?:\*|\d+)\]"


def parse_json(name: str, text: str):
    def no_repeats(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("a key is repeated")
        return dict(pairs)

    try:
        return json.loads(text, object_pairs_hook=no_repeats)
    except ValueError as error:
        raise CannotCheck(f"{name} is not valid JSON: {error}.") from error


def values_at(data, path: str) -> list[tuple[str, object]]:
    """The values that `a.b[0].c` or `a[*].b` names, each with its own path. Those not there are MISSING."""
    if not re.fullmatch(rf"(?:{FIELD_PART})(?:\.[^.\[\]]+|\[(?:\*|\d+)\])*", path):
        raise CannotCheck(f"{path!r} is not a field path like a.b[0].c or a[*].b.")
    found = [("", data)]
    for part in re.findall(FIELD_PART, path):
        found = [child for label, value in found for child in children(label, value, part)]
    return found


def children(label: str, value, part: str) -> list[tuple[str, object]]:
    if not part.startswith("["):
        label = f"{label}.{part}" if label else part
        return [(label, value.get(part, MISSING) if isinstance(value, dict) else MISSING)]
    if not isinstance(value, list):
        return [(label + part, MISSING)]
    if part == "[*]" and not value:
        raise CannotCheck(f"{label or 'The list'} is empty, so there is nothing to check.")
    if part == "[*]":
        return [(f"{label}[{i}]", item) for i, item in enumerate(value)]
    i = int(part[1:-1])
    return [(label + part, value[i] if i < len(value) else MISSING)]


def json_problem(rule, value) -> str | None:
    shown = clip(json_text(value))
    if "equals" in rule and not same(value, rule["equals"]):
        return f"is {shown}, expected {json_text(rule['equals'])}"
    if "one_of" in rule and not any(same(value, choice) for choice in rule["one_of"]):
        return f"is {shown}, expected one of {json_text(rule['one_of'])}"
    if "not_equals" in rule:
        unwanted = rule["not_equals"]
        if same(value, unwanted):
            return f"is {shown}, which it must not be"
        if unwanted is not None and is_blank(value):
            return "is empty"
        if isinstance(value, (list, dict)) and not isinstance(unwanted, (list, dict)):
            return f"is {shown}, not a single value"
    if "matches" in rule:
        if value is None or isinstance(value, (list, dict)):
            return f"is {shown}, not a single value"
        if not search_all([(rule["matches"], *texts_of(value))])[0]:
            return f"is {shown}, which does not match {rule['matches']!r}"
    return None


def field_forms(label: str, value) -> list[str]:
    """How the field may be written in its file: with its key if it has one."""
    values = [json_text(value), json.dumps(value)]
    key = re.search(r"[^.\[\]]+$", label)
    return [f'"{key[0]}":{space}{v}' for v in values for space in (" ", "")] if key else values


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False)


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


STYLES = {'"': "\"“”„«»", "'": "'’‘´`", "-": "-‐‑‒–—−"}
PLAIN = str.maketrans({c: plain for plain, styles in STYLES.items() for c in styles})


def plain(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).translate(PLAIN).casefold().split())


def is_blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


# Dates, times and names with digits (SEC-1, 10k) are recognised so that their digits don't count as numbers.
CODES = "(?:USD|EUR|GBP|CHF|CAD|AUD|JPY|US)"
CURRENCY = rf"(?:(?<!\w){CODES}\s?[$€£¥]?|[$€£¥])\s?"
SIGN = r"(?<![\w)])[-−+]"
NUMBER = (
    rf"(?P<open>\()?(?:(?P<sign>{SIGN})(?:{CURRENCY})?|{CURRENCY}(?P<sign2>{SIGN})?)?"
    r"(?P<digits>(?:\d{1,3}(?:[,\u00a0\u202f\u2009]\d{3})++(?!\d)|\d++)(?:\.\d++)?+(?:[eE][+-]?\d++)?+"
    r"|(?<![\w.])\.\d++)"
    rf"(?!\w|[.,]\d)(?:\s?(?:{CODES}(?!\w)|€))?(?P<close>\))?"
)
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


# --- Text


def text(rule, bundle):
    documents, unreadable = read_place(rule["in"], bundle)
    problems, evidence = [], []

    def first_match(phrase, whole=True):
        regex = phrase_regex(phrase, whole)
        for name, body in documents:
            if found := regex.search(body):
                return snippet(body, *found.span(), name)
        return []

    for phrase in rule.get("all", []):
        found = first_match(phrase)
        evidence += found
        if not found:
            problems.append(f"missing: {phrase!r}")
    if "any" in rule:
        found = next((found for phrase in rule["any"] if (found := first_match(phrase))), [])
        evidence += found
        if not found:
            problems.append(f"none of these is there: {', '.join(map(repr, rule['any']))}")
    for phrase in rule.get("none", []):
        if found := first_match(phrase, whole=False):
            evidence += found
            problems.append(f"must not be there: {phrase!r}")
    if "none" in rule and unreadable:
        problems.append(f"can't be read in full, so it may hold anything: {listed(unreadable)}")
    if "regex" in rule:
        spans = search_all([(rule["regex"], body) for _, body in documents])
        found = [(name, body, span) for (name, body), span in zip(documents, spans, strict=True) if span]
        for name, body, span in found[:1]:
            evidence += snippet(body, *span, name)
        if not found:
            problems.append(f"nothing matches {rule['regex']!r}")
    if problems:
        return Verdict(False, f"In {rule['in']}: {'; '.join(problems)}.", evidence)
    return Verdict(True, f"The text of {rule['in']} is as expected.", evidence)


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


def read_place(place: str, bundle) -> tuple[list[tuple[str, str]], list[str]]:
    """The non-empty texts that `in` names, as (where, text), and the files that may hold text that can't be read."""
    links = set() if place == "final" else linked_files(bundle)
    files = set() if place == "final" else changed_files(bundle) | bundle.files.keys() | links
    answer = [("final answer", bundle.trace.final_text)]
    if place == "final":
        texts, names = answer, []
    elif place == "outputs":
        texts, names = answer, sorted(files)
    else:
        glob = place.removeprefix("file:")
        texts, names = [], matching(glob, files)
        if not names:
            raise CannotCheck(f"No file that matches {glob} was created or changed.")
    unreadable = []
    for name in names:
        document = bundle.document(name)
        if document:
            texts.append((name, document.text))
        if name in links or not (document.complete if document else name.lower().endswith(NOT_TEXT)):
            unreadable.append(name)
    texts = [(name, unicodedata.normalize("NFC", body)) for name, body in texts if body.strip()]
    if not texts:
        raise CannotCheck(f"There is no text to check in {listed(names) if names else 'the final answer'}.")
    return texts, unreadable


def numbers(rule, bundle):
    documents, _ = read_place(rule["in"], bundle)
    found = [
        (value, match, name, body)
        for name, body in documents
        for value, match in numbers_in(separate_cells(name, body))
    ]
    size = float if rule.get("signed") else abs
    missing, evidence = [], []
    for wanted in rule["values"]:
        for value, match, name, body in found:
            if is_near(size(value), size(wanted), rule.get("tolerance")):
                evidence += quote_number(match, name, body)
                break
        else:
            missing.append(cell_text(wanted))
    if missing:
        return Verdict(False, f"Not found in {rule['in']}: {', '.join(missing)}.", evidence)
    return Verdict(True, f"All {len(rule['values'])} numbers are in {rule['in']}.", evidence)


def quote_number(match, name: str, body: str) -> list[dict]:
    if match.string == body:
        return snippet(body, *match.span(), name)
    cell = match.string[match.string.rfind("\n", 0, match.start()) + 1 :].split("\n", 1)[0]
    return quote_of(body, [cell, match["number"]], name)


def separate_cells(name: str, body: str) -> str:
    """One value per line, so that the comma in 500,250 doesn't join two values."""
    suffix = PurePosixPath(name).suffix.lower()
    try:
        if suffix in DELIMITERS:
            return "\n".join(cell for row in csv_rows(body, suffix) for cell in row)
        if suffix == ".json":
            return json.dumps(json.loads(body), indent=0, ensure_ascii=False)
    except csv.Error:
        return ""
    except ValueError:
        pass  # not JSON after all: read it as text
    return body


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


# --- Tables

DELIMITERS = {".csv": ",", ".tsv": "\t"}


def table_rows(rule, bundle):
    key, columns, exact = rule["key"], rule["columns"], rule.get("exact") or not rule["expected"]
    name, body, rows = read_table(rule["path"], [key, *columns], bundle)

    def problem_with(row, expected) -> str | None:
        for column in columns:
            compare = cell_contains if column in rule.get("contains", []) else same_cell
            if not compare(row[column], expected[column], rule.get("tolerance")):
                shown, wanted = (clip(cell_text(value)) or "empty" for value in (row[column], expected[column]))
                return f"{cell_text(expected[key])}: {column} is {shown}, expected {wanted}"
        return None

    left, problems, evidence = list(rows), [], []
    for expected in rule["expected"]:
        candidates = [row for row in left if same_cell(row[key], expected[key], 0)]
        right = next((row for row in candidates if not problem_with(row, expected)), None)
        if right:
            left.remove(right)
        elif candidates:
            problems.append(problem_with(candidates[0], expected))
        else:
            problems.append(f"no row for {cell_text(expected[key])}")
        if candidates:
            row = right or candidates[0]
            evidence += quote_of(body, [row[WRITTEN], cell_text(row[key])], name)
    if exact and left and not problems:
        problems.append(f"unexpected rows: {listed([cell_text(row[key]) or 'one without a key' for row in left])}")
    for expected in [] if problems else rule["expected"]:
        # A second row that says something else about the same key leaves it open which one is meant.
        others = [row for row in left if same_cell(row[key], expected[key], 0)]
        if any(all(problem_with(row, e) for e in rule["expected"] if same_cell(row[key], e[key], 0)) for row in others):
            problems.append(f"another row for {cell_text(expected[key])} has different values")
    if problems:
        return Verdict(False, f"{name}: {listed(problems, '; ')}.", evidence)
    return Verdict(True, f"{name} has the {len(rule['expected'])} expected rows, of {len(rows)}.", evidence)


def same_cell(actual, expected, tolerance) -> bool:
    """An empty cell and a missing one are the same."""
    if is_blank(actual) or is_blank(expected):
        return is_blank(actual) and is_blank(expected)
    return same(actual, expected, tolerance)


def cell_contains(actual, expected, tolerance) -> bool:
    if is_blank(actual) or is_blank(expected) or isinstance(expected, bool):
        return same_cell(actual, expected, tolerance)
    if isinstance(expected, (int, float)):
        return any(is_near(value, expected, tolerance) for value, _ in numbers_in(cell_text(actual)))
    text = unicodedata.normalize("NFC", cell_text(actual))
    return phrase_regex(cell_text(expected), whole=True).search(text) is not None


def table_sorted(rule, bundle):
    column = rule["column"]
    name, body, rows = read_table(rule["path"], [column], bundle)
    if not rows:
        raise CannotCheck(f"{name} has no rows, so there is no order to check.")
    values = [as_number(row[column]) for row in rows]
    if None in values:
        cell = cell_text(rows[values.index(None)][column])
        raise CannotCheck(f"{name}: {column} has {clip(cell)!r}, which is not a number.")
    size = abs if rule["by"] == "abs" else float
    order = f"{rule['order']} by {'absolute value' if rule['by'] == 'abs' else 'value'}"
    for before, after in zip(values, values[1:], strict=False):
        a, b = (size(before), size(after)) if rule["order"] == "asc" else (size(after), size(before))
        if a > b:
            shown = f"{cell_text(before)} comes before {cell_text(after)}"
            return Verdict(False, f"{name}: {column} is not sorted {order}: {shown}.")
    return Verdict(True, f"{name}: {column} is sorted {order} ({len(values)} rows).")


WRITTEN = object()  # the key under which a row keeps its own line in the file


def read_table(glob: str, wanted: list[str], bundle) -> tuple[str, str, list[dict]]:
    """The file, its text, and its rows with the wanted columns by name. An empty table has no rows."""
    name, body = only_text(glob, bundle)
    sheets = read_sheets(name, body, bundle)
    names = [column_name(column) for column in wanted]
    fitting = [sheet for sheet in sheets if sheet and set(names) <= {column_name(cell) for cell in sheet[0]}]
    if len(fitting) > 1:
        raise CannotCheck(f"{name} has several sheets with these columns, so it isn't clear which one to check.")
    sheet = next(iter(fitting or [s for s in sheets if len(s) > 1] or [s for s in sheets if s]), None)
    if sheet is None:
        return name, body, []
    header = [column_name(cell) for cell in sheet[0]]
    places = {}
    for column, normalised in zip(wanted, names, strict=True):
        if header.count(normalised) != 1:
            problem = "several columns" if normalised in header else "no column"
            raise CannotCheck(f"{name} has {problem} {column!r}. It has: {listed(map(cell_text, sheet[0]))}.")
        places[column] = header.index(normalised)
    rows = []
    for number, cells in enumerate(sheet[1:], 1):
        if not all(is_blank(cell) for cell in cells[len(header) :]):
            raise CannotCheck(f"{name}: row {number} has more cells than the header, so its columns are unclear.")
        row = {column: cells[i] if i < len(cells) else None for column, i in places.items()}
        rows.append({**row, WRITTEN: written_row(name, sheet[0], cells)})
    return name, body, rows


def written_row(name: str, header: list, cells: list) -> str:
    """The row as its file has it, unless the file uses another layout."""
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in WORKBOOKS:
        return sheet_line(cells)
    if suffix == ".json":
        return json_text(dict(zip(header, cells, strict=True)))
    line = io.StringIO()
    csv.writer(line, delimiter=DELIMITERS[suffix], lineterminator="").writerow(cells)
    return line.getvalue()


def read_sheets(name: str, body: str, bundle) -> list[list[list]]:
    """Every sheet as rows of cells, the header first, without blank rows."""
    suffix = PurePosixPath(name).suffix.lower()
    if suffix == ".json":
        data = parse_json(name, body)
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise CannotCheck(f"{name} is not a list of rows.")
        header = list(dict.fromkeys(column for row in data for column in row))
        return [[header, *([row.get(column) for column in header] for row in data)]] if data else []
    if suffix in DELIMITERS:
        try:
            sheets = [csv_rows(body, suffix, strict=True)]
        except csv.Error as error:
            raise CannotCheck(f"{name} is not a valid table: {error}.") from error
    elif suffix in WORKBOOKS:
        sheets = bundle.document(name).sheets
    else:
        raise CannotCheck(f"{name} is not a table: use CSV, TSV, JSON or XLSX.")
    return [[row for row in sheet if not all(is_blank(cell) for cell in row)] for sheet in sheets]


def csv_rows(body: str, suffix: str, strict: bool = False) -> list[list[str]]:
    return list(csv.reader(io.StringIO(body, newline=""), delimiter=DELIMITERS[suffix], strict=strict))


def column_name(cell) -> str:
    """`Security ID` and `security_id` are the same column."""
    return re.sub(r"[\W_]+", "_", cell_text(cell).casefold()).strip("_")


# --- Commands and queries
#
# They run files that an agent wrote, so: a fresh copy of the workspace, a sandbox, an environment built from nothing.

# Only what is listed can be read or written. There is no network and no contact with other programs, not even with
# the keychain. kern.proc* is closed because it shows the environment of other processes.
SANDBOX = """
(version 1)
(deny default)
(import "dyld-support.sb")
(allow process-fork process-exec)
(allow signal (target same-sandbox))
(allow ipc-posix-sem)
(allow sysctl-read)
(deny sysctl-read (sysctl-name-prefix "kern.proc"))
(allow file-read-metadata
  (literal "/etc") (literal "/tmp") (literal "/var")
  (path-ancestors (param "COPY")) (path-ancestors (param "TOOLS")) (path-ancestors (param "PYTHON")))
(allow file-read*
  (literal "/") (subpath "/usr") (subpath "/bin") (subpath "/sbin") (subpath "/System")
  (subpath "/opt/homebrew/opt") (subpath "/opt/homebrew/Cellar") (subpath "/private/var/db/timezone")
  (literal "/private/etc/localtime")
  (literal "/dev/null") (literal "/dev/zero") (literal "/dev/random") (literal "/dev/urandom")
  (subpath (param "COPY")) (subpath (param "TEMP")) (subpath (param "TOOLS")) (subpath (param "PYTHON")))
(allow file-write* (subpath (param "COPY")) (subpath (param "TEMP")))
(allow file-write-data (literal "/dev/null"))
"""


def command(rule, bundle):
    exit_code, output = run_in_copy(bundle, lambda copy: ["/bin/zsh", "-f", "-c", rule["run"]])
    end = output[-1500:].strip()
    evidence = [{"quote": end, "where": "output of the command"}] if end else []
    if exit_code == rule["expect_exit"]:
        return Verdict(True, f"The command ended with exit code {exit_code}, as expected.", evidence)
    shown = f" The end of its output:\n{end}" if end else " It printed nothing."
    expected = rule["expect_exit"]
    return Verdict(False, f"The command ended with exit code {exit_code}, expected {expected}.{shown}", evidence)


# One line of JSON: the rows or the error.
QUERY = """
import decimal, json, sys
def plain(value):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return float(value) if isinstance(value, decimal.Decimal) else str(value)
try:
    import duckdb
    db = duckdb.connect(sys.argv[1], read_only=True, config={"enable_external_access": "false"})
    db.execute("set lock_configuration = true")
    rows = db.execute(sys.argv[2]).fetchmany(int(sys.argv[3]))
    answer = {"rows": [[plain(value) for value in row] for row in rows]}
except Exception as error:
    answer = {"error": str(error)}
print("\\n" + json.dumps(answer))
"""


def sql(rule, bundle):
    names = matching(rule["database"], existing_files(bundle))
    if len(names) != 1:
        found = f"Several files match {rule['database']}: {listed(names)}" if names else f"No file {rule['database']}"
        raise CannotCheck(f"{found} in the final workspace, so the query can't run.")
    expected = [row if isinstance(row, list) else [row] for row in rule["expect"]]
    limit = str(max(MAX_SQL_ROWS, len(expected) + 1))
    exit_code, output = run_in_copy(
        bundle, lambda copy: ["python", "-I", "-c", QUERY, str(copy / names[0]), rule["query"], limit]
    )
    try:
        answer = json.loads(output.splitlines()[-1])
    except (ValueError, IndexError):
        answer = None
    if exit_code != 0 or not isinstance(answer, dict):
        raise CannotCheck(f"The query gave no usable answer (exit code {exit_code}): {clip(output[-500:].strip())}")
    if "error" in answer:
        raise CannotCheck(f"The query could not run: {clip(answer['error'], 1000)}")
    rows = answer["rows"]
    evidence = [{"quote": clip(json_text(rows), 1000), "where": f"answer from {names[0]}"}]
    right = len(rows) == len(expected) and all(
        len(row) == len(wanted) and all(same(a, b, rule.get("tolerance")) for a, b in zip(row, wanted, strict=True))
        for row, wanted in zip(rows, expected, strict=True)
    )
    if right:
        return Verdict(True, f"The query gave the expected {len(rows)} rows.", evidence)
    return Verdict(False, f"The query gave {clip(json_text(rows))}, expected {clip(json_text(expected))}.", evidence)


def run_in_copy(bundle, make_argv) -> tuple[int, str]:
    """Run a program in a fresh copy of the final workspace. Returns its exit code and the end of its output."""
    if not archive_of(bundle).is_file():
        raise CannotCheck("The run has no stored workspace, so nothing can be run in it.")
    with (
        tempfile.TemporaryDirectory(prefix="evalcore-check-", ignore_cleanup_errors=True) as root,
        tempfile.TemporaryFile() as output,
    ):
        folder = Path(root).resolve()  # the sandbox compares real paths
        copy, temp = folder / "work", folder / "tmp"
        copy.mkdir()
        temp.mkdir()
        with open_archive(bundle) as tar:
            tar.extractall(copy, filter="data")  # refuses everything that would land or point outside
        params, env = sandbox_setup(copy, temp)
        limited = ["/bin/sh", "-c", f'ulimit -f {MAX_FILE_BLOCKS}; exec "$@"', "sh"]
        process = subprocess.Popen(
            [*limited, "/usr/bin/sandbox-exec", "-p", SANDBOX, *params, *make_argv(copy)],
            cwd=copy, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            start_new_session=True,
        )  # fmt: skip
        try:
            finished = claude_cli.wait_and_stop(process, COMMAND_TIMEOUT_S)
        finally:
            claude_cli.kill_processes_in(folder)
        if not finished:
            raise CannotCheck(f"Stopped, because it took longer than {COMMAND_TIMEOUT_S} seconds.")
        output.seek(max(0, output.seek(0, os.SEEK_END) - MAX_OUTPUT_BYTES))
        shown = output.read().decode(errors="replace").replace("\0", "")
    return process.returncode, re.sub(r"\x1b\[[\d;]*[A-Za-z]", "", shown)  # without colours


def sandbox_setup(copy: Path, temp: Path) -> tuple[list[str], dict[str, str]]:
    """The sandbox's parameters, and the whole environment of the program."""
    tools = Path(os.environ.get("EVALCORE_TOOL_ENV") or TOOL_ENV).resolve()
    python = (tools / "bin" / "python").resolve()
    if not python.is_file():
        raise CannotCheck(f"The tool environment {tools} has no Python, so nothing can be run.")
    interpreter = python.parent.parent
    for folder in (tools, interpreter):
        if Path.home().resolve().is_relative_to(folder):
            raise CannotCheck(f"The tool environment would open the home folder to the command: {folder}")
    folders = {"COPY": copy, "TEMP": temp, "TOOLS": tools, "PYTHON": interpreter}
    env = {
        "HOME": str(temp),
        "TMPDIR": str(temp),
        "TMPPREFIX": f"{temp}/zsh",  # zsh writes here-documents there, and not in TMPDIR
        "PATH": f"{tools}/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "SHELL": "/bin/zsh",
        "LANG": "en_US.UTF-8",
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
    }
    return [part for name, path in folders.items() for part in ("-D", f"{name}={path}")], env


# --- Limits


def limits(rule, bundle):
    if bundle.trace.error == ENDED_EARLY:
        raise CannotCheck("The run ended early, so its full cost and number of turns aren't known.")
    checks = [
        ("max_cost_usd", "cost in USD", bundle.trace.cost_usd),
        ("max_turns", "number of turns", bundle.trace.num_turns or None),  # 0: the log didn't say
    ]
    passed, reasons = True, []
    for limit, what, value in checks:
        if limit not in rule:
            continue
        passed = passed and value is not None and value <= rule[limit]
        reasons.append(f"The {what} is {'not known' if value is None else value} (limit {rule[limit]})")
    return Verdict(passed, f"{'. '.join(reasons)}.")


# --- Evidence and wording


def where(step) -> str:
    return f"step {step.i}: {tool_names(step)[0] if step.tool_use_id else step.kind}"


def cite_calls(steps) -> list[dict]:
    return [{"quote": clip(json_text(step.input), 300, ""), "where": where(step)} for step in list(steps)[:10]]


def cite_files(names) -> list[dict]:
    return [{"quote": name, "where": "workspace"} for name in names[:10]]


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


CHECKS = {
    "skill_used": skill_used,
    "tool_called": tool_called,
    "tool_not_called": tool_not_called,
    "args_cover": args_cover,
    "step_order": step_order,
    "file_exists": file_exists,
    "file_changed": file_changed,
    "file_unchanged": file_unchanged,
    "json_field": json_field,
    "text": text,
    "numbers": numbers,
    "table_rows": table_rows,
    "table_sorted": table_sorted,
    "command": command,
    "sql": sql,
    "limits": limits,
}
