"""results: what the Tests, test, Compare and Grader pages show. A wrong count is the worst bug here.

The runs and grades are put in the database; nothing is run or graded. What these tests fix beyond SLICES.md:

- `test_result` returns {result, passed, counted, not_counted, reason, batch_id, case_version, outdated, cost_usd,
  duration_ms, tries}. `not_counted` is how many tries ended without a verdict: an infrastructure error, cancelled,
  not graded. `outdated`: the tries ran an older version of the test than its current one.
  `counted` is how many tries passed or failed. `reason` says why a test is `not_run`.
- A try is {run_id, try_no, result, reason, status, error, cost_usd, duration_ms, final_text, grades, summary,
  summary_error}, and its result is passed, failed, not_graded or not_run.
- `run_result(store, run_id)` is that for any run. A hand run that was never checked is `not_checked`.
- A grade is {id, criterion_id, text, kind, stage, stage_title, verdict, graded_as, reason, evidence,
  grader_version, review}, and what else the AI grader noted (see test_grading.py). `verdict` is what counts,
  `graded_as` what the rule or the AI grader said. Both are None when the criterion has no grade.
- `batch_summary(store, version_id)` is a list with one entry per model: {model, passed, failed, flaky, not_run,
  total, cost_usd, duration_ms, tests}. `total` leaves out what didn't run. A test is {case_id, slug, title, result,
  passed, counted, not_counted, reason}.
- A test in `compare` is {case_id, slug, title, base, new, reason}; `base` and `new` are {result, passed, counted,
  not_counted, total, pending, outdated}.
- In both, a test's `total` is how many tries there are, and `pending` how many of them still get their verdict.
- `grader_stats` is {checked, agreed, by_version: [{version, checked, agreed}]}.
- An entry of `to_check` and `corrections` is {grade_id, run_id, kind, title, model, criterion_id, text, reason,
  evidence, grader_version} plus `verdict`, or `ai_verdict`, `human_verdict` and `why`.
"""

import pytest
from grading_kit import (
    CAUSE,
    POLITE,
    QUEUED,
    QUOTE,
    RUNNING,
    USED,
    failed,
    infra,
    not_graded,
    passed,
    tried,
)
from sample_folder import MODEL, load

from evalcore import jobs, runqueue

OPUS = "claude-opus-5-6"


@pytest.fixture
def results():
    return load("evalcore.results")


@pytest.fixture
def review(lab):
    """A person says whether a grade is right."""

    def answer(grade_id, right, why=""):
        load("evalcore.grading").review(lab.store, grade_id, right, why)

    return answer


@pytest.fixture
def result_of(results, lab):
    def read(case_id, *, version=None, model=MODEL):
        return results.test_result(lab.store, version or lab.version, case_id, model)

    return read


def counts(result):
    return result["result"], result["passed"], result["counted"]


# --- one test -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tries, expected",
    [
        ([passed(), passed(), passed()], ("passed", 3, 3)),
        ([failed(), failed(), failed()], ("failed", 0, 3)),
        ([passed(), failed(), failed()], ("flaky", 1, 3)),
        ([failed(), passed(), passed()], ("flaky", 2, 3)),
        # An infrastructure problem says nothing about the folder.
        ([passed(), passed(), infra()], ("passed", 2, 2)),
        ([failed(), infra(), infra()], ("failed", 0, 1)),
        # A try without grades has not passed, and nobody knows whether it failed.
        ([passed(), passed(), not_graded()], ("not_run", 2, 2)),
        ([passed(), passed(), tried(graded_at=None)], ("not_run", 2, 2)),
        ([passed(), passed(), RUNNING], ("not_run", 2, 2)),
        ([passed(), passed(), QUEUED], ("not_run", 2, 2)),
        ([failed(), not_graded(), QUEUED], ("failed", 0, 1)),
        ([passed(), failed(), not_graded()], ("flaky", 1, 2)),
    ],
)
def test_a_test_passes_only_when_all_its_tries_passed(lab, result_of, tries, expected):
    case = lab.case("november")
    lab.batch({case: tries})

    found = result_of(case)

    assert counts(found) == expected
    assert bool(found["reason"]) == (expected[0] == "not_run")


@pytest.mark.parametrize(
    "outcome, tries_are, reason",
    [
        (infra("claude did not start: no sandbox"), "not_run", "no sandbox"),
        (not_graded("Not logged in"), "not_graded", "Not logged in"),
        (tried(graded_at=None), "not_graded", ""),
        (RUNNING, "not_run", ""),
        (QUEUED, "not_run", ""),
    ],
    ids=["infrastructure", "grading failed", "not graded yet", "running", "queued"],
)
def test_without_a_graded_try_a_test_has_not_run_and_says_why(lab, result_of, outcome, tries_are, reason):
    case = lab.case("november")
    lab.batch({case: [outcome, outcome]})

    found = result_of(case)

    assert counts(found) == ("not_run", 0, 0)
    assert found["reason"].strip() and reason in found["reason"]
    assert [one["result"] for one in found["tries"]] == [tries_are] * 2
    assert all(one["reason"].strip() and reason in one["reason"] for one in found["tries"])


def test_a_cancelled_test_has_not_run(lab, result_of):
    case = lab.case("november")
    batch = jobs.start_batch(lab.store, "gl-reconciler", lab.version, [case], [MODEL], 3, "all")
    runqueue.cancel(lab.store, batch)

    found = result_of(case)

    assert counts(found) == ("not_run", 0, 0)
    assert "cancel" in found["reason"].lower()


