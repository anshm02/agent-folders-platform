"""grading: storing the grades of a run, grading again, and a person's review.

Real run folders, the real rules and the real AI grader, which asks the fake `claude`. What these tests fix
beyond SLICES.md:

- `grade_run` stores all grades of a run or none. If one criterion can't be graded it raises, naming that criterion.
  The worker then waits (`RateLimited`) or marks the run "Grading failed: ..." (anything else).
- `grade_run` refuses with a ValueError what can't be graded: a run that hasn't finished, one with an
  infrastructure error, and a hand run, which has no test.
- `regrade(store, run_ids, version)` raises nothing and returns {graded: [run id], problems: [{run_id, reason}]}.
  At a usage limit it stops asking, and the runs that are left are listed as problems.
- `review(store, grade_id, right, why)`: `right` is about the verdict that this grade gave, not about the one that
  counts now.
- Of several reviews of the same run and criterion, the one given last counts, whichever grade it was about.
- Each grade of the AI grader also keeps `findings`, `left_out` (a JSON list), `fingerprint`, `grader_model`,
  `cost_usd` and `duration_ms`, in columns of these names. `failure_summaries.error` says why there is no summary.
- A review holds only for the wording that the person saw.
- A run without a whole log can't be graded: what is missing would look like the agent's failure. Only an agent that
  failed or timed out may leave a log that stops early.
- `check_run` grades a hand run with a test's criteria. The test and its version are noted on the run.
"""

import importlib.util
import json
import os
import shutil
import signal
import threading
import time
from pathlib import Path

import pytest
from fake_programs import FAKE_CLAUDE
from grading_kit import (
    ASKED_FOR_SUMMARY,
    CAUSE,
    EXPLAINS,
    LIMITED,
    OUT_OF_ORDER,
    POLITE,
    QUOTE,
    REPORT,
    RESETS_AT,
    SUMMARY,
    USED,
    WROTE_REPORT,
    asked_for,
    error_while_grading,
    says,
)
from run_dirs import make_run, skill
from sample_folder import MODEL, load, wait_for

from evalcore import cases, grader, jobs
from evalcore.runner import ClaudeCodeRunner

THREE = (USED, CAUSE, POLITE)


@pytest.fixture
def grading():
    return load("evalcore.grading")


@pytest.fixture
def results():
    return load("evalcore.results")


@pytest.fixture
def only_try(lab, results):
    """The one try of a run's test, as the pages get it."""

    def read(run_id):
        run = lab.store.one("SELECT * FROM runs WHERE id = ?", (run_id,))
        [found] = results.test_result(lab.store, run["version_id"], run["case_id"], run["model"])["tries"]
        return found

    return read


def summary_of(lab, run_id):
    return lab.store.one("SELECT * FROM failure_summaries WHERE run_id = ?", (run_id,))


# --- one run ------------------------------------------------------------------------------


def test_a_run_gets_the_grades_of_its_rules_and_of_the_ai_grader(grading, lab, ai):
    run = lab.finished_run()
    ai.answers(says("cause", "passed", reason="The report names the fee."))

    grading.grade_run(lab.store, run)

    used, cause = sorted(lab.rows(run), key=lambda row: row["kind"], reverse=True)
    assert (used["criterion_id"], used["kind"], used["verdict"]) == ("used", "rule", "passed")
    assert (used["stage"], used["grader_version"]) == ("pull", None)
    assert "gl-recon" in used["reason"] and json.loads(used["evidence_json"])
    assert (cause["criterion_id"], cause["kind"], cause["verdict"]) == ("cause", "ai", "passed")
    assert (cause["stage"], cause["grader_version"]) == ("trace", grader.current())
    assert cause["reason"] == "The report names the fee."
    [evidence] = json.loads(cause["evidence_json"])
    assert evidence["quote"] == QUOTE and evidence["verified"] is True and "report.md" in evidence["where"]
    assert len(ai.calls) == 1, "nobody asks the AI grader about a rule"


def test_a_grade_keeps_who_gave_it_and_what_it_was_based_on(grading, lab, ai, only_try):
    """Two grades by "v1" can differ if a prompt was edited, and the grader may not have seen everything."""
    run = lab.finished_run()
    ai.answers(says("cause", "passed"))
    grading.grade_run(lab.store, run)

    used, cause = only_try(run)["grades"]
    [version] = [version for version in grader.versions() if version["id"] == grader.current()]
    assert (cause["fingerprint"], cause["grader_model"]) == (version["fingerprint"], version["model"])
    assert (cause["findings"], cause["left_out"]) == ("The report, first line.", [])
    assert cause["cost_usd"] == pytest.approx(0.0125) and cause["duration_ms"] > 0
    assert (used["fingerprint"], used["grader_model"], used["cost_usd"]) == (None, None, None)
    [stored] = [row for row in lab.rows(run) if row["kind"] == "ai"]
    for column in ("fingerprint", "grader_model", "findings", "cost_usd", "duration_ms"):
        assert stored[column] == cause[column], column
    assert json.loads(stored["left_out"]) == []


