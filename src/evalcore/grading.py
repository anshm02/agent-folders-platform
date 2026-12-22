"""Grades finished runs: rules in code, the rest by the AI grader. Nothing in here starts an agent."""

import json
from collections import Counter

from evalcore import bundle, cases, claude_cli, drafting, folders, grader, rules, trace
from evalcore.bundle import RunBundle
from evalcore.reviews import review
from evalcore.runqueue import valid_text, without_grading_problem
from evalcore.store import Store, now

__all__ = ["check_by_itself", "check_run", "grade_run", "regrade", "regrade_or_fail", "review"]

# If one of these changed while the grader was at work, its grades are about something else.
SAME_RUN = ("status", "revision", "checked_case_id", "checked_case_version")


def grade_run(store: Store, run_id: str, grader_version: str | None = None) -> None:
    """Grade a run with the test it ran, or a hand run with the test it was last checked with.

    Stores all grades or none. Raises ValueError if the run can't be graded, and GraderError or RateLimited if the
    AI grader gives no answer.
    """
    run = _finished_run(store, run_id)
    prefix = "checked_" if run["kind"] == "hand" else ""
    case_id, version = run[f"{prefix}case_id"], run[f"{prefix}case_version"]
    if case_id is None:
        raise ValueError("This session was never checked with a test")
    _grade(store, run, cases.get(store, case_id, version), grader_version)


def check_run(store: Store, run_id: str, case_id: int, grader_version: str | None = None) -> None:
    """Grade a hand run with the current version of a test of the same folder. Raises what `grade_run` raises."""
    run, case = _finished_run(store, run_id), cases.get(store, case_id)
    if run["kind"] != "hand":
        raise ValueError("Only your own sessions can be checked with a test. This run belongs to one already.")
    if case is None or case["folder_id"] != run["folder_id"]:
        raise ValueError(f"The folder {run['folder_id']!r} has no test with the id {case_id}")
    _grade(store, run, case, grader_version)


def check_by_itself(store: Store, run_id: str) -> None:
    """Grade a hand run with checks that are drafted for it. Raises what `check_run` and `checks_for_run` raise."""
    check_run(store, run_id, drafting.checks_for_run(store, run_id)["id"])


def regrade(store: Store, run_ids: list[str], version: str | None) -> dict:
    """Grade runs again. Raises only Stopped: {graded: [run id], problems: [{run_id, reason}]}."""
    graded, problems = [], []
    for place, run_id in enumerate(run_ids):
        try:
            grade_run(store, run_id, version)
        except grader.RateLimited as limit:
            problems += [{"run_id": left, "reason": str(limit)} for left in run_ids[place:]]
            break
        except claude_cli.Stopped:
            raise
        except Exception as error:
            problems.append({"run_id": run_id, "reason": str(error) or type(error).__name__})
        else:
            graded.append(run_id)
    return {"graded": graded, "problems": problems}


def regrade_or_fail(store: Store, run_ids: list[str], version: str) -> dict:
    """`regrade` in short: {graded: how many, problems: [{reason, tries: how many}]}. Raises if none was graded."""
    found = regrade(store, run_ids, version)
    reasons = Counter(problem["reason"] for problem in found["problems"])
    if not found["graded"]:
        raise ValueError(" ".join(reasons) or "There is nothing to grade.")
    return {
        "graded": len(found["graded"]),
        "problems": [{"reason": reason, "tries": tries} for reason, tries in reasons.items()],
    }


def _finished_run(store: Store, run_id: str) -> dict:
    run = store.one("SELECT * FROM runs WHERE id = ?", (run_id,))
    if run is None:
        raise ValueError(f"No run with the id {run_id!r}")
    if run["status"] not in ("done", "error"):
        raise ValueError(f"Only a finished run can be graded. This one is {run['status']}.")
    return run


def _grade(store: Store, run: dict, case: dict, grader_version: str | None) -> None:
    version = grader_version or grader.current()  # once, so that all grades of the run have the same
    material = _material(store, run, case["doc"])
    grades = [
        _rule_grade(criterion, material) if criterion["kind"] == "rule" else _ai_grade(criterion, material, version)
        for criterion in case["doc"]["criteria"]
    ]
    summary = _explain(run, material, grades, version)
    _store_grades(store, run, case, grades, summary and {**summary, "grader_version": version})