@pytest.mark.parametrize(
    "tries, not_counted",
    [
        ([passed(), infra(), infra()], 2),
        ([passed(), failed(), not_graded()], 1),
        ([failed(), infra(), not_graded()], 2),
        ([passed(), failed(), passed()], 0),
        ([tried("error", error="Timeout"), infra(), infra()], 2),
        ([passed(), QUEUED, RUNNING], 0),
        ([failed(), tried(graded_at=None), infra()], 1),
    ],
)
def test_it_is_said_how_many_tries_have_no_verdict(lab, results, result_of, tries, not_counted):
    """Otherwise "Passed 1 of 1" would hide that two tries could not be run. A try whose verdict is still to come
    is no such try."""
    case, cancelled, never = lab.case("november"), lab.case("cancelled"), lab.case("never")
    old, new = lab.new_version()
    lab.batch({case: [passed()] * 3}, version=old)
    lab.batch({case: tries}, version=new)
    runqueue.cancel(lab.store, jobs.start_batch(lab.store, "gl-reconciler", new, [cancelled], [MODEL], 3, "all"))

    found = [result_of(one)["not_counted"] for one in (case, cancelled, never)]
    assert found == [not_counted, 3, 0]
    [summary] = results.batch_summary(lab.store, new)
    assert {test["slug"]: test["not_counted"] for test in summary["tests"]} == {
        "november": not_counted, "cancelled": 3, "never": 0,
    }  # fmt: skip
    compared = results.compare(lab.store, old, new, MODEL)
    sides = {test["slug"]: (test["base"]["not_counted"], test["new"]["not_counted"])
             for tests in compared.values() for test in tests}  # fmt: skip
    assert sides == {"november": (0, not_counted), "cancelled": (0, 3), "never": (0, 0)}


def cancelled(lab, tries, **where):
    """A batch that a person cancels when this has come of it."""
    batch = lab.batch(tries, **where)
    runqueue.cancel(lab.store, batch)
    return batch


@pytest.mark.parametrize(
    "tries, expected, not_counted",
    [
        ([QUEUED, QUEUED, QUEUED], ("passed", 3, 3), 0),
        ([infra("Cancelled while it was running"), infra("No sandbox"), QUEUED], ("passed", 3, 3), 0),
        ([failed(), QUEUED, QUEUED], ("failed", 0, 1), 2),
        ([infra(), passed(), QUEUED], ("passed", 1, 1), 2),
        ([RUNNING, QUEUED, QUEUED], ("not_run", 0, 0), 2),  # it may still end with a result
    ],
    ids=["before anything ran", "nothing had a result", "one failed", "one passed", "one still runs"],
)
def test_a_cancelled_batch_counts_only_where_a_try_got_a_result(lab, result_of, tries, expected, not_counted):
    """Decision 68. Tries of two batches are never mixed."""
    case = lab.case("november")
    old = lab.batch({case: [passed()] * 3})
    new = cancelled(lab, {case: tries})

    found = result_of(case)

    assert (counts(found), found["not_counted"]) == (expected, not_counted)
    assert found["batch_id"] == (old if expected == ("passed", 3, 3) else new)


def test_what_a_cancelled_batch_replaces_goes_by_test_and_model(lab, result_of):
    fees, freight = lab.case("fees"), lab.case("freight")
    for model in (MODEL, OPUS):
        lab.batch({fees: [passed()], freight: [passed()]}, model=model)
    batch = jobs.start_batch(lab.store, "gl-reconciler", lab.version, [fees, freight], [MODEL, OPUS], 1, "all")
    [done] = [run for run in lab.runs(batch) if (run["case_id"], run["model"]) == (fees, MODEL)]
    lab.finish(done, failed())
    runqueue.cancel(lab.store, batch)

    found = {
        (case, model): result_of(case, model=model)["result"] for case in (fees, freight) for model in (MODEL, OPUS)
    }

    assert found == {
        (fees, MODEL): "failed",
        (fees, OPUS): "passed",
        (freight, MODEL): "passed",
        (freight, OPUS): "passed",
    }


def test_after_cancelling_twice_the_last_results_still_count(lab, results, result_of):
    """Wherever the counting tries are asked for."""
    case = lab.case("november")
    old, new = lab.new_version()
    lab.batch({case: [passed()] * 2}, version=old)
    counting = lab.batch({case: [passed()] * 2}, version=new)
    for _ in range(2):
        cancelled(lab, {case: [QUEUED] * 2}, version=new)

    assert result_of(case)["batch_id"] == counting
    [summary] = results.batch_summary(lab.store, new)
    assert (summary["passed"], summary["not_run"], summary["total"]) == (1, 0, 1)
    [[test]] = [tests for tests in results.compare(lab.store, old, new, MODEL).values() if tests]
    assert (test["base"]["result"], test["new"]["result"]) == ("passed", "passed")
    assert sorted(results.gradable_runs(lab.store, new)) == sorted(run["id"] for run in lab.runs(counting))
    assert not jobs.failed_cases(lab.store, new, MODEL)


