"""Times, costs and durations that a log or an old row gives. Anything can stand there, and what makes no sense is
unknown (None)."""

import math
from datetime import datetime

LIKELY_YEARS = range(2000, 2101)


def moment(value) -> datetime | None:
    """With a time zone, so that all can be compared."""
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone() if at.year in LIKELY_YEARS else None
    except (TypeError, ValueError):
        return None


def time(value) -> str | None:
    """The value as it is, if it is a time."""
    return value if moment(value) else None


def amount(value) -> float | None:
    """The value as it is, if it can be a cost, a duration or a share."""
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return value if is_number and math.isfinite(value) and value >= 0 else None


def usable(run: dict) -> dict:
    """The run with None for each of these values that makes no sense."""
    known = {"started_at": time(run["started_at"])}
    return {**run, **known, **{name: amount(run[name]) for name in ("cost_usd", "duration_ms")}}
