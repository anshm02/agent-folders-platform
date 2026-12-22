"""One question to Claude, with one retry when the answer can't be used."""

from collections.abc import Callable

from evalcore import claude_cli
from evalcore.grader.version_store import GraderError, Version

TIMEOUT_S = 600
ATTEMPTS = 2


def ask(
    version: Version, *, system: str, prompt: str, schema: dict, problem_with: Callable[[object], str | None]
) -> tuple[dict, float]:
    """The answer and what it cost. `problem_with(answer)` says what is wrong with an answer, or None."""
    cost, problem = 0.0, None
    for _ in range(ATTEMPTS):
        try:
            answer = claude_cli.ask(
                prompt, system=system, schema=schema, model=version.config["model"],
                effort=version.config.get("effort"), timeout_s=TIMEOUT_S, extra_env={"EVALCORE_RUN": "1"},
            )  # fmt: skip
        except OSError as error:
            raise GraderError(f"claude could not be started: {error}") from error
        if answer.rate_limit:
            raise claude_cli.RateLimited(answer.rate_limit.resets_at)
        cost += answer.cost_usd
        problem = answer.error or problem_with(answer.data)
        if problem is None:
            return answer.data, cost
    raise GraderError(f"The grader got no usable answer from Claude: {problem}")


def object_schema(**properties: dict) -> dict:
    """Every field is required, and Claude writes them in this order."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def is_filled(value) -> bool:
    return isinstance(value, str) and bool(value.strip())