def test_a_batch_that_a_login_error_has_stopped_still_counts(lab, result_of):
    """Nobody cancelled it, and the person has to see what is wrong."""
    case = lab.case("november")
    lab.batch({case: [passed()] * 2})
    batch = lab.batch({case: [infra("Not logged in")] * 2})
    lab.store.execute("UPDATE batches SET status = 'done', error = 'Not logged in' WHERE id = ?", (batch,))

    found = result_of(case)

    assert (counts(found), found["batch_id"]) == (("not_run", 0, 0), batch)
    assert "Not logged in" in found["reason"]


def test_a_test_that_was_never_started_has_not_run(lab, result_of):
    found = result_of(lab.case("november"))

    assert counts(found) == ("not_run", 0, 0)
    assert found["reason"].strip()
    assert (found["tries"], found["batch_id"], found["cost_usd"]) == ([], None, None)


def test_a_criterion_without_a_grade_is_not_a_pass(lab, result_of):
    case = lab.case("november", (USED, CAUSE, POLITE))
    lab.batch({case: [tried(grades={"used": "passed", "cause": "passed"})]})

    found = result_of(case)

    assert counts(found) == ("not_run", 0, 0)
    [only] = found["tries"]
    assert only["result"] == "not_graded" and POLITE["text"] in only["reason"]
    grades = {grade["criterion_id"]: grade for grade in only["grades"]}
    assert (grades["polite"]["verdict"], grades["polite"]["graded_as"]) == (None, None)
    assert grades["cause"]["verdict"] == "passed"


def test_grades_that_were_replaced_do_not_count(lab, result_of):
    case = lab.case("november")
    batch = lab.batch({case: [passed()]})
    lab.add_grade(lab.run_of(batch, case), "cause", "failed", current=0)

    assert counts(result_of(case)) == ("passed", 1, 1)
    assert len(result_of(case)["tries"][0]["grades"]) == 2


def test_an_agent_that_did_not_finish_fails_whatever_its_grades_say(lab, result_of):
    case = lab.case("november")
    good = {"used": "passed", "cause": "passed"}
    lab.batch({case: [tried("error", good, error="Timeout: the agent did not finish within 900 s")]})

    found = result_of(case)

    assert counts(found) == ("failed", 0, 1)
    assert "Timeout" in found["tries"][0]["reason"]


def test_an_agent_that_did_not_finish_fails_also_when_grading_failed(lab, result_of):
    case = lab.case("november")
    lab.batch({case: [tried("error", error="Timeout: the agent did not finish. Grading failed: Not logged in")]})

    found = result_of(case)

    assert counts(found) == ("failed", 0, 1)
    assert found["tries"][0]["result"] == "failed" and "Timeout" in found["tries"][0]["reason"]


def test_only_the_last_attempt_of_a_try_counts(lab, result_of):
    case = lab.case("november")
    batch = lab.batch({case: [infra(), passed()]})
    first, _ = lab.runs(batch)
    again = lab.try_again(first["id"], failed())

    found = result_of(case)

    assert (counts(found), found["not_counted"]) == (("flaky", 1, 2), 0)
    assert [(one["try_no"], one["result"]) for one in found["tries"]] == [(1, "failed"), (2, "passed")]
    assert found["tries"][0]["run_id"] == again


def test_the_latest_batch_counts_for_each_version_and_model(lab, result_of):
    case, other = lab.case("november"), lab.case("december")
    lab.batch({case: [failed()], other: [passed()]})
    latest = lab.batch({case: [passed(), passed()]})
    lab.batch({case: [failed()]}, model=OPUS)
    old, new = lab.new_version()
    lab.batch({case: [failed(), passed()]}, version=new)

    assert counts(result_of(case, version=old)) == ("passed", 2, 2)
    assert result_of(case, version=old)["batch_id"] == latest
    assert counts(result_of(other, version=old)) == ("passed", 1, 1), "the latest batch did not hold this test"
    assert counts(result_of(case, version=old, model=OPUS)) == ("failed", 0, 1)
    assert counts(result_of(case, version=new)) == ("flaky", 1, 2)
    assert counts(result_of(other, version=new)) == ("not_run", 0, 0)


def test_an_older_result_does_not_hide_that_the_latest_batch_could_not_run(lab, result_of):
    case = lab.case("november")
    lab.batch({case: [passed()]})
    lab.batch({case: [infra("No sandbox")]})

    found = result_of(case)

    assert counts(found) == ("not_run", 0, 0)
    assert "No sandbox" in found["reason"]


def test_a_result_of_an_older_version_of_the_test_counts_and_says_so(lab, results, result_of):
    case = lab.case("november")
    assert result_of(case)["outdated"] is False, "nothing ran"
    lab.batch({case: [passed()]})
    assert result_of(case)["outdated"] is False

    lab.edit(case, expected="Something else.")
    found = result_of(case)
    assert (counts(found), found["outdated"], found["case_version"]) == (("passed", 1, 1), True, 1)
    [summary] = results.batch_summary(lab.store, lab.version)
    assert (summary["passed"], summary["total"]) == (1, 1)

    lab.batch({case: [failed()]})
    found = result_of(case)
    assert (counts(found), found["outdated"], found["case_version"]) == (("failed", 0, 1), False, 2)


