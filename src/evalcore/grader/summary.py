"""\"Why it failed\": a short explanation of a failed run, from its failed grades."""

from evalcore.asking import is_filled, object_schema
from evalcore.bundle import RunBundle
from evalcore.grader import version_store
from evalcore.grader.asking import ask
from evalcore.grader.render import render_run
from evalcore.grader.tags import block

PARTS = ("context", "task", "action", "result")
SCHEMA = object_schema(**{part: {"type": "string"} for part in PARTS})


def summarise_failure(bundle: RunBundle, grades: list, version: str | None = None) -> dict:
    """{context, task, action, result}. `grades` are AIGrades or rows of the grades table; passed ones are ignored."""
    chosen = version_store.load(version)
    rows = [grade if isinstance(grade, dict) else grade.to_dict() for grade in grades]
    texts = {criterion["id"]: criterion["text"] for criterion in bundle.case["criteria"]}
    failed = [
        f"{texts.get(row['criterion_id'], row['criterion_id'])}\nWhy it failed: {row['reason']}"
        for row in rows
        if row["verdict"] == "failed"
    ]
    prompt = chosen.prompt(
        "summary",
        task=block("task", bundle.case["prompt"]),
        expected_result=block("expected_result", bundle.case.get("expected") or "Not given."),
        run=render_run(bundle, chosen.config["limits"]),
        failed_checks=block("failed_checks", "\n\n".join(failed)),
    )
    answer, _ = ask(
        chosen, system=chosen.prompt("summary_system"), prompt=prompt, schema=SCHEMA, problem_with=problem_with
    )  # fmt: skip
    return {part: answer[part] for part in PARTS}


def problem_with(answer) -> str | None:
    if not isinstance(answer, dict) or not all(is_filled(answer.get(part)) for part in PARTS):
        return "a part of the summary is missing"
    return None
