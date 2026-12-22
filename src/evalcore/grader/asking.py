"""The grader's questions to Claude: with the model and effort of its version."""

from collections.abc import Callable

from evalcore import asking
from evalcore.grader.version_store import GraderError, Version


def ask(
    version: Version, *, system: str, prompt: str, schema: dict, problem_with: Callable[[object], str | None]
) -> tuple[dict, float]:
    return asking.ask(
        who="The grader", error=GraderError, model=version.config["model"], effort=version.config.get("effort"),
        system=system, prompt=prompt, schema=schema, problem_with=problem_with,
    )  # fmt: skip