def test_a_try_has_everything_its_page_shows(lab, result_of):
    case = lab.case("november", (POLITE, CAUSE, USED))
    grades = {"polite": "passed", "cause": "failed", "used": "passed"}
    batch = lab.batch({case: [tried(grades=grades, cost_usd=0.4, duration_ms=98_000, final_text="Two breaks.")]})
    run = lab.run_of(batch, case)

    found = result_of(case)

    assert found["case_version"] == 1
    [only] = found["tries"]
    wanted = {"run_id": run, "try_no": 1, "result": "failed", "status": "done", "error": None, "cost_usd": 0.4,
              "duration_ms": 98_000, "final_text": "Two breaks.", "summary": None}  # fmt: skip
    assert {key: only[key] for key in wanted} == wanted
    shown = [(grade["criterion_id"], grade["stage"], grade["stage_title"]) for grade in only["grades"]]
    assert shown == [("used", "pull", "Pull balances"), ("cause", "trace", "Trace causes"), ("polite", None, None)], (
        "in the order of the folder's stages, then those without a stage"
    )
    used, cause, _ = only["grades"]
    assert (used["kind"], used["grader_version"], cause["kind"], cause["grader_version"]) == ("rule", None, "ai", "v1")
    assert (cause["id"], cause["text"], cause["reason"]) == (lab.grade_id(run), CAUSE["text"], "It failed.")
    assert cause["evidence"][0]["quote"] == QUOTE
    assert (cause["verdict"], cause["graded_as"], cause["review"]) == ("failed", "failed", None)


# --- one run, also by hand ----------------------------------------------------------------


def test_the_result_of_one_run_is_the_try_of_its_test(lab, results, result_of):
    case = lab.case("november")
    batch = lab.batch({case: [passed(), failed(), infra()]})

    found = [results.run_result(lab.store, run["id"]) for run in lab.runs(batch)]

    assert [one["result"] for one in found] == ["passed", "failed", "not_run"]
    assert found == result_of(case)["tries"]


@pytest.mark.parametrize("status", ["done", "error"])
def test_a_hand_run_without_grades_is_not_checked(lab, results, result_of, status):
    case = lab.case("november")
    lab.batch({case: [passed()]})
    run = lab.hand_run("Reconcile Monday")
    lab.store.execute("UPDATE runs SET status = ? WHERE id = ?", (status, run))

    found = results.run_result(lab.store, run)

    assert (found["run_id"], found["result"], found["grades"], found["summary"]) == (run, "not_checked", [], None)
    assert set(found) == set(result_of(case)["tries"][0])


def test_a_checked_hand_run_shows_the_test_as_it_was_then(lab, results, review):
    case, run = lab.case("november"), lab.hand_run("Reconcile Monday")
    lab.add_grade(run, "used", "passed")
    grade = lab.add_grade(run, "cause", "failed")
    lab.note_check(run, case)
    lab.edit(case, criteria=[USED, {**CAUSE, "text": "Names both fees"}, POLITE])

    found = results.run_result(lab.store, run)
    assert found["result"] == "failed"
    assert [(one["criterion_id"], one["text"], one["verdict"]) for one in found["grades"]] == [
        ("used", USED["text"], "passed"), ("cause", CAUSE["text"], "failed"),
    ]  # fmt: skip
    [to_check] = results.to_check(lab.store, 10)
    assert (to_check["title"], to_check["text"]) == ("Reconcile Monday", CAUSE["text"])

    review(grade, False)
    assert results.run_result(lab.store, run)["result"] == "passed"


def test_a_checked_hand_run_never_counts_as_a_test(lab, results, result_of):
    case, only_by_hand = lab.case("november"), lab.case("only-by-hand")
    old, new = lab.new_version()
    for checked in (case, only_by_hand):
        run = lab.hand_run("Reconcile Monday")
        lab.add_grade(run, "used", "passed")
        lab.add_grade(run, "cause", "failed")
        lab.note_check(run, checked)
    assert results.batch_summary(lab.store, new) == []

    for version in (old, new):
        lab.batch({case: [passed()]}, version=version)

    assert counts(result_of(case)) == ("passed", 1, 1)
    assert counts(result_of(only_by_hand)) == ("not_run", 0, 0)
    [summary] = results.batch_summary(lab.store, new)
    assert (summary["passed"], summary["total"], summary["not_run"]) == (1, 1, 1)
    compared = results.compare(lab.store, old, new, MODEL)
    assert {name: [test["slug"] for test in tests] for name, tests in compared.items() if tests} == {
        "still_passes": ["november"], "not_comparable": ["only-by-hand"],
    }  # fmt: skip
    assert jobs.failed_cases(lab.store, new, MODEL) == []


# --- "Failed only" ------------------------------------------------------------------------


def test_failed_only_is_every_test_that_did_not_pass_all_its_tries(lab, review):
    outcomes = {
        "passed": [passed(), passed()], "failed": [failed(), failed()], "flaky": [passed(), failed()],
        "infra": [passed(), infra()], "not-graded": [passed(), not_graded()],
        "wrongly-failed": [passed(), failed()], "wrongly-passed": [passed(), passed()], "retired": [failed(), failed()],
    }  # fmt: skip
    ids = {slug: lab.case(slug) for slug in outcomes}
    lab.case("never-started")
    batch = lab.batch({ids[slug]: tries for slug, tries in outcomes.items()})
    lab.store.execute("UPDATE cases SET status = 'retired' WHERE id = ?", (ids["retired"],))
    for slug in ("wrongly-failed", "wrongly-passed"):
        second = [run["id"] for run in lab.runs(batch) if run["case_id"] == ids[slug]][1]
        review(lab.grade_id(second), False)
    cancelled = lab.case("cancelled")
    runqueue.cancel(
        lab.store, jobs.start_batch(lab.store, "gl-reconciler", lab.version, [cancelled], [MODEL], 2, "all")
    )

    wanted = [ids[slug] for slug in ("failed", "flaky", "infra", "not-graded", "wrongly-passed")] + [cancelled]
    assert sorted(jobs.failed_cases(lab.store, lab.version, MODEL)) == sorted(wanted)


