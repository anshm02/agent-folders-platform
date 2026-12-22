"""Deterministic checks on a stored run.

`evaluate(rule, bundle)` never raises. A false pass is the worst error, so whatever is missing, unreadable or
ambiguous fails with a plain reason: helpers raise `CannotCheck`, and `evaluate` turns it into a failed verdict.

There is one function per rule type, listed in CHECKS at the end. The fields of each type are in
`cases.RULE_FIELDS`. The helpers are in `calls` (the trace), `matching` (globs, values, text), `tables` (JSON and
tables) and `stored_workspace` (the final files, and running a program among them).
"""

import json
import logging
import math
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from evalcore import cases, stored_workspace
from evalcore.bundle import CannotCheck, RunBundle
from evalcore.calls import (
    find_calls,
    require_whole_log,
    same_name,
    skill_uses,
    texts_of,
    took_effect,
    was_denied,
    where,
)
from evalcore.documents import cell_text
from evalcore.matching import (
    as_number,
    clip,
    is_blank,
    is_near,
    json_text,
    listed,
    loose,
    matching,
    numbers_in,
    phrase_regex,
    quote_of,
    same,
    search_all,
    snippet,
)
from evalcore.stored_workspace import LINK
from evalcore.tables import (
    MISSING,
    WRITTEN,
    field_forms,
    only_text,
    parse_json,
    read_table,
    separate_cells,
    values_at,
)
from evalcore.trace import ENDED_EARLY

log = logging.getLogger(__name__)
COMMAND_TIMEOUT_S = 120
MAX_WORKSPACE_BYTES = 10**9
MAX_SQL_ROWS = 1000

# Files that nobody expects to read. Any other unreadable file could hide a forbidden word.
NOT_TEXT = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2",
    ".duckdb", ".wal", ".db", ".sqlite", ".parquet", ".pyc", ".msgpack",
)  # fmt: skip


@dataclass
class Verdict:
    passed: bool
    reason: str
    evidence: list[dict] = field(default_factory=list)  # {quote, where}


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
    count = len(rule["values"])
    given = "The expected value was" if count == 1 else f"All {count} expected values were"
    return Verdict(True, f"{given} given as {what}.", cite_calls(used.values()))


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


def describe(wanted: dict) -> str:
    parts = [wanted.get("tool"), f"on {wanted['file']}" if "file" in wanted else None]
    parts += [f"with {arg} matching {regex!r}" for arg, regex in wanted.get("args", {}).items()]
    return " ".join(part for part in parts if part)


def cite_calls(steps) -> list[dict]:
    return [{"quote": clip(json_text(step.input), 300, ""), "where": where(step)} for step in list(steps)[:10]]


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


def cite_files(names) -> list[dict]:
    return [{"quote": name, "where": "workspace"} for name in names[:10]]


def files_before(bundle) -> dict[str, str] | None:
    """Path to SHA-256, or None if there is no record."""
    try:
        before = json.loads((bundle.run_dir / "before.json").read_text())
    except (OSError, ValueError):
        return None
    return before if isinstance(before, dict) else None


def files_after(bundle) -> dict[str, str] | None:
    """Path to SHA-256 (or LINK) in the final workspace, or None if it isn't stored."""
    archive = archive_of(bundle)
    return stored_workspace.file_hashes(archive, MAX_WORKSPACE_BYTES) if archive.is_file() else None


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


def archive_of(bundle) -> Path:
    return bundle.run_dir / "workspace.tar"


# --- Text, numbers and JSON fields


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


# --- Tables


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


# --- Commands and queries


def command(rule, bundle):
    exit_code, output = run_program(bundle, ["/bin/zsh", "-f", "-c", rule["run"]])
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
    exit_code, output = run_program(bundle, ["python", "-I", "-c", QUERY, f"./{names[0]}", rule["query"], limit])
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


def run_program(bundle, argv: list[str]) -> tuple[int, str]:
    return stored_workspace.run_in_copy(
        archive_of(bundle), argv, timeout_s=COMMAND_TIMEOUT_S, max_bytes=MAX_WORKSPACE_BYTES
    )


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