def test_only_a_failed_run_gets_a_failure_summary_and_only_one(grading, lab, ai):
    bad, good = lab.finished_run(THREE, slug="bad"), lab.finished_run(THREE, slug="good")
    ai.answers(says("cause", "failed"), says("polite", "failed"), EXPLAINS)
    grading.grade_run(lab.store, bad)

    assert {part: summary_of(lab, bad)[part] for part in SUMMARY} == SUMMARY
    assert summary_of(lab, bad)["grader_version"] == grader.current()
    assert len(ai.calls) == 3, "two criteria and one summary, also when two criteria fail"

    ai.answers(says("cause", "passed"), says("polite", "passed"))
    grading.grade_run(lab.store, good)
    assert summary_of(lab, good) is None
    assert len(ai.calls) == 2


def test_a_run_that_timed_out_is_graded_on_what_it_left(grading, lab, ai):
    run = lab.finished_run((USED, WROTE_REPORT), status="error", error="Timeout: the agent did not finish", wrote=False)
    ai.answers(EXPLAINS)

    grading.grade_run(lab.store, run)

    assert lab.grades(run) == {"used": "passed", "report": "failed"}
    assert summary_of(lab, run)["result"] == SUMMARY["result"]
    assert lab.store.one("SELECT status, error FROM runs WHERE id = ?", (run,)) == {
        "status": "error", "error": "Timeout: the agent did not finish",
    }  # fmt: skip


@pytest.mark.parametrize("what", ["infra_error", "queued", "running", "by hand", "unknown"])
def test_what_cannot_be_graded_is_refused(grading, lab, ai, what):
    if what == "by hand":
        run = lab.hand_run("Reconcile Monday")
    elif what == "unknown":
        run = "no-such-run"
    else:
        run = lab.finished_run(status=what)
    ai.answers(says("cause", "passed"))

    with pytest.raises(ValueError):
        grading.grade_run(lab.store, run)
    assert lab.store.all("SELECT * FROM grades") == []
    assert ai.calls == []


def test_a_run_is_graded_by_the_version_of_the_test_that_it_ran(grading, lab, ai):
    run = lab.finished_run()
    [case] = lab.store.all("SELECT id FROM cases")
    lab.edit(case["id"], criteria=[USED, POLITE], expected="Something new.")
    ai.answers(says("cause", "passed"))

    grading.grade_run(lab.store, run)

    assert lab.grades(run) == {"used": "passed", "cause": "passed"}
    assert "Something new." not in ai.calls[0]["prompt"]


def test_half_an_emoji_from_the_grader_does_not_stop_the_storing(grading, lab, ai, only_try):
    """Models write one now and then. It isn't valid text, so the database refuses it."""
    half = "\ud83d"
    run = lab.finished_run()
    ai.answers(
        says(
            "cause",
            "failed",
            reason=f"No cause {half}",
            quote=f"Two fees {half}",
        ),
        {**ASKED_FOR_SUMMARY, "structured": {**SUMMARY, "result": f"Nobody can tell {half}"}},
    )

    grading.grade_run(lab.store, run)

    found = only_try(run)
    assert found["result"] == "failed"
    [cause] = [grade for grade in found["grades"] if grade["criterion_id"] == "cause"]
    assert cause["reason"].startswith("No cause") and cause["evidence"][0]["quote"].startswith("Two fees")
    assert found["summary"]["result"].startswith("Nobody can tell")


# --- a log that is lost or damaged --------------------------------------------------------

LOST = ["no folder", "no log", "an empty log", "garbage"]
NO_LOG = "The log of this run is missing or damaged"