@pytest.mark.parametrize("status", ["done", "error"])
def test_failed_only_waits_until_every_try_is_graded(lab, status):
    """Otherwise a second batch would start while the first one still gets its grades."""
    case = lab.case("november")
    batch = lab.batch({case: [failed(), tried(status, graded_at=None)]})
    assert jobs.failed_cases(lab.store, lab.version, MODEL) == []

    lab.store.execute("UPDATE runs SET graded_at = '2026-12-22T00:00:00Z' WHERE batch_id = ?", (batch,))
    assert jobs.failed_cases(lab.store, lab.version, MODEL) == [case]


def test_a_failed_test_stays_in_failed_only_until_it_passes_itself(lab):
    one, two = lab.case("one"), lab.case("two")
    lab.batch({one: [failed()], two: [failed()]})

    lab.batch({one: [passed()]})
    assert jobs.failed_cases(lab.store, lab.version, MODEL) == [two]

    lab.batch({two: [passed()]})
    assert jobs.failed_cases(lab.store, lab.version, MODEL) == []


# --- the Tests page -----------------------------------------------------------------------


def test_the_summary_counts_the_tests_and_puts_the_failed_ones_first(lab, results):
    cases = {slug: lab.case(slug) for slug in ("a-passed", "b-flaky", "c-not-run", "d-failed", "e-passed", "f-failed")}
    never = lab.case("g-never-started")
    good, bad = [passed()] * 3, [failed()] * 3
    outcomes = [good, [passed(), failed(), failed()], [infra("No sandbox")] * 3, bad, good, bad]
    lab.batch(dict(zip(cases.values(), outcomes, strict=True)))

    [summary] = results.batch_summary(lab.store, lab.version)

    assert summary["model"] == MODEL
    assert (summary["passed"], summary["total"]) == (2, 5), "a test that didn't run is not a failed one"
    assert (summary["failed"], summary["flaky"], summary["not_run"]) == (2, 1, 2)
    tests = summary["tests"]
    assert [(test["slug"], *counts(test)) for test in tests] == [
        ("d-failed", "failed", 0, 3), ("f-failed", "failed", 0, 3), ("b-flaky", "flaky", 1, 3),
        ("a-passed", "passed", 3, 3), ("e-passed", "passed", 3, 3),
        ("c-not-run", "not_run", 0, 0), ("g-never-started", "not_run", 0, 0),
    ]  # fmt: skip
    assert "No sandbox" in tests[5]["reason"] and tests[6]["reason"].strip()
    assert (tests[6]["case_id"], tests[6]["title"]) == (never, "Reconcile November")


def test_the_summary_adds_up_the_latest_batch_of_each_test(lab, results):
    fixed, same = lab.case("fixed"), lab.case("same")
    lab.batch({fixed: [failed(cost_usd=7.0)], same: [passed(cost_usd=0.40)]})
    lab.batch({fixed: [passed(cost_usd=0.52)]})

    [summary] = results.batch_summary(lab.store, lab.version)

    assert (summary["passed"], summary["total"]) == (2, 2)
    assert summary["cost_usd"] == pytest.approx(0.46)


def test_cost_and_time_are_averages_over_the_runs_that_count(lab, results):
    one, two = lab.case("one"), lab.case("two")
    lab.batch({
        one: [passed(cost_usd=0.10, duration_ms=60_000), passed(cost_usd=0.20, duration_ms=90_000)],
        two: [failed(cost_usd=0.60, duration_ms=144_000), infra(cost_usd=9.0, duration_ms=9_000_000)],
    })  # fmt: skip

    [summary] = results.batch_summary(lab.store, lab.version)

    assert summary["cost_usd"] == pytest.approx(0.30)
    assert summary["duration_ms"] == pytest.approx(98_000)
    found = results.test_result(lab.store, lab.version, one, MODEL)
    assert (found["cost_usd"], found["duration_ms"]) == (pytest.approx(0.15), pytest.approx(75_000))


def test_an_unknown_cost_is_not_zero(lab, results):
    timed_out = tried("error", {"used": "passed", "cause": "failed"}, error="Timeout", cost_usd=None)
    known, unknown = lab.case("known"), lab.case("unknown")
    lab.batch({known: [passed(cost_usd=0.30)], unknown: [timed_out]})

    [summary] = results.batch_summary(lab.store, lab.version)

    assert summary["cost_usd"] == pytest.approx(0.30)
    assert results.test_result(lab.store, lab.version, unknown, MODEL)["cost_usd"] is None


def test_a_known_cost_of_zero_counts(lab, results):
    free, paid = lab.case("free"), lab.case("paid")
    lab.batch({free: [passed(cost_usd=0.0)], paid: [passed(cost_usd=0.50)]})

    [summary] = results.batch_summary(lab.store, lab.version)

    assert summary["cost_usd"] == pytest.approx(0.25)
    assert results.test_result(lab.store, lab.version, free, MODEL)["cost_usd"] == 0


