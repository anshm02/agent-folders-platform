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
    "not_checked": "Not checked yet",
}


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


def tries(result: dict) -> str:
    """What the tries of a test came to: "Failed 2 of 3 tries"."""
    counted, failed = result["counted"], result["counted"] - result["passed"]
    if not counted:
        return "Not run"
    if result["result"] == "not_run":
        return "No result yet"
    if 0 < failed < counted:
        return f"Failed {failed} of {counted} tries"
    which = {1: "its only try", 2: "both tries"}.get(counted, f"all {counted} tries")
    return f"{'Failed' if failed else 'Passed'} {which}"


def listed(names: list[str]) -> str:
    """a, b and c"""
    return " and ".join(filter(None, [", ".join(names[:-1]), *names[-1:]]))