def damage(lab, run_id, how):
    folder = lab.store.path("runs", run_id)
    log = folder / "raw.jsonl"
    if how == "no folder":
        shutil.rmtree(folder)
    elif how == "no log":
        log.unlink()
    elif how == "an empty log":
        log.write_text("")
    elif how == "garbage":
        log.write_bytes(b"\x00\xff not a log\n" * 20)
    elif how == "a line in the middle":
        lines = log.read_text().splitlines(keepends=True)
        lines[len(lines) // 2] = lines[len(lines) // 2][:20] + "\n"
        log.write_text("".join(lines))
    else:
        log.write_text("".join(log.read_text().splitlines(keepends=True)[:2]))


@pytest.mark.parametrize("how", [*LOST, "cut off", "a line in the middle"])
def test_a_run_without_its_log_is_never_a_failed_test(grading, lab, ai, only_try, how):
    graded, ungraded = lab.finished_run(slug="graded"), lab.finished_run(slug="ungraded")
    ai.answers(says("cause", "passed"))
    grading.grade_run(lab.store, graded)
    before = lab.store.all("SELECT * FROM grades")
    ai.answers(says("cause", "failed"), EXPLAINS)
    for run in (graded, ungraded):
        damage(lab, run, how)
        with pytest.raises(ValueError, match=NO_LOG):
            grading.grade_run(lab.store, run)

    report = grading.regrade(lab.store, [graded, ungraded], None)

    assert report["graded"] == []
    assert [problem["run_id"] for problem in report["problems"]] == [graded, ungraded]
    assert all(NO_LOG in problem["reason"] for problem in report["problems"])
    assert lab.store.all("SELECT * FROM grades") == before
    assert (only_try(graded)["result"], only_try(ungraded)["result"]) == ("passed", "not_graded")
    assert ai.calls == [], "there is nothing to show the grader"


@pytest.mark.parametrize("how", LOST)
def test_a_failed_agent_without_its_log_is_not_graded(grading, lab, ai, how):
    run = lab.finished_run((USED, WROTE_REPORT), status="error", error="Timeout: the agent did not finish")
    ai.answers(EXPLAINS)
    damage(lab, run, how)

    with pytest.raises(ValueError, match=NO_LOG):
        grading.grade_run(lab.store, run)
    assert lab.store.all("SELECT * FROM grades") == []
    assert ai.calls == []


def test_an_agent_that_timed_out_is_graded_on_a_log_that_stops_early(grading, lab, ai, only_try):
    """The time ran out in the middle of a line. All grades pass, and still somebody has to say what went wrong."""
    run = lab.finished_run((USED, WROTE_REPORT), status="error", error="Timeout: the agent did not finish")
    log = lab.store.path("runs", run) / "raw.jsonl"
    *lines, answer, _ = log.read_text().splitlines(keepends=True)
    log.write_text("".join(lines) + answer[: len(answer) // 2])
    ai.answers(EXPLAINS)

    grading.grade_run(lab.store, run)

    assert lab.grades(run) == {"used": "passed", "report": "passed"}
    found = only_try(run)
    assert (found["result"], found["summary"]) == ("failed", SUMMARY)
    assert "Timeout" in ai.calls[0]["prompt"]


# --- grading again ------------------------------------------------------------------------


def test_grading_twice_leaves_one_current_set_and_keeps_the_old_one(grading, lab, ai, only_try):
    run = lab.finished_run()
    ai.answers(says("cause", "failed"), EXPLAINS)
    grading.grade_run(lab.store, run)
    ai.answers(says("cause", "passed"))
    grading.grade_run(lab.store, run)

    assert lab.grades(run) == {"used": "passed", "cause": "passed"}
    assert lab.grades(run, current=0) == {"used": "passed", "cause": "failed"}
    found = only_try(run)
    assert (found["result"], found["summary"]) == ("passed", None), "the old explanation is gone"


def test_grading_twice_at_the_same_time_leaves_one_current_set(grading, lab, ai):
    run = lab.finished_run()
    ai.answers(says("cause", "failed", sleep_s=0.5), {**EXPLAINS, "sleep_s": 0.2})
    problems = []

    def grade():
        try:
            grading.grade_run(lab.store, run)
        except Exception as error:
            problems.append(error)

    threads = [threading.Thread(target=grade) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert problems == []
    assert lab.grades(run) == {"used": "passed", "cause": "failed"}
    assert summary_of(lab, run)["result"] == SUMMARY["result"]


@pytest.mark.parametrize("graded_before", [True, False])
@pytest.mark.parametrize("trouble", ["a limit", "no usable answer", "a crash while storing"])
def test_trouble_halfway_changes_nothing(grading, lab, ai, only_try, trouble, graded_before):
    run = lab.finished_run(THREE)
    if graded_before:
        ai.answers(says("cause", "passed"), says("polite", "passed"))
        grading.grade_run(lab.store, run)
    before = lab.rows(run)
    assert len(before) == (3 if graded_before else 0)

    polite = says("polite", "failed")
    if trouble == "a crash while storing":
        lab.store.execute(
            "CREATE TRIGGER full BEFORE INSERT ON grades WHEN NEW.criterion_id = 'polite' "
            "BEGIN SELECT RAISE(ABORT, 'the disk is full'); END"
        )
    else:
        polite = {**asked_for("polite"), **(LIMITED if trouble == "a limit" else OUT_OF_ORDER)}
    ai.answers(says("cause", "failed"), polite, EXPLAINS)

    with pytest.raises(Exception) as raised:
        grading.grade_run(lab.store, run)

    assert lab.store.all("SELECT * FROM grades ORDER BY id") == before
    assert summary_of(lab, run) is None
    assert only_try(run)["result"] == ("passed" if graded_before else "not_graded"), "one failed criterion isn't enough"
    if trouble == "a limit":
        assert isinstance(raised.value, grader.RateLimited) and raised.value.resets_at == RESETS_AT
    elif trouble == "no usable answer":
        assert isinstance(raised.value, grader.GraderError)
        assert "out of order" in str(raised.value) and POLITE["text"] in str(raised.value), "which one, and why"
    else:
        assert "the disk is full" in str(raised.value)


def test_without_a_failure_summary_the_grades_stay_and_the_run_says_so(grading, lab, ai, only_try):
    run = lab.finished_run()
    ai.answers(says("cause", "failed"), EXPLAINS)
    grading.grade_run(lab.store, run)
    found = only_try(run)
    assert (found["summary"], found["summary_error"]) == (SUMMARY, None)

    ai.answers(says("cause", "failed", reason="Another reason."), {**ASKED_FOR_SUMMARY, **OUT_OF_ORDER})
    grading.grade_run(lab.store, run)

    assert [row["reason"] for row in lab.rows(run) if row["criterion_id"] == "cause"] == ["Another reason."]
    found = only_try(run)
    assert found["result"] == "failed"
    assert found["summary"] is None, "the old one explains other grades"
    assert "out of order" in found["summary_error"]
    assert "out of order" in summary_of(lab, run)["error"]


def test_a_limit_at_the_summary_waits_like_any_other(grading, lab, ai):
    run = lab.finished_run()
    ai.answers(says("cause", "failed"), {**ASKED_FOR_SUMMARY, **LIMITED, "times": 1}, EXPLAINS)

    with pytest.raises(grader.RateLimited):
        grading.grade_run(lab.store, run)
    grading.grade_run(lab.store, run)

    assert lab.grades(run) == {"used": "passed", "cause": "failed"}
    assert summary_of(lab, run)["result"] == SUMMARY["result"]


@pytest.fixture
def second_version(tmp_path, monkeypatch):
    """v2 asks another model. v1 stays the current version."""
    shipped = Path(grader.__file__).parent / "versions"
    copy = tmp_path / "versions"
    copy.mkdir()
    shutil.copytree(shipped / "v1", copy / "v1")
    (copy / "current").write_text("v1\n")
    monkeypatch.setenv("EVALCORE_GRADER_VERSIONS", str(copy))
    assert grader.new_version("v1", "Another model") == "v2"
    config = copy / "v2" / "config.json"
    config.write_text(json.dumps({**json.loads(config.read_text()), "model": "claude-second"}))
    return "v2"


def test_a_grader_version_can_be_chosen(grading, lab, ai, second_version):
    run = lab.finished_run()
    ai.answers(says("cause", "failed"), EXPLAINS)

    grading.grade_run(lab.store, run, second_version)
    assert [call["model"] for call in ai.calls] == ["claude-second"] * 2, "for the grade and for the summary"
    assert [row["grader_version"] for row in lab.rows(run)] == [None, "v2"]
    assert summary_of(lab, run)["grader_version"] == "v2"

    grading.grade_run(lab.store, run)
    assert [row["grader_version"] for row in lab.rows(run)] == [None, "v1"], "otherwise the current one"


# --- regrade ------------------------------------------------------------------------------


def test_regrade_asks_the_grader_and_never_starts_an_agent(grading, lab, ai, second_version):
    runs = [lab.finished_run(slug=slug) for slug in ("one", "two")]
    ai.answers(says("cause", "failed"), EXPLAINS)
    for run in runs:
        grading.grade_run(lab.store, run)
    columns = "id, status, error, started_at, duration_ms, cost_usd, final_text"
    before = lab.store.all(f"SELECT {columns} FROM runs ORDER BY rowid")
    ai.answers(says("cause", "passed"))

    report = grading.regrade(lab.store, runs, second_version)

    assert report == {"graded": runs, "problems": []}
    for run in runs:
        assert lab.grades(run) == {"used": "passed", "cause": "passed"}
        assert lab.grades(run, current=0) == {"used": "passed", "cause": "failed"}
        assert [row["grader_version"] for row in lab.rows(run)] == [None, "v2"]
    assert lab.store.all(f"SELECT {columns} FROM runs ORDER BY rowid") == before, "no new run, and none that changed"
    assert lab.sample.calls() == [], "no agent"
    assert len(ai.calls) == 2 and all("--plugin-dir" not in call["argv"] for call in ai.calls)


def test_regrade_lists_what_it_could_not_grade_and_goes_on(grading, lab, ai):
    stopped = lab.finished_run(slug="stopped", status="infra_error", error="No sandbox")
    by_hand, good = lab.hand_run("Reconcile Monday"), lab.finished_run(slug="good")
    ai.answers(says("cause", "passed"))

    report = grading.regrade(lab.store, [stopped, by_hand, good], None)

    assert report["graded"] == [good]
    assert [problem["run_id"] for problem in report["problems"]] == [stopped, by_hand]
    assert all(problem["reason"].strip() for problem in report["problems"])
    assert lab.grades(good) == {"used": "passed", "cause": "passed"}


def test_a_regrade_removes_the_old_grading_problem_but_not_the_agents_error(grading, lab, ai, only_try):
    timeout = "Timeout: the agent did not finish"
    run = lab.finished_run(status="error", error=f"{timeout}. Grading failed: Not logged in")
    ai.answers(says("cause", "passed"), EXPLAINS)

    assert grading.regrade(lab.store, [run], None)["graded"] == [run]

    assert lab.store.one("SELECT status, error FROM runs WHERE id = ?", (run,)) == {"status": "error", "error": timeout}
    assert only_try(run)["result"] == "failed"


def test_regrade_stops_asking_at_a_limit(grading, lab, ai):
    first, second, third = runs = [lab.finished_run(slug=slug) for slug in ("one", "two", "three")]
    ai.answers(says("cause", "failed"), EXPLAINS)
    for run in runs:
        grading.grade_run(lab.store, run)
    ai.answers(says("cause", "passed", times=1), LIMITED)

    report = grading.regrade(lab.store, runs, None)

    assert report["graded"] == [first]
    assert [problem["run_id"] for problem in report["problems"]] == [second, third]
    assert all("limit" in problem["reason"] for problem in report["problems"])
    assert len(ai.calls) == 2, "the third run isn't even tried"
    assert [lab.grades(run)["cause"] for run in runs] == ["passed", "failed", "failed"]


# --- review -------------------------------------------------------------------------------


def graded_run(grading, lab, ai, verdict):
    run = lab.finished_run()
    ai.answers(says("cause", verdict), EXPLAINS)
    grading.grade_run(lab.store, run)
    return run


@pytest.mark.parametrize("said, counts", [("passed", "failed"), ("failed", "passed")])
def test_a_wrong_grade_is_turned_around(grading, lab, ai, only_try, said, counts):
    run = graded_run(grading, lab, ai, said)
    assert only_try(run)["result"] == said

    grading.review(lab.store, lab.grade_id(run), right=False, why="I read the report.")

    found = only_try(run)
    assert found["result"] == counts
    [grade] = [grade for grade in found["grades"] if grade["criterion_id"] == "cause"]
    assert (grade["verdict"], grade["graded_as"]) == (counts, said)
    assert grade["review"] == {"human_verdict": counts, "why": "I read the report."}
    assert found["summary"] is None, "a pass needs no explanation, and nobody wrote one for the new failure"
    assert lab.grades(run)["cause"] == said, "what the grader said stays on record"


def test_a_review_that_agrees_changes_no_result(grading, lab, ai, only_try):
    run = graded_run(grading, lab, ai, "failed")
    before = only_try(run)

    grading.review(lab.store, lab.grade_id(run), right=True, why="")

    found = only_try(run)
    assert (found["result"], found["summary"]) == (before["result"], SUMMARY) == ("failed", SUMMARY)
    [review] = lab.store.all("SELECT * FROM reviews")
    assert (review["ai_verdict"], review["human_verdict"], review["agrees"]) == ("failed", "failed", 1)


@pytest.mark.parametrize("said_later", ["passed", "failed"])
def test_a_review_survives_a_regrade(grading, lab, ai, only_try, said_later):
    """The person said: this failed. That holds whatever the grader says later."""
    run = graded_run(grading, lab, ai, "passed")
    grading.review(lab.store, lab.grade_id(run), right=False, why="It names no cause.")
    ai.answers(says("cause", said_later), EXPLAINS)

    assert grading.regrade(lab.store, [run], None)["graded"] == [run]

    found = only_try(run)
    [grade] = [grade for grade in found["grades"] if grade["criterion_id"] == "cause"]
    assert (found["result"], grade["verdict"], grade["graded_as"]) == ("failed", "failed", said_later)
    assert grade["review"]["why"] == "It names no cause."


def test_a_review_is_about_the_grade_that_was_on_the_page(grading, lab, ai, only_try):
    """The page still showed the old grade: passed. "Wrong" then means failed, though the new grade says so too."""
    run = graded_run(grading, lab, ai, "passed")
    old = lab.grade_id(run)
    ai.answers(says("cause", "failed"), EXPLAINS)
    grading.grade_run(lab.store, run)

    grading.review(lab.store, old, right=False, why="It names no cause.")

    found = only_try(run)
    assert found["result"] == "failed"
    assert [grade["review"]["human_verdict"] for grade in found["grades"] if grade["review"]] == ["failed"]


def human_labels(lab, monkeypatch):
    """What scripts/score_grader.py takes from the database."""
    script = Path(__file__).parents[2] / "scripts" / "score_grader.py"
    spec = importlib.util.spec_from_file_location("score_grader", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "DATA", lab.store.dir)
    return module.human_labels()


def test_a_second_review_replaces_the_first(grading, lab, ai, only_try, monkeypatch):
    run = graded_run(grading, lab, ai, "passed")
    grade = lab.grade_id(run)
    grading.review(lab.store, grade, right=False, why="Too quick.")
    assert human_labels(lab, monkeypatch) == {(run, "cause", CAUSE["text"]): "failed"}

    grading.review(lab.store, grade, right=True, why="I looked again.")

    assert only_try(run)["result"] == "passed"
    [review] = lab.store.all("SELECT * FROM reviews")
    assert (review["human_verdict"], review["why"]) == ("passed", "I looked again.")
    assert human_labels(lab, monkeypatch) == {(run, "cause", CAUSE["text"]): "passed"}


def test_the_last_of_two_contradicting_reviews_counts(grading, lab, ai, only_try, results, monkeypatch):
    """Both versions passed it. The person first corrects v1, then agrees with the regrade, then thinks again."""
    run = graded_run(grading, lab, ai, "passed")
    first = lab.grade_id(run)
    grading.review(lab.store, first, right=False, why="It names no cause.")
    grading.grade_run(lab.store, run)
    second = lab.grade_id(run)

    grading.review(lab.store, second, right=True, why="It does, in the last line.")
    assert only_try(run)["result"] == "passed"
    assert human_labels(lab, monkeypatch) == {(run, "cause", CAUSE["text"]): "passed"}
    stats = results.grader_stats(lab.store)
    assert (stats["checked"], stats["agreed"]) == (2, 2), "the first grade turned out to be right as well"

    grading.review(lab.store, first, right=False, why="No, that is another fee.")
    assert only_try(run)["result"] == "failed"
    assert human_labels(lab, monkeypatch) == {(run, "cause", CAUSE["text"]): "failed"}
    stats = results.grader_stats(lab.store)
    assert (stats["checked"], stats["agreed"]) == (2, 0)


def test_the_grade_of_a_rule_can_be_reviewed_too(grading, lab, ai, only_try):
    run = lab.finished_run((USED, WROTE_REPORT), wrote=False)
    ai.answers(EXPLAINS)
    grading.grade_run(lab.store, run)
    assert only_try(run)["result"] == "failed"

    grading.review(lab.store, lab.grade_id(run, "report"), right=False, why="It is in the answer.")

    assert only_try(run)["result"] == "passed"


def test_a_summary_that_explains_only_what_the_person_took_back_is_hidden(grading, lab, ai, only_try):
    run = lab.finished_run(THREE)
    ai.answers(says("cause", "failed"), says("polite", "passed"), EXPLAINS)
    grading.grade_run(lab.store, run)
    assert only_try(run)["summary"] == SUMMARY

    grading.review(lab.store, lab.grade_id(run, "cause"), right=False, why="It is in the last line.")
    grading.review(lab.store, lab.grade_id(run, "polite"), right=False, why="It is rude.")

    found = only_try(run)
    assert (found["result"], found["summary"], found["summary_error"]) == ("failed", None, None)


def test_a_grade_that_does_not_exist_cannot_be_reviewed(grading, lab):
    with pytest.raises(ValueError):
        grading.review(lab.store, 12345, right=True, why="")
    assert lab.store.all("SELECT * FROM reviews") == []


# --- checking a hand run with a test ------------------------------------------------------

OWN_PROMPT = "Please reconcile the cash account for Monday.\n" + "Explain each break in plain words. " * 5 + "Thanks!"


def checked_with(lab, run_id):
    row = lab.store.one("SELECT * FROM runs WHERE id = ?", (run_id,))
    assert (row["kind"], row["case_id"], row["batch_id"]) == ("hand", None, None), "it stays a hand run"
    return row["checked_case_id"], row["checked_case_version"]


@pytest.mark.parametrize("approved", [True, False], ids=["approved", "draft"])
def test_a_hand_run_can_be_checked_with_a_test(grading, lab, ai, results, approved):
    run, case = lab.finished_hand_run(OWN_PROMPT), lab.case("november", approved=approved)
    lab.edit(case, expected="The fee is named.")
    assert checked_with(lab, run) == (None, None)
    ai.answers(says("cause", "failed"), EXPLAINS)

    grading.check_run(lab.store, run, case)

    assert lab.grades(run) == {"used": "passed", "cause": "failed"}
    assert [(row["stage"], row["grader_version"]) for row in lab.rows(run)] == [
        ("pull", None), ("trace", grader.current()),
    ]  # fmt: skip
    assert checked_with(lab, run) == (case, 2)
    found = results.run_result(lab.store, run)
    assert (found["result"], found["summary"]) == ("failed", SUMMARY)


def test_the_task_of_a_hand_run_is_what_the_person_asked(grading, lab, ai):
    """The test's own request would make the grader look for things that nobody asked for."""
    run, case = lab.finished_hand_run(OWN_PROMPT), lab.case("november", expected="The fee is named.")
    ai.answers(says("cause", "failed"), EXPLAINS)

    grading.check_run(lab.store, run, case)

    assert len(ai.calls) == 2, "the grade and the summary"
    for call in ai.calls:
        task = call["prompt"].split("<task>")[1].split("</task>")[0]
        assert task.strip() == OWN_PROMPT
        assert "Reconcile november." not in call["prompt"]
        assert "The fee is named." in call["prompt"]


def test_checking_again_leaves_one_current_set(grading, lab, ai, second_version):
    run, first, second = lab.finished_hand_run(OWN_PROMPT), lab.case("first"), lab.case("second", (USED, POLITE))
    ai.answers(says("cause", "failed"), EXPLAINS)
    grading.check_run(lab.store, run, first)
    ai.answers(says("polite", "passed"))

    grading.check_run(lab.store, run, second, second_version)

    assert lab.grades(run) == {"used": "passed", "polite": "passed"}
    assert lab.grades(run, current=0) == {"used": "passed", "cause": "failed"}
    assert [row["grader_version"] for row in lab.rows(run)] == [None, "v2"]
    assert summary_of(lab, run) is None
    assert checked_with(lab, run) == (second, 1)


@pytest.mark.parametrize("trouble, error", [(LIMITED, grader.RateLimited), (OUT_OF_ORDER, grader.GraderError)])
def test_trouble_halfway_leaves_the_earlier_check(grading, lab, ai, trouble, error):
    run, first, second = lab.finished_hand_run(OWN_PROMPT), lab.case("first"), lab.case("second", (USED, POLITE))
    ai.answers(says("cause", "failed"), EXPLAINS)
    grading.check_run(lab.store, run, first)
    grades, summary = lab.store.all("SELECT * FROM grades"), summary_of(lab, run)
    ai.answers(trouble)

    with pytest.raises(error):
        grading.check_run(lab.store, run, second)

    assert lab.store.all("SELECT * FROM grades") == grades
    assert summary_of(lab, run) == summary
    assert checked_with(lab, run) == (first, 1)


@pytest.mark.parametrize("what", ["a test of another folder", "a run of a test", "an unknown run", "an unknown test"])
def test_what_does_not_belong_together_is_not_checked(grading, lab, ai, tmp_path, what):
    run, case = lab.finished_hand_run(OWN_PROMPT), lab.case("november")
    if what == "a test of another folder":
        (tmp_path / "other").mkdir()
        (tmp_path / "other" / "SKILL.md").write_text("---\nname: other\ndescription: x\n---\n")
        lab.sample.register(tmp_path / "other", "other")
        case = lab.sample.add_case("foreign", folder_id="other")
    elif what == "a run of a test":
        run = lab.finished_run(slug="december")
    elif what == "an unknown run":
        run = "no-such-run"
    else:
        case = 12345
    ai.answers(says("cause", "passed"))

    with pytest.raises(ValueError):
        grading.check_run(lab.store, run, case)
    assert lab.store.all("SELECT * FROM grades") == []
    assert ai.calls == []


@pytest.mark.parametrize("how", [*LOST, "cut off"])
def test_a_hand_run_without_its_log_is_not_checked(grading, lab, ai, results, how):
    run, first, second = lab.finished_hand_run(OWN_PROMPT), lab.case("first"), lab.case("second", (USED, POLITE))
    ai.answers(says("cause", "passed"))
    grading.check_run(lab.store, run, first)
    before = lab.store.all("SELECT * FROM grades")
    damage(lab, run, how)
    ai.answers(says("polite", "failed"), EXPLAINS)

    with pytest.raises(ValueError, match=NO_LOG):
        grading.check_run(lab.store, run, second)

    assert lab.store.all("SELECT * FROM grades") == before
    assert checked_with(lab, run) == (first, 1)
    assert results.run_result(lab.store, run)["result"] == "passed"
    assert ai.calls == []


def test_a_slow_check_does_not_replace_one_that_was_started_later(grading, lab, ai):
    run, slow, quick = lab.finished_hand_run(OWN_PROMPT), lab.case("slow"), lab.case("quick", (USED, POLITE))
    ai.answers(says("cause", "failed", sleep_s=1.5), says("polite", "passed"), EXPLAINS)

    error = error_while_grading(
        ai,
        lambda: grading.check_run(lab.store, run, slow),
        lambda: grading.check_run(lab.store, run, quick),
    )

    assert isinstance(error, ValueError), error
    assert lab.grades(run) == {"used": "passed", "polite": "passed"}
    assert lab.grades(run, current=0) == {}
    assert checked_with(lab, run) == (quick, 1)
    assert summary_of(lab, run) is None


def test_a_test_that_is_deleted_during_the_check_leaves_nothing(grading, lab, ai):
    run, case = lab.finished_hand_run(OWN_PROMPT), lab.case("november")
    ai.answers(says("cause", "failed", sleep_s=0.7), EXPLAINS)

    error = error_while_grading(
        ai, lambda: grading.check_run(lab.store, run, case), lambda: cases.delete(lab.store, case)
    )

    assert isinstance(error, ValueError), f"{type(error).__name__}: {error}"
    assert "test" in str(error) and "FOREIGN KEY" not in str(error)
    assert lab.store.all("SELECT * FROM grades") == []
    assert summary_of(lab, run) is None
    assert checked_with(lab, run) == (None, None)


def test_a_review_holds_only_for_the_wording_that_the_person_saw(grading, lab, ai, results):
    """Two tests can have a criterion with the same id that asks for something else."""
    run, first = lab.finished_hand_run(OWN_PROMPT), lab.case("first")
    second = lab.case("second", (USED, {**CAUSE, "text": "Names the bank"}))
    ai.answers(says("cause", "passed"))

    def cause():
        [grade] = [one for one in results.run_result(lab.store, run)["grades"] if one["criterion_id"] == "cause"]
        return grade["graded_as"], grade["verdict"], (grade["review"] or {}).get("why")

    grading.check_run(lab.store, run, first)
    grading.review(lab.store, lab.grade_id(run), right=False, why="It names no fee.")
    assert cause() == ("passed", "failed", "It names no fee.")

    grading.check_run(lab.store, run, second)
    assert cause() == ("passed", "passed", None)
    assert lab.grade_id(run) in [entry["grade_id"] for entry in results.to_check(lab.store, 10)]

    grading.check_run(lab.store, run, first)
    assert cause() == ("passed", "failed", "It names no fee.")


def test_a_replaced_grade_of_a_hand_run_cannot_be_reviewed(grading, lab, ai):
    """It may come from another test, so nobody could say what the person's answer is about."""
    run, first, second = lab.finished_hand_run(OWN_PROMPT), lab.case("first"), lab.case("second", (USED, POLITE))
    ai.answers(says("cause", "passed"), says("polite", "passed"))
    grading.check_run(lab.store, run, first)
    old = lab.grade_id(run)
    grading.check_run(lab.store, run, second)

    with pytest.raises(ValueError):
        grading.review(lab.store, old, right=False, why="It names no fee.")
    assert lab.store.all("SELECT * FROM reviews") == []


# --- with the worker, a fake agent and the real grade_run ---------------------------------


class QuickClock:
    """Every pause of the worker takes a minute on this clock and a moment in real time."""

    def __init__(self):
        self.now = RESETS_AT - 3600

    def __call__(self):
        return self.now

    def sleep(self, _):
        self.now += 60
        time.sleep(0.01)


@pytest.fixture
def run_batch(grading, lab, ai, tmp_path):
    """Runs tests from the queue to their grades. The agent uses the skill and writes the report."""

    def run(*case_ids, tries=1):
        batch = jobs.start_batch(lab.store, "gl-reconciler", lab.version, list(case_ids), [MODEL], tries, "all")
        runner = ClaudeCodeRunner(claude_bin=str(FAKE_CLAUDE), runs_root=lab.sample.runs_root)
        clock = QuickClock()
        jobs.Worker(lab.store, runner, grading.grade_run, clock=clock, sleep=clock.sleep).run_until_idle()
        return batch

    recorded = make_run(tmp_path / "recorded", skill("gl:gl-recon"), final="The report is ready.", cost=0.46)
    lab.sample.script({"stream": str(recorded / "raw.jsonl"), "files": {"report.md": REPORT}})
    return run


def test_from_the_queue_to_the_results(lab, ai, results, run_batch):
    good, bad = lab.case("good"), lab.case("bad", (USED, POLITE))
    ai.answers(says("cause", "passed"), says("polite", "failed"), EXPLAINS)

    batch = run_batch(good, bad, tries=2)

    assert jobs.progress(lab.store, batch)["errors"] == []
    [summary] = results.batch_summary(lab.store, lab.version)
    assert (summary["model"], summary["passed"], summary["total"]) == (MODEL, 1, 2)
    assert [(test["slug"], test["passed"], test["counted"]) for test in summary["tests"]] == [
        ("bad", 0, 2),
        ("good", 2, 2),
    ]
    assert summary["cost_usd"] == pytest.approx(0.46), "of the agent, without the grading"
    tries = results.test_result(lab.store, lab.version, bad, MODEL)["tries"]
    assert [one["summary"] for one in tries] == [SUMMARY, SUMMARY]
    assert jobs.failed_cases(lab.store, lab.version, MODEL) == [bad]


def test_a_limit_while_grading_is_waited_for(lab, ai, results, run_batch):
    case = lab.case("november")
    ai.answers({**LIMITED, "times": 1}, says("cause", "passed"))

    batch = run_batch(case)

    assert jobs.progress(lab.store, batch)["errors"] == []
    assert results.test_result(lab.store, lab.version, case, MODEL)["result"] == "passed"
    assert len(lab.sample.calls()) == 1, "the agent isn't started again"
    assert len(ai.calls) == 2


@pytest.mark.parametrize(
    "status, text",
    [
        (401, "Not logged in. Please run /login"),
        (403, "API Error: 403 Your account does not have access"),
        (404, "There's an issue with the selected model (claude-sonnet-5-6). It may not exist."),
    ],
    ids=["no login", "account refused", "no such model"],
)
def test_a_grader_that_claude_refuses_never_fails_a_test(grading, lab, ai, results, run_batch, status, text):
    case = lab.case("november")
    refusal = {"type": "result", "subtype": "success", "is_error": True, "api_error_status": status, "result": text}
    ai.answers({"stream": ai.replays("refused.jsonl", refusal), "exit_code": 1})

    batch = run_batch(case)

    found = results.test_result(lab.store, lab.version, case, MODEL)
    assert (found["result"], found["passed"], found["counted"]) == ("not_run", 0, 0)
    assert text in found["reason"]
    [only] = found["tries"]
    assert only["result"] == "not_graded" and text in only["reason"]
    run = lab.run_of(batch, case)
    assert lab.grades(run) == {}

    ai.answers(says("cause", "passed"))
    assert grading.regrade(lab.store, [run], None) == {"graded": [run], "problems": []}
    assert results.test_result(lab.store, lab.version, case, MODEL)["result"] == "passed"
    assert jobs.progress(lab.store, batch)["errors"] == [], "the old problem is gone"
    assert jobs.failed_cases(lab.store, lab.version, MODEL) == []
    assert len(lab.sample.calls()) == 1


# --- a worker that is stopped while a grade is being made ---------------------------------


class NoAgent:
    """These runs have finished. A worker may ask to clean up after them, but not run them again."""

    def __init__(self):
        self.requests = []

    def run(self, request):
        self.requests.append(request.run_id)
        raise AssertionError("the agent was run again")

    def discard(self, run_id):
        pass


def is_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_stopping_a_worker_stops_its_graders_and_the_next_one_grades(grading, lab, ai):
    """More often than a grading may be lost: a stop that somebody asked for isn't a loss."""
    run_ids = [lab.finished_run(THREE, slug=slug) for slug in ("november", "december")]
    agent = NoAgent()

    def rows():
        return lab.store.all("SELECT status, owner, graded_at, gradings_lost, error FROM runs")

    for _ in range(4):
        ai.answers(says("polite", "passed", sleep_s=60), says("cause", "passed"), EXPLAINS)
        worker = jobs.Worker(lab.store, agent, grading.grade_run)
        worker.start()
        stopping = threading.Thread(target=worker.stop, daemon=True)
        try:
            wait_for(lambda: sum('"polite"' in call["prompt"] for call in ai.calls) == 2, "two graders are at work")
            before = ai.calls
            stopping.start()
            stopping.join(8)
            assert not stopping.is_alive(), "it waits for the grader"
            assert not [call["pid"] for call in before if is_alive(call["pid"])]
        finally:
            for call in ai.calls:  # so that a worker that waits comes to its end
                if stopping.is_alive() and is_alive(call["pid"]):
                    os.kill(call["pid"], signal.SIGKILL)
        assert len(ai.calls) == len(before), "the grader was asked again"
        assert [lab.rows(run_id) for run_id in run_ids] == [[], []]
        assert rows() == [{"status": "done", "owner": None, "graded_at": None, "gradings_lost": 0, "error": None}] * 2

    ai.answers(says("polite", "passed"), says("cause", "passed"), EXPLAINS)
    jobs.Worker(lab.store, agent, grading.grade_run).run_until_idle()

    for run_id in run_ids:
        assert lab.grades(run_id) == {"used": "passed", "cause": "passed", "polite": "passed"}
    assert all(row["graded_at"] and row["error"] is None for row in rows())
    assert agent.requests == []