def _material(store: Store, run: dict, doc: dict) -> RunBundle:
    """What the rules and the AI grader look at. The task of a hand run is what the person asked for."""
    stages = folders.get(store, run["folder_id"])["config"].get("stages")
    material = bundle.load(store.path("runs", run["id"]), doc, stages)
    if not _has_log(run, material):
        raise ValueError("The log of this run is missing or damaged, so it can't be graded.")
    if run["kind"] == "hand":
        prompts = (step.text for step in material.trace.steps if step.kind == "prompt")
        material.case = {**doc, "prompt": next(prompts, "Not recorded.")}
    return material


def _has_log(run: dict, material: RunBundle) -> bool:
    """What is missing from a log would look like the agent's failure. Only a run that did not finish may be cut off."""
    rows, _ = trace.read_rows(material.run_dir / "raw.jsonl")
    is_whole = material.trace.error is None and not material.trace.skipped_lines
    return bool(rows) and (is_whole or run["status"] == "error")


def _rule_grade(criterion: dict, material: RunBundle) -> dict:
    verdict = rules.evaluate(criterion["rule"], material)
    return {
        "criterion_id": criterion["id"],
        "kind": "rule",
        "stage": criterion.get("stage"),
        "verdict": "passed" if verdict.passed else "failed",
        "reason": verdict.reason,
        "evidence_json": _json(verdict.evidence),
    }


def _ai_grade(criterion: dict, material: RunBundle, version: str) -> dict:
    try:
        [grade] = grader.grade(material, [criterion], version)
    except grader.GraderError as error:
        raise grader.GraderError(f"No grade for {criterion['text']!r}: {error}") from error
    return {
        "criterion_id": criterion["id"],
        "kind": "ai",
        "stage": criterion.get("stage"),
        "verdict": grade.verdict,
        "reason": grade.reason,
        "evidence_json": _json(grade.evidence),
        "grader_version": grade.version,
        "fingerprint": grade.fingerprint,
        "grader_model": grade.model,
        "findings": grade.findings,
        "left_out": _json(grade.left_out),
        "cost_usd": grade.cost_usd,
        "duration_ms": grade.duration_ms,
    }


def _explain(run: dict, material: RunBundle, grades: list[dict], version: str) -> dict | None:
    """Why the run failed, or why nobody can say. None if it passed. A usage limit is raised, not noted."""
    failed = [grade for grade in grades if grade["verdict"] == "failed"]
    if run["status"] == "error":
        reason = without_grading_problem(run["error"]) or "It did not finish."
        failed.append({"criterion_id": "The agent finishes its work", "verdict": "failed", "reason": reason})
    if not failed:
        return None
    try:
        return grader.summarise_failure(material, failed, version)
    except grader.GraderError as error:
        return {"error": str(error)}


def _store_grades(store: Store, run: dict, case: dict, grades: list[dict], summary: dict | None) -> None:
    """Replace the current grades. The old ones stay on record, and so does every review."""
    with store.transaction():
        stored = store.one("SELECT * FROM runs WHERE id = ?", (run["id"],))
        if any(stored[name] != run[name] for name in SAME_RUN):
            raise ValueError("The run changed while it was being graded, so these grades were dropped. Try again.")
        if cases.get(store, case["id"]) is None:
            raise ValueError("The test was deleted during the check, so these grades were dropped.")
        store.execute("UPDATE grades SET is_current = 0 WHERE run_id = ?", (run["id"],))
        for grade in grades:
            _insert(store, "grades", {"run_id": run["id"], **grade, "created_at": now()})
        store.execute("DELETE FROM failure_summaries WHERE run_id = ?", (run["id"],))
        if summary:
            _insert(store, "failure_summaries", {"run_id": run["id"], **summary})
        store.execute("UPDATE runs SET error = ? WHERE id = ?", (without_grading_problem(stored["error"]), run["id"]))
        if run["kind"] == "hand":
            store.execute(
                "UPDATE runs SET checked_case_id = ?, checked_case_version = ? WHERE id = ?",
                (case["id"], case["version"], run["id"]),
            )


def _insert(store: Store, table: str, row: dict) -> None:
    values = [valid_text(value) if isinstance(value, str) else value for value in row.values()]
    store.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", values)


def _json(value: list) -> str:
    return json.dumps(value, ensure_ascii=False)  # so that `valid_text` finds half an emoji in here too
