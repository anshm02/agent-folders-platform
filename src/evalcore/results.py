"""What came of the runs. Every page and "Failed only" count with the functions in here.

"Failed only" runs more than the tests that the Tests page calls failed or flaky: also those that passed or have no
result because some of their tries couldn't be run or graded (`not_counted`).

`_result_of_run` decides about one try, `_result_of_test` about all tries of a test, and `NEWEST_TRIES` says which
runs count.
"""

import json
from collections import defaultdict

from evalcore import cases, folders, measures, reviews, trace
from evalcore.reviews import corrections, grader_stats, to_check
from evalcore.store import Store

__all__ = [
    "all_tries",
    "approved_tests",
    "batch_summary",
    "compare",
    "corrections",
    "drafts_waiting",
    "gradable_runs",
    "grader_scores",
    "grader_stats",
    "hand_runs",
    "is_outdated",
    "last_run_at",
    "last_test_at",
    "latest_results",
    "latest_version_of_test",
    "list_runs",
    "models_used",
    "open_batches",
    "results_by_model",
    "run_result",
    "test_result",
    "to_check",
    "ungraded_criteria",
]

SHOWN_OF_TEST = ("result", "passed", "counted", "not_counted", "total", "pending", "outdated")
FAILED_FIRST = ["failed", "flaky", "passed", "not_run"]
NOT_RUN = {
    "queued": "Waiting to run",
    "running": "Running now",
    "infra_error": "It could not be run",
}
SUMMARY_PARTS = ("context", "task", "action", "result")
RUNS_PER_PAGE = 200
SCORES = ("agreement", "false_pass_rate", "consistency", "quotes_verified")
SHOWN_RUNS = {
    "all": "TRUE",
    "hand": "r.kind = 'hand'",
    "tests": "r.kind = 'test'",
    "errors": "r.status IN ('error', 'infra_error')",
}
NOTED_BY_GRADER = ("grader_version", "fingerprint", "grader_model", "findings", "cost_usd", "duration_ms")
# For each test and model: the latest batch that held the test, and in it the newest attempt of every try. A batch that
# was cancelled before any try of the test had a result counts only if there is no other. One that runs may get one.
NEWEST_TRIES = """
SELECT * FROM runs WHERE rowid IN (
    SELECT max(runs.rowid)
    FROM runs JOIN (
        SELECT case_id, model, coalesce(
            max(batch_id) FILTER (WHERE NOT (batch_status = 'cancelled' AND status = 'infra_error')),
            max(batch_id)
        ) AS batch_id
        FROM runs JOIN (SELECT id AS batch_id, status AS batch_status FROM batches) USING (batch_id)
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


def is_outdated(store: Store, run: dict) -> bool:
    """The test was changed after this run, or after the check of a hand run."""
    case = cases.get(store, run["case_id"] or run["checked_case_id"] or 0)
    return case is not None and case["version"] != (run["case_version"] or run["checked_case_version"])


def ungraded_criteria(store: Store, folder_id: str, doc: dict) -> list[dict]:
    """What a test asks for, in the form that a run's grades have, for a test without a run."""
    stages = folders.get(store, folder_id)["config"].get("stages") or []
    return _by_stage([_shown_grade(criterion, None, None) for criterion in doc["criteria"]], stages)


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
    run = measures.usable(run)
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


def results_by_model(store: Store, version_id: int, case_id: int) -> dict[str, dict]:
    """What `test_result` gives, for each model that the test was started with."""
    found = _results(store, version_id, case_id=case_id)
    return {model: found[case_id, model] for _, model in sorted(found)}


def latest_version_of_test(store: Store, folder_id: str, case_id: int) -> dict:
    """The newest version in which this test passed or failed, or the live one."""
    for version in _tried_versions(store, folder_id, case_id):
        if any(result["counted"] for result in results_by_model(store, version["id"], case_id).values()):
            return version
    return folders.current_version(store, folder_id)


