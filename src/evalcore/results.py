"""What came of the runs. Every page and "Failed only" count with the functions in here.

"Failed only" runs more than the tests that the Tests page calls failed or flaky: also those that passed or have no
result because some of their tries couldn't be run or graded (`not_counted`).

`_result_of_run` decides about one try, `_result_of_test` about all tries of a test, and `NEWEST_TRIES` says which
runs count.
"""

import json
from collections import defaultdict

from evalcore import cases, folders, reviews
from evalcore.reviews import corrections, grader_stats, to_check
from evalcore.store import Store

__all__ = [
    "approved_tests",
    "batch_summary",
    "compare",
    "corrections",
    "grader_stats",
    "run_result",
    "test_result",
    "to_check",
]

FAILED_FIRST = ["failed", "flaky", "passed", "not_run"]
NOT_RUN = {
    "queued": "Waiting to run",
    "running": "Running now",
    "infra_error": "It could not be run",
}
SUMMARY_PARTS = ("context", "task", "action", "result")
NOTED_BY_GRADER = ("grader_version", "fingerprint", "grader_model", "findings", "cost_usd", "duration_ms")
# For each test and model: the latest batch that held the test, and in it the newest attempt of every try.
NEWEST_TRIES = """
SELECT * FROM runs WHERE rowid IN (
    SELECT max(runs.rowid)
    FROM runs JOIN (
        SELECT case_id, model, max(batch_id) AS batch_id FROM runs
        WHERE version_id = :version AND model = coalesce(:model, model) AND case_id = coalesce(:case, case_id)
        GROUP BY case_id, model
    ) USING (case_id, model, batch_id)
    GROUP BY case_id, model, try_no
) ORDER BY case_id, model, try_no
"""


# --- one run


def run_result(store: Store, run_id: str) -> dict:
    """A run as its page shows it. A hand run that was never checked with a test is `not_checked`."""
    run = store.one("SELECT * FROM runs WHERE id = ?", (run_id,))
    if run is None:
        raise ValueError(f"No run with the id {run_id!r}")
    return _with_results(store, [run])[0]


def _with_results(store: Store, runs: list[dict]) -> list[dict]:
    run_ids = [run["id"] for run in runs]
    docs = cases.docs_of_runs(store, run_ids)
    rows, summaries = (
        store.all(f"SELECT * FROM {table} WHERE run_id IN (SELECT value FROM json_each(?))", (json.dumps(run_ids),))
        for table in ("grades", "failure_summaries")
    )
    grades = {(row["run_id"], row["criterion_id"]): row for row in rows if row["is_current"]}
    summaries = {row["run_id"]: row for row in summaries}
    counting = reviews.that_count(store, run_ids)
    stages = {
        folder_id: folders.get(store, folder_id)["config"].get("stages") or []
        for folder_id in {run["folder_id"] for run in runs}
    }
    found = []
    for run in runs:
        criteria = docs[run["id"]]["criteria"] if docs[run["id"]] else []
        shown = [
            _shown_grade(
                criterion,
                grades.get((run["id"], criterion["id"])),
                counting.get((run["id"], criterion["id"], criterion["text"])),
            )
            for criterion in criteria
        ]
        found.append(_shown_run(run, _by_stage(shown, stages[run["folder_id"]]), summaries.get(run["id"])))
    return found


def _shown_grade(criterion: dict, grade: dict | None, review: dict | None) -> dict:
    """`verdict` is what counts, `graded_as` what the rule or the AI grader said."""
    row = grade or {}
    graded_as = row.get("verdict")
    return {
        "id": row.get("id"),
        "criterion_id": criterion["id"],
        "text": criterion["text"],
        "kind": criterion["kind"],
        "stage": criterion.get("stage"),
        "verdict": review["human_verdict"] if grade and review else graded_as,
        "graded_as": graded_as,
        "reason": row.get("reason"),
        "evidence": json.loads(row.get("evidence_json") or "[]"),
        "left_out": json.loads(row.get("left_out") or "[]"),
        **{name: row.get(name) for name in NOTED_BY_GRADER},
        "review": {key: review[key] for key in ("human_verdict", "why")} if grade and review else None,
    }