def test_each_model_has_its_own_summary(lab, results):
    one, two = lab.case("one"), lab.case("two")
    assert results.batch_summary(lab.store, lab.version) == [], "no model was used yet"
    lab.batch({one: [passed()], two: [failed()]})
    lab.batch({one: [passed()]}, model=OPUS)

    found = {summary["model"]: summary for summary in results.batch_summary(lab.store, lab.version)}

    assert set(found) == {MODEL, OPUS}
    assert (found[MODEL]["passed"], found[MODEL]["total"], found[MODEL]["not_run"]) == (1, 2, 0)
    assert (found[OPUS]["passed"], found[OPUS]["total"], found[OPUS]["not_run"]) == (1, 1, 1)
    old, new = lab.new_version()
    assert results.batch_summary(lab.store, new) == []
    assert len(results.batch_summary(lab.store, old)) == 2


@pytest.mark.parametrize("status", ["draft", "retired"])
def test_only_approved_tests_count(lab, results, status):
    kept, other = lab.case("kept"), lab.case("other")
    lab.batch({kept: [passed(cost_usd=0.10)], other: [failed(cost_usd=5.0)]})
    lab.store.execute("UPDATE cases SET status = ? WHERE id = ?", (status, other))

    [summary] = results.batch_summary(lab.store, lab.version)

    assert [test["slug"] for test in summary["tests"]] == ["kept"]
    assert (summary["passed"], summary["total"], summary["cost_usd"]) == (1, 1, pytest.approx(0.10))
    compared = results.compare(lab.store, lab.version, lab.version, MODEL)
    assert [test["slug"] for tests in compared.values() for test in tests] == ["kept"]


def test_a_review_counts_everywhere(lab, results, review):
    """The grader failed one test wrongly and passed another wrongly."""
    fine, wrong = lab.case("fine"), lab.case("wrong")
    old, new = lab.new_version()
    lab.batch({fine: [passed()], wrong: [passed()]}, version=old)
    batch = lab.batch({fine: [failed()], wrong: [passed()]}, version=new)
    review(lab.grade_id(lab.run_of(batch, fine)), False)
    review(lab.grade_id(lab.run_of(batch, wrong)), False)

    [summary] = results.batch_summary(lab.store, new)
    assert [(test["slug"], *counts(test)) for test in summary["tests"]] == [
        ("wrong", "failed", 0, 1),
        ("fine", "passed", 1, 1),
    ]
    assert (summary["passed"], summary["total"]) == (1, 2)
    compared = results.compare(lab.store, old, new, MODEL)
    assert {name: [test["slug"] for test in tests] for name, tests in compared.items() if tests} == {
        "broke": ["wrong"], "still_passes": ["fine"],
    }  # fmt: skip
    assert jobs.failed_cases(lab.store, new, MODEL) == [wrong], '"Failed only" runs the same tests'


# --- comparing two versions ---------------------------------------------------------------


def test_compare_sorts_every_test_by_what_changed(lab, results):
    good, flaky, bad = [passed()] * 3, [passed(), passed(), failed()], [failed()] * 3
    changes = {
        "fixed": (bad, good), "fixed-from-flaky": (flaky, good),
        "broke": (good, bad), "broke-to-flaky": (good, flaky),
        "fails": (bad, bad), "better-but-flaky": (bad, flaky), "still-flaky": (flaky, flaky),
        "passes": (good, good),
    }  # fmt: skip
    ids = {slug: lab.case(slug) for slug in changes}
    old, new = lab.new_version()
    lab.batch({ids[slug]: before for slug, (before, _) in changes.items()}, version=old)
    lab.batch({ids[slug]: after for slug, (_, after) in changes.items()}, version=new)

    found = results.compare(lab.store, old, new, MODEL)

    assert {name: {test["slug"] for test in tests} for name, tests in found.items()} == {
        "fixed": {"fixed", "fixed-from-flaky"},
        "broke": {"broke", "broke-to-flaky"},
        "still_fails": {"fails", "better-but-flaky", "still-flaky"},
        "still_passes": {"passes"},
        "not_comparable": set(),
    }
    [test] = [test for test in found["broke"] if test["slug"] == "broke-to-flaky"]
    assert (test["case_id"], test["title"]) == (ids["broke-to-flaky"], "Reconcile November")
    same = {"counted": 3, "not_counted": 0, "total": 3, "pending": 0, "outdated": False}
    assert test["base"] == {"result": "passed", "passed": 3, **same}
    assert test["new"] == {"result": "flaky", "passed": 2, **same}


def test_a_test_that_was_changed_in_between_is_not_compared(lab, results):
    edited, same = lab.case("edited"), lab.case("same")
    old, new = lab.new_version()
    lab.batch({edited: [failed()], same: [failed()]}, version=old)
    lab.edit(edited, expected="Something easier.")
    lab.batch({edited: [passed()], same: [passed()]}, version=new)

    found = results.compare(lab.store, old, new, MODEL)

    [test] = found["not_comparable"]
    assert test["slug"] == "edited" and "test" in test["reason"] and "changed" in test["reason"]
    assert [test["slug"] for test in found["fixed"]] == ["same"]