def _tried_versions(store: Store, folder_id: str, case_id: int | None = None) -> list[dict]:
    """The folder's own versions in which a test ran to its end, the newest first."""
    return store.all(
        "SELECT * FROM folder_versions WHERE folder_id = ? AND NOT from_copy AND id IN (SELECT version_id FROM runs "
        "WHERE kind = 'test' AND status IN ('done', 'error') AND case_id = coalesce(?, case_id)) ORDER BY number DESC",
        (folder_id, case_id),
    )


def all_tries(store: Store, version_id: int, model: str) -> dict[int, list[dict]]:
    """By case id, every try of the test as it is now with this folder version, whichever batch it was in, the oldest
    first. Of a try that was started more than once, the newest attempt. Tries that a person stopped are left out."""
    runs = store.all(
        "SELECT r.* FROM runs r JOIN cases c ON c.id = r.case_id WHERE r.rowid IN (SELECT max(rowid) FROM runs "
        "WHERE version_id = ? AND model = ? AND kind = 'test' GROUP BY batch_id, case_id, try_no) "
        "AND r.case_version = c.current_version AND c.status = 'approved' AND NOT (r.status = 'infra_error' "
        "AND r.batch_id IN (SELECT id FROM batches WHERE status = 'cancelled')) ORDER BY r.rowid",
        (version_id, model),
    )
    tries = defaultdict(list)
    for run, found in zip(runs, _with_results(store, runs), strict=True):
        tries[run["case_id"]].append(found)
    return dict(tries)


def gradable_runs(store: Store, version_id: int, case_id: int | None = None, model: str | None = None) -> list[str]:
    """The ids of the counting tries that have been graded once, so that they can be graded again."""
    runs = store.all(NEWEST_TRIES, {"version": version_id, "model": model, "case": case_id})
    return [run["id"] for run in runs if run["status"] in ("done", "error") and run["graded_at"]]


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
        "shown_as": _shown_as(result, tries),
        "passed": passed,
        "counted": len(counted),
        "total": len(tries),
        "pending": sum(one["pending"] for one in tries),
        "not_counted": sum(one["result"] in ("not_run", "not_graded") and not one["pending"] for one in tries),
        "reason": reason,
        "batch_id": batch["batch_id"],
        "case_version": batch["case_version"],
        "template_hash": batch["template_hash"],
        "outdated": bool(runs) and batch["case_version"] != current_version,
        **_averages(tries),
        "tries": tries,
    }


def _shown_as(result: str, tries: list[dict]) -> str:
    """`not_run` covers three things that people want to tell apart."""
    if result != "not_run" or all(one["result"] == "not_run" for one in tries):
        return result
    is_ungraded = any(one["result"] == "not_graded" and not one["pending"] for one in tries)
    return "not_graded" if is_ungraded else "unfinished"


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


def latest_results(store: Store, folder_id: str) -> dict:
    """{version, models}: the results of the live version or, if it has none, of the newest version with results."""
    for version in _tried_versions(store, folder_id):
        models = batch_summary(store, version["id"])
        if any(model["total"] for model in models):
            return {"version": version, "models": models}
    live = folders.current_version(store, folder_id)
    return {"version": live, "models": batch_summary(store, live["id"])}


def _summary(tests: list[tuple[dict, dict]]) -> dict:
    """`total` leaves out the tests without a result: they are not failed ones."""
    tests = sorted(tests, key=lambda test: FAILED_FIRST.index(test[1]["result"]))
    results = [result["result"] for _, result in tests]
    shown = (*SHOWN_OF_TEST, "shown_as", "reason")
    return {
        **{name: results.count(name) for name in FAILED_FIRST},
        "total": len(results) - results.count("not_run"),
        **_averages([one for _, result in tests for one in result["tries"]]),
        "tests": [
            {**_named(case), **{key: result[key] for key in shown}, "failed_on": _failed_on(result["tries"])}
            for case, result in tests
        ],
    }


def _failed_on(tries: list[dict]) -> list[str]:
    """The criteria that some try failed."""
    texts = [grade["text"] for one in tries for grade in one["grades"] if grade["verdict"] == "failed"]
    return list(dict.fromkeys(texts))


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
        sides = {name: {key: side[key] for key in SHOWN_OF_TEST} for name, side in (("base", base), ("new", new))}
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


# --- what goes on in a folder