def _by_stage(grades: list[dict], stages: list[dict]) -> list[dict]:
    """In the order of the folder's stages, then those without one."""
    titles = {stage["id"]: stage.get("title") or stage["id"] for stage in stages}
    order = {stage_id: place for place, stage_id in enumerate(titles)}
    for grade in grades:
        grade["stage_title"] = titles.get(grade["stage"])
    return sorted(grades, key=lambda grade: order.get(grade["stage"], len(order)))


def _shown_run(run: dict, grades: list[dict], summary: dict | None) -> dict:
    result, reason = _result_of_run(run, grades)
    # After a review, the summary may explain only what the person took back.
    explained = run["status"] == "error" or any(grade["verdict"] == grade["graded_as"] == "failed" for grade in grades)
    if result != "failed" or not explained:
        summary = None
    has_parts = summary and summary["error"] is None
    return {
        "run_id": run["id"],
        "result": result,
        "reason": reason,
        "pending": _is_pending(run),
        **{key: run[key] for key in ("try_no", "status", "error", "cost_usd", "duration_ms", "final_text")},
        "grades": grades,
        "summary": {part: summary[part] for part in SUMMARY_PARTS} if has_parts else None,
        "summary_error": summary["error"] if summary else None,
    }


def _is_pending(run: dict) -> bool:
    """Its verdict is still to come: it waits, runs, or waits for its grades."""
    return run["status"] in ("queued", "running") or (
        run["kind"] == "test" and run["status"] != "infra_error" and run["graded_at"] is None
    )


def _result_of_run(run: dict, grades: list[dict]) -> tuple[str, str | None]:
    """passed, failed, not_graded, not_run or not_checked, and why, unless the grades say it."""
    if run["kind"] == "hand" and run["checked_case_id"] is None:
        return "not_checked", "Not checked with a test yet"
    if run["status"] == "error":
        return "failed", run["error"] or "The agent did not finish"
    if run["status"] != "done":
        return "not_run", run["error"] or NOT_RUN[run["status"]]
    missing = [grade["text"] for grade in grades if grade["verdict"] is None]
    if missing:
        why = "Not graded yet" if _is_pending(run) else f"No grade for: {'; '.join(missing)}"
        return "not_graded", run["error"] or why
    return ("failed" if any(grade["verdict"] == "failed" for grade in grades) else "passed"), None


# --- one test


def test_result(store: Store, version_id: int, case_id: int, model: str) -> dict:
    """A test with this folder version and model: all tries of the latest batch that held it."""
    case = cases.get(store, case_id)
    if case is None:
        raise ValueError(f"No test with the id {case_id}")
    return _results(store, version_id, model, case_id).get((case_id, model)) or _result_of_test([], [])


test_result.__test__ = False  # pytest would take it for a test


def _results(store: Store, version_id: int, model: str | None = None, case_id: int | None = None) -> dict:
    """{(case id, model): result} for every test that was started with this version."""
    runs = store.all(NEWEST_TRIES, {"version": version_id, "model": model, "case": case_id})
    versions = {row["id"]: row["current_version"] for row in store.all("SELECT id, current_version FROM cases")}
    groups = defaultdict(list)
    for run, found in zip(runs, _with_results(store, runs), strict=True):
        groups[run["case_id"], run["model"]].append((run, found))
    return {
        key: _result_of_test([run for run, _ in group], [found for _, found in group], versions[key[0]])
        for key, group in groups.items()
    }


def _result_of_test(runs: list[dict], tries: list[dict], current_version: int | None = None) -> dict:
    """What the tries of one batch say together. An infrastructure error says nothing, so the others decide.

    A test passes only if no verdict is missing. It has failed as soon as one try failed.
    """
    counted = [one for one in tries if one["result"] in ("passed", "failed")]
    passed = sum(one["result"] == "passed" for one in counted)
    undecided = [one for one in tries if one["result"] == "not_graded" or one["status"] in ("queued", "running")]
    reason = None
    if passed < len(counted):
        result = "flaky" if passed else "failed"
    elif passed and not undecided:
        result = "passed"
    else:
        result = "not_run"
        reason = next((one["reason"] for one in undecided or tries), "Not run yet with this version and model")
    batch = runs[0] if runs else dict.fromkeys(("batch_id", "case_version", "template_hash"))
    return {
        "result": result,
        "passed": passed,
        "counted": len(counted),
        "not_counted": sum(one["result"] in ("not_run", "not_graded") and not one["pending"] for one in tries),
        "reason": reason,
        "batch_id": batch["batch_id"],
        "case_version": batch["case_version"],
        "template_hash": batch["template_hash"],
        "outdated": bool(runs) and batch["case_version"] != current_version,
        **_averages(tries),
        "tries": tries,
    }