@pytest.mark.parametrize("edited", [True, False])
def test_a_test_that_started_from_other_files_is_not_compared(lab, results, edited):
    shop = lab.sample.workspaces / "shop"
    shop.mkdir(parents=True)
    (shop / "orders.sql").write_text("select 1")
    case = lab.case("november", workspace="shop")
    old, new = lab.new_version()
    lab.batch({case: [failed()]}, version=old)
    if edited:
        (shop / "orders.sql").write_text("select 2")
    lab.batch({case: [passed()]}, version=new)

    found = results.compare(lab.store, old, new, MODEL)

    if edited:
        [test] = found["not_comparable"]
        assert found["fixed"] == [] and "workspace" in test["reason"]
    else:
        assert [test["slug"] for test in found["fixed"]] == ["november"]


@pytest.mark.parametrize("missing", ["base", "new"])
@pytest.mark.parametrize(
    "outcome, reason",
    [
        (None, ""),
        (infra("No sandbox"), "No sandbox"),
        (not_graded("Not logged in"), "Not logged in"),
        (QUEUED, ""),
    ],
    ids=["never started", "infrastructure", "not graded", "queued"],
)
def test_a_test_without_a_result_on_one_side_is_not_compared(lab, results, missing, outcome, reason):
    case, other = lab.case("november"), lab.case("other")
    old, new = lab.new_version()
    without, with_result = (old, new) if missing == "base" else (new, old)
    lab.batch({case: [passed()], other: [passed()]}, version=with_result)
    lab.batch({other: [passed()]} | ({case: [outcome]} if outcome else {}), version=without)

    found = results.compare(lab.store, old, new, MODEL)

    [test] = found["not_comparable"]
    assert test["slug"] == "november" and test["reason"].strip() and reason in test["reason"]
    assert counts(test[missing]) == ("not_run", 0, 0)
    assert [test["slug"] for test in found["still_passes"]] == ["other"]
    assert found["broke"] == found["fixed"] == []


# --- the Grader page ----------------------------------------------------------------------


def ai_grades(lab, *verdicts, version="v1", **grade):
    """One hand run with an AI grade for each verdict. Returns the ids of the grades."""
    run = lab.hand_run("Reconcile Monday")
    return [
        lab.add_grade(run, f"check-{number}", verdict, version=version, **grade)
        for number, verdict in enumerate(verdicts, 1)
    ]


def test_the_statistics_compare_people_with_the_ai_grader(lab, results, review):
    assert results.grader_stats(lab.store) == {"checked": 0, "agreed": 0, "by_version": []}
    first, second, _ = ai_grades(lab, "passed", "failed", "passed")
    third, fourth = ai_grades(lab, "passed", "failed", version="v2")
    case = lab.case("november")
    run = lab.run_of(lab.batch({case: [passed()]}), case)
    for grade, right in [(first, True), (second, False), (third, True), (fourth, True), (lab.grade_id(run), True)]:
        review(grade, right)
    review(lab.grade_id(run, "used"), False)  # a rule's grade says nothing about the AI grader

    assert results.grader_stats(lab.store) == {
        "checked": 5,
        "agreed": 4,
        "by_version": [{"version": "v1", "checked": 3, "agreed": 2}, {"version": "v2", "checked": 2, "agreed": 2}],
    }


def test_the_versions_are_in_the_order_they_were_made(lab, results, review):
    for version in ("v10", "v2", "v1"):
        [grade] = ai_grades(lab, "passed", version=version)
        review(grade, True)

    assert [entry["version"] for entry in results.grader_stats(lab.store)["by_version"]] == ["v1", "v2", "v10"]


def test_a_second_review_is_counted_once(lab, results, review):
    [grade] = ai_grades(lab, "passed")
    review(grade, False)
    review(grade, True)

    assert results.grader_stats(lab.store)["checked"] == 1
    assert results.grader_stats(lab.store)["agreed"] == 1
    assert results.corrections(lab.store) == []


def test_a_regrade_does_not_change_which_version_was_checked(lab, results, review):
    """v1 was wrong. v2 now says what the person said, but nobody has checked v2."""
    case = lab.case("november")
    run = lab.run_of(lab.batch({case: [passed()]}), case)
    review(lab.grade_id(run), False)
    lab.store.execute("UPDATE grades SET is_current = 0 WHERE run_id = ? AND criterion_id = 'cause'", (run,))
    lab.add_grade(run, "cause", "failed", version="v2")

    assert results.grader_stats(lab.store) == {
        "checked": 1, "agreed": 0, "by_version": [{"version": "v1", "checked": 1, "agreed": 0}],
    }  # fmt: skip
    assert results.to_check(lab.store, 10) == [], "the person has said what is true here"


def ids(entries):
    return [entry["grade_id"] for entry in entries]


def test_grades_to_check_are_current_ai_grades_that_nobody_checked(lab, results, review):
    case = lab.case("november")
    run = lab.run_of(lab.batch({case: [passed()]}), case)  # one grade by a rule, one by the AI grader
    checked, unchecked = ai_grades(lab, "passed", "failed")
    ai_grades(lab, "passed", current=0)
    review(checked, True)

    found = results.to_check(lab.store, 10)

    assert set(ids(found)) == {lab.grade_id(run), unchecked}
    entries = {entry["grade_id"]: entry for entry in found}
    from_test, by_hand = entries[lab.grade_id(run)], entries[unchecked]
    assert (from_test["kind"], from_test["title"], from_test["text"]) == ("test", "Reconcile November", CAUSE["text"])
    assert (from_test["run_id"], from_test["model"], from_test["criterion_id"]) == (run, MODEL, "cause")
    assert (from_test["verdict"], from_test["reason"], from_test["grader_version"]) == ("passed", "It passed.", "v1")
    assert from_test["evidence"][0]["quote"] == QUOTE
    assert (by_hand["kind"], by_hand["title"], by_hand["text"]) == ("hand", "Reconcile Monday", "check-2")