def models_used(store: Store, folder_id: str) -> list[str]:
    """In tests of any version."""
    query = "SELECT DISTINCT model FROM runs WHERE folder_id = ? AND kind = 'test' ORDER BY model"
    rows = store.all(query, (folder_id,))
    return [row["model"] for row in rows]


def last_run_at(store: Store, folder_id: str) -> str | None:
    return _newest(store.all("SELECT DISTINCT started_at FROM runs WHERE folder_id = ?", (folder_id,)))


def last_test_at(store: Store, version_id: int) -> str | None:
    query = "SELECT DISTINCT started_at FROM runs WHERE version_id = ? AND kind = 'test'"
    return _newest(store.all(query, (version_id,)))


def _newest(rows: list[dict]) -> str | None:
    times = [row["started_at"] for row in rows if measures.time(row["started_at"])]
    return max(times, key=measures.moment, default=None)


def hand_runs(store: Store, folder_id: str) -> dict:
    """`new` are those that nobody has checked yet."""
    return store.one(
        "SELECT count(*) AS total, count(*) - count(checked_case_id) AS new FROM runs "
        "WHERE folder_id = ? AND kind = 'hand'",
        (folder_id,),
    )


def list_runs(store: Store, folder_id: str, show: str = "all", page: int = 1) -> dict:
    """{runs, more}: one page of the runs that have started, the newest first. `show` is a key of SHOWN_RUNS."""
    rows = store.all(
        "SELECT r.*, v.number AS version_number, coalesce(r.started_at, b.created_at) AS at FROM runs r "
        "LEFT JOIN batches b ON b.id = r.batch_id LEFT JOIN folder_versions v ON v.id = r.version_id "
        f"WHERE r.folder_id = ? AND r.status != 'queued' AND {SHOWN_RUNS[show]} "
        "ORDER BY at DESC, r.rowid DESC LIMIT ? OFFSET ?",
        (folder_id, RUNS_PER_PAGE + 1, RUNS_PER_PAGE * (page - 1)),
    )
    runs = rows[:RUNS_PER_PAGE]
    docs = cases.docs_of_runs(store, [run["id"] for run in runs])
    kept = ("kind", "model", "version_number")
    return {
        "runs": [
            {
                **found,
                **{key: run[key] for key in kept},
                "at": measures.time(run["at"]),
                "title": run["title"] or (docs[run["id"]] or {}).get("title"),
            }
            for run, found in zip(runs, _with_results(store, runs), strict=True)
        ],
        "more": len(rows) > RUNS_PER_PAGE,
    }


def open_batches(store: Store, folder_id: str) -> list[dict]:
    """The batches that still have something to run or to grade. `jobs.progress` says how far each is."""
    rows = store.all(
        "SELECT b.id, b.models_json, b.version_id, v.number AS version_number FROM batches b "
        "JOIN folder_versions v ON v.id = b.version_id WHERE b.folder_id = ? AND b.finished_at IS NULL ORDER BY b.id",
        (folder_id,),
    )
    return [{**row, "models": json.loads(row.pop("models_json"))} for row in rows]


def drafts_waiting(store: Store, folder_id: str) -> int:
    """Drafted tests that nobody has approved. Checks for one session never become a test."""
    return store.one(
        "SELECT count(*) AS n FROM cases WHERE folder_id = ? AND status = 'draft' AND coalesce(source, '') != ?",
        (folder_id, cases.RUN_CHECKS),
    )["n"]


# --- the grader on the answer key


def grader_scores(store: Store) -> dict[str, dict[str, dict]]:
    """{grader version: {set of the answer key: its last score}}, as scripts/score_grader.py noted them. Damaged lines
    are skipped."""
    rows, _ = trace.read_rows(store.path("grader_scores", "history.jsonl"))
    scores = defaultdict(dict)
    for row in filter(_is_score, rows):
        scores[row["version"]][row["set"]] = row
    return dict(scores)


def _is_score(row: dict) -> bool:
    is_named = all(isinstance(row.get(name), str) for name in ("version", "set"))
    return is_named and all(row.get(name) is None or measures.amount(row[name]) is not None for name in SCORES)