def _averages(tries: list[dict]) -> dict:
    """Cost and time per run that passed or failed. An unknown cost is left out, not taken as zero."""
    averages = {}
    for name in ("cost_usd", "duration_ms"):
        known = [one[name] for one in tries if one["result"] in ("passed", "failed") and one[name] is not None]
        averages[name] = sum(known) / len(known) if known else None
    return averages


# --- all tests of a folder


def approved_tests(store: Store, version_id: int, model: str) -> list[tuple[dict, dict]]:
    """Every approved test and its result, also if it was never started."""
    return _with_approved(store, version_id, model, _results(store, version_id, model))


def _with_approved(store: Store, version_id: int, model: str, found: dict) -> list[tuple[dict, dict]]:
    version = store.one("SELECT folder_id FROM folder_versions WHERE id = ?", (version_id,))
    if version is None:
        raise ValueError(f"No folder version with the id {version_id}")
    approved = cases.list_cases(store, version["folder_id"], "approved")
    return [(case, found.get((case["id"], model)) or _result_of_test([], [])) for case in approved]


def batch_summary(store: Store, version_id: int) -> list[dict]:
    """The Tests page: one entry for each model that was used with this version."""
    found = _results(store, version_id)
    return [
        {"model": model, **_summary(_with_approved(store, version_id, model, found))}
        for model in sorted({model for _, model in found})
    ]


def _summary(tests: list[tuple[dict, dict]]) -> dict:
    """`total` leaves out the tests without a result: they are not failed ones."""
    tests = sorted(tests, key=lambda test: FAILED_FIRST.index(test[1]["result"]))
    results = [result["result"] for _, result in tests]
    shown = ("result", "passed", "counted", "not_counted", "reason", "outdated")
    return {
        **{name: results.count(name) for name in FAILED_FIRST},
        "total": len(results) - results.count("not_run"),
        **_averages([one for _, result in tests for one in result["tries"]]),
        "tests": [{**_named(case), **{key: result[key] for key in shown}} for case, result in tests],
    }


def compare(store: Store, base_version: int, new_version: int, model: str) -> dict[str, list[dict]]:
    """Every approved test, sorted by what changed from one folder version to the other. Flaky is not passed."""
    compared = {name: [] for name in ("fixed", "broke", "still_fails", "still_passes", "not_comparable")}
    base_tests = _results(store, base_version, model)
    for case, new in approved_tests(store, new_version, model):
        base = base_tests.get((case["id"], model)) or _result_of_test([], [])
        reason = _why_not_comparable(base, new)
        before, after = (side["result"] == "passed" for side in (base, new))
        if reason:
            change = "not_comparable"
        elif after:
            change = "still_passes" if before else "fixed"
        else:
            change = "broke" if before else "still_fails"
        sides = {
            name: {key: side[key] for key in ("result", "passed", "counted", "not_counted")}
            for name, side in (("base", base), ("new", new))
        }
        compared[change].append({**_named(case), **sides, "reason": reason})
    return compared


def _why_not_comparable(base: dict, new: dict) -> str | None:
    for name, side in (("first", base), ("second", new)):
        if side["result"] == "not_run":
            return f"No result for the {name} version: {side['reason']}"
    if base["case_version"] != new["case_version"]:
        return "The test was changed between the two runs"
    if base["template_hash"] != new["template_hash"]:
        return "The workspace that the test starts from was changed between the two runs"
    return None


def _named(case: dict) -> dict:
    return {"case_id": case["id"], "slug": case["slug"], "title": case["doc"]["title"]}