@pytest.mark.parametrize("many, few", [("passed", "failed"), ("failed", "passed")])
def test_grades_to_check_mix_passes_and_fails(lab, results, many, few):
    """Only checking fails would never find a false pass."""
    ai_grades(lab, *[many] * 12, *[few] * 2)

    first = results.to_check(lab.store, 4)

    assert len(first) == 4
    assert {entry["verdict"] for entry in first} == {"passed", "failed"}


def test_grades_without_a_verified_quote_are_checked_first(lab, results):
    ai_grades(lab, *["passed", "failed"] * 6)
    unproven = ai_grades(lab, "failed", "failed", verified=False)

    assert set(ids(results.to_check(lab.store, 2))) == set(unproven)


def test_grades_to_check_keep_their_order_until_they_are_answered(lab, results, review):
    """So a grade doesn't jump away while somebody works through the list."""
    ai_grades(lab, *["passed"] * 6, *["failed"] * 3)
    entries = results.to_check(lab.store, 9)
    before = ids(entries)
    assert len(set(before)) == 9
    assert ids(results.to_check(lab.store, 9)) == before
    assert ids(results.to_check(lab.store, 4)) == before[:4]

    # Two passes: if checked grades were dropped before mixing, the other passes would now move up.
    answered = [entry["grade_id"] for entry in entries if entry["verdict"] == "passed"][:2]
    for grade in answered:
        review(grade, True)

    left = [grade for grade in before if grade not in answered]
    assert ids(results.to_check(lab.store, 9)) == left
    assert ids(results.to_check(lab.store, 4)) == left[:4]


def test_corrections_show_where_a_person_disagreed_with_the_ai_grader(lab, results, review):
    case = lab.case("november")
    run = lab.run_of(lab.batch({case: [passed()]}), case)
    by_hand, right = ai_grades(lab, "failed", "passed", version="v2")
    review(lab.grade_id(run), False, "It names no cause.")
    review(lab.grade_id(run, "used"), False, "A rule, not the AI grader.")
    review(right, True, "Fine.")
    review(by_hand, False, "It does greet.")

    newest, oldest = results.corrections(lab.store)

    assert (newest["grade_id"], newest["kind"], newest["title"]) == (by_hand, "hand", "Reconcile Monday")
    assert (newest["ai_verdict"], newest["human_verdict"], newest["why"]) == ("failed", "passed", "It does greet.")
    assert (oldest["run_id"], oldest["kind"], oldest["title"]) == (run, "test", "Reconcile November")
    assert (oldest["criterion_id"], oldest["text"]) == ("cause", CAUSE["text"])
    assert (oldest["ai_verdict"], oldest["human_verdict"], oldest["why"]) == ("passed", "failed", "It names no cause.")
    assert (oldest["grader_version"], oldest["reason"]) == ("v1", "It passed.")
    assert oldest["evidence"][0]["quote"] == QUOTE


# --- the numbers behind "Failed 1 of 3 tries, 2 still to come" ----------------------------


@pytest.mark.parametrize(
    "tries, total, pending",
    [
        ([passed(), passed(), passed()], 3, 0),
        ([failed(), QUEUED, RUNNING], 3, 2),
        ([failed(), tried(graded_at=None), infra()], 3, 1),
        ([failed(), infra(), not_graded()], 3, 0),
    ],
)
def test_it_is_said_how_many_tries_there_are_and_how_many_are_to_come(lab, results, tries, total, pending):
    case = lab.case("november")
    old, new = lab.new_version()
    lab.batch({case: [passed()] * 2}, version=old)
    lab.batch({case: tries}, version=new)

    [shown] = results.batch_summary(lab.store, new)[0]["tests"]
    assert (shown["total"], shown["pending"]) == (total, pending)

    [entry] = [entry for group in results.compare(lab.store, old, new, MODEL).values() for entry in group]
    assert (entry["base"]["total"], entry["base"]["pending"]) == (2, 0)
    assert (entry["new"]["total"], entry["new"]["pending"]) == (total, pending)


def test_a_comparison_says_which_side_ran_an_older_test(lab, results):
    changed, same = lab.case("changed"), lab.case("same")
    old, new = lab.new_version()
    for version in (old, new):
        lab.batch({changed: [passed()], same: [passed()]}, version=version)
    lab.edit(changed, prompt="Reconcile it again.")

    entries = results.compare(lab.store, old, new, MODEL)["still_passes"]

    outdated = {entry["slug"]: (entry["base"]["outdated"], entry["new"]["outdated"]) for entry in entries}
    assert outdated == {"changed": (True, True), "same": (False, False)}


@pytest.mark.parametrize("tries, shown_as", [
    ([passed(), tried(graded_at=None), QUEUED], "unfinished"), ([passed(), tried(graded_at=None)], "unfinished"),
    ([passed(), not_graded()], "not_graded"),
])  # fmt: skip
def test_a_grade_that_is_still_to_come_is_not_a_missing_one(lab, result_of, tries, shown_as):
    case = lab.case("november")
    lab.batch({case: tries})

    assert result_of(case)["shown_as"] == shown_as
