"""Times, costs, counts and results in words. What isn't known is "unknown", never 0."""

import re
from datetime import datetime, timedelta

UNKNOWN = "unknown"
MODEL = re.compile(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?")
SERVER_PREFIX = re.compile(r"\bmcp__[\w-]+?__")
RESULTS = {
    "passed": "Passed",
    "failed": "Failed",
    "flaky": "Flaky",
    "not_run": "Not run",
    "not_graded": "Not graded",
    "not_graded_yet": "Not graded yet",
    "unfinished": "No result yet",
    "not_checked": "Not checked yet",
}

# In a form: what each type of rule checks, and an example of its settings.
RULES = {
    "skill_used": ("A skill or agent was used", "any_of: [name-of-the-skill]"),
    "tool_called": ("A tool was called", "tool: get_balances\nmin: 1"),
    "tool_not_called": ("A tool was never called", "tool: post_journal"),
    "args_cover": ("A tool was asked about every item", "tool: get_balances\narg: account\nvalues: ['1000', '2000']"),
    "step_order": (
        "One step came before another", "first: {tool: get_balances}\nthen: {tool: Write}\nposition: before_first",
    ),
    "file_exists": ("A file is there at the end", "path: report.md"),
    "file_changed": ("A file was created or changed", "path: report.md"),
    "file_unchanged": ("A file was left as it was", "path: inputs/statement.csv"),
    "json_field": ("A value in a JSON file is right", "path: result.json\nfield: decision\nequals: approved"),
    "text": ("A text has or lacks certain words", "in: final\nall: [wire fee]\nnone: [approved]"),
    "numbers": ("Certain numbers are given", "in: final\nvalues: [4321.17]\ntolerance: 0.01"),
    "table_rows": (
        "A table has the right rows",
        "path: breaks.csv\nkey: account\ncolumns: [amount]\nexpected:\n  - {account: '1000', amount: 25}",
    ),
    "table_sorted": ("A table is in the right order", "path: breaks.csv\ncolumn: amount\nby: abs\norder: desc"),
    "command": ("A command succeeds afterwards", "run: dbt build\nexpect_exit: 0"),
    "sql": (
        "A database gives the right answer",
        "database: shop.duckdb\nquery: select count(*) from orders\nexpect: [[42]]",
    ),
    "limits": ("The run stayed within a limit", "max_turns: 30"),
}  # fmt: skip


def when(stored: str | None) -> str:
    """A time from the database, on this computer's clock."""
    if not stored:
        return UNKNOWN
    at, today = datetime.fromisoformat(stored).astimezone(), datetime.now().astimezone()
    if at.date() == today.date():
        day = "today"
    elif at.date() == (today - timedelta(days=1)).date():
        day = "yesterday"
    else:
        day = f"{at:%b} {at.day}" + (f", {at.year}" if at.year != today.year else "")
    return f"{day} at {_clock(at)}"


def clock(seconds: float) -> str:
    """The time of day, from seconds since 1970."""
    return _clock(datetime.fromtimestamp(seconds))


def _clock(at: datetime) -> str:
    return f"{at.hour % 12 or 12}:{at:%M %p}"


def cost(dollars: float | None) -> str:
    if dollars is None:
        return UNKNOWN
    if 0 < dollars < 0.0001:
        return "under $0.0001"
    return f"${dollars:,.2f}" if dollars == 0 or dollars >= 0.01 else f"${dollars:.4f}"


def duration(ms: float | None) -> str:
    if ms is None:
        return UNKNOWN
    if ms < 1000:
        return "under 1s"
    minutes, seconds = divmod(round(ms / 1000), 60)
    if minutes < 60:
        return f"{minutes}m {seconds:02}s" if minutes else f"{seconds}s"
    return f"{minutes // 60}h {minutes % 60:02}m"


def minutes(number: float) -> str:
    """Of an estimate, so without seconds."""
    if number < 1:
        return "under 1 min"
    return f"{number:.0f} min" if number < 60 else f"{number / 60:.1f} hours"


def per_run(measured: dict) -> str:
    """The average cost and time of some runs."""
    dollars, ms = measured["cost_usd"], measured["duration_ms"]
    return " · ".join(
        [
            "cost unknown" if dollars is None else f"{cost(dollars)} per run",
            "time unknown" if ms is None else f"{duration(ms)} on average",
        ]
    )


def percent(share: float | None) -> str:
    return "not measured" if share is None else f"{share * 100:.1f}".removesuffix(".0") + "%"


def count(number: int, thing: str, things: str | None = None) -> str:
    """1 test, 2 tests"""
    return f"{number:,} {thing if number == 1 else things or thing + 's'}"


def model(name: str | None) -> str:
    """claude-opus-5-6 is Claude Opus 5.6."""
    known = MODEL.fullmatch(name or "")
    if not known:
        return name or "unknown model"
    family, major, minor = known.groups()
    return f"Claude {family.title()} {major}" + (f".{minor}" if minor else "")


def tool_names(text: str) -> str:
    """mcp__internal-gl__get_balances is get_balances."""
    return SERVER_PREFIX.sub("", text)


def result_of(one: dict) -> str:
    """The key in RESULTS for one try."""
    return "not_graded_yet" if one["result"] == "not_graded" and one["pending"] else one["result"]


def tries(result: dict) -> str:
    """What the tries of a test came to: "Failed 1 of 3 tries, 2 still to come"."""
    total, counted, failed = result["total"], result["counted"], result["counted"] - result["passed"]
    if not total:
        return "Not run"
    if not counted:  # a side of a comparison has no `shown_as`, but a reason beside it
        return "No result yet" if result["pending"] else RESULTS.get(result.get("shown_as"), "No result")
    what, number = ("Failed", failed) if failed else ("Passed", counted)
    if number == total:
        which = {1: "its only try", 2: "both tries"}.get(total, f"all {total} tries")
        return f"{what} {which}"
    missing = [(result["pending"], "still to come"), (result["not_counted"], "without a result")]
    return ", ".join([f"{what} {number} of {total} tries", *(f"{some} {why}" for some, why in missing if some)])


def compared(tests: dict[str, list]) -> str:
    """What changed from one version to the other, of what `results.compare` found."""
    numbers = {change: len(found) for change, found in tests.items()}
    left_out = numbers.pop("not_comparable")
    if not any(numbers.values()):
        return "No test can be compared"
    said = [
        f"{numbers['fixed'] or 'None'} fixed",
        f"{numbers['broke'] or 'none'} broke",
        f"{numbers['still_fails'] or 'none'} still failing",
    ]
    return ", ".join(said + ([f"{left_out} can't be compared"] if left_out else []))


def listed(names: list[str]) -> str:
    """a, b and c"""
    return " and ".join(filter(None, [", ".join(names[:-1]), *names[-1:]]))
