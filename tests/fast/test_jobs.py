"""The queue: what may start, how many at once, what happens after a failure, a limit, a cancel or a crash.

Scheduling is tested with `Scripted`, a second implementation of the `AgentRunner` protocol whose timing the
test controls. The tests at the end use the real runner with the fake `claude`.
"""

import json
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fake_programs import FAKE_CLAUDE, python_program
from sample_folder import MODEL, case_doc, load, wait_for

from evalcore import cases, claude_cli, folders
from evalcore.claude_cli import RateLimit
from evalcore.store import Store, now

OPUS = "claude-opus-5-6"
START = 1_797_900_000  # the clock's first reading, in seconds since 1970
SETTLE = 0.03  # real time for a worker to go from noting a wait to sleeping


@pytest.fixture
def jobs():
    return load("evalcore.jobs")


@pytest.fixture
def outcome(jobs):
    """Makes a RunOutcome; without changes, that of a good run."""
    module = load("evalcore.runner")

    def make(status="done", **changes):
        values = {
            "error": None, "duration_ms": 1200, "cost_usd": 0.02, "tokens_in": 300, "tokens_out": 40,
            "cli_version": "2.1.355", "final_text": "Reconciled.", "rate_limit": None, "login_required": False,
            **changes,
        }  # fmt: skip
        return module.RunOutcome(status=status, **values)

    return make


@pytest.fixture
def limited(outcome):
    def make(resets_at=None):
        return outcome(
            "infra_error", error="You've hit your session limit", final_text=None, cost_usd=0.0,
            rate_limit=RateLimit(resets_at, "five_hour"),
        )  # fmt: skip

    return make


@pytest.fixture
def broken(outcome):
    return outcome("infra_error", error="sandbox required but unavailable", final_text=None, cost_usd=None)


@pytest.fixture
def logged_out(outcome):
    return outcome(
        "infra_error", error="Not logged in. Start `claude` and log in.", final_text=None, login_required=True
    )


class ManualClock:
    """Time that passes only when the test says so.

    A short sleep is a poll: it takes a moment of real time. A long one lasts until the clock gets there.
    """

    def __init__(self):
        self.now = START
        self.changed = threading.Condition()
        self.closed = False

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        if seconds < 5:
            time.sleep(0.005)
            return
        with self.changed:
            until = self.now + seconds
            self.changed.wait_for(lambda: self.closed or self.now >= until)
        time.sleep(0.005)  # a closed clock must not turn a waiting loop into a busy one

    def advance(self, seconds):
        with self.changed:
            self.now += seconds
            self.changed.notify_all()

    def close(self):
        with self.changed:
            self.closed = True
            self.changed.notify_all()


@pytest.fixture
def clock():
    clock = ManualClock()
    yield clock
    clock.close()


class Scripted:
    """An AgentRunner that gives the next prepared outcome, or `default`.

    An outcome can be an exception to raise, or a function of the request.
    """

    def __init__(self, default, *outcomes, clock=None):
        self.default, self.outcomes, self.clock = default, list(outcomes), clock
        self.requests, self.times, self.active_at_start = [], [], []
        self.discarded = []
        self.on_discard = lambda: None
        self.active = 0
        self.lock = threading.Lock()

    def run(self, request):
        with self.lock:
            self.active += 1
            self.requests.append(request)
            self.times.append(self.clock() if self.clock else None)
            self.active_at_start.append(self.active)
            outcome = self.outcomes.pop(0) if self.outcomes else self.default
        try:
            if isinstance(outcome, Exception):
                raise outcome
            return outcome(request) if callable(outcome) else outcome
        finally:
            with self.lock:
                self.active -= 1

    def discard(self, run_id):
        self.on_discard()
        self.discarded.append(run_id)


class Grader:
    """Fails a run whose final text says "wrong", passes the others, and notes what it was given."""

    def __init__(self):
        self.graded = []
        self.rows = []
        self.attempts = []  # every call, also those that raise
        self.problems = []  # to raise, one per call

    def __call__(self, store, run_id):
        self.attempts.append(run_id)
        if self.problems:
            raise self.problems.pop(0)
        row = store.one("SELECT * FROM runs WHERE id = ?", (run_id,))
        self.graded.append(run_id)
        self.rows.append(row)
        add_grade(store, run_id, "failed" if "wrong" in (row["final_text"] or "wrong") else "passed")


def add_grade(store, run_id, verdict, is_current=1):
    store.execute(
        "INSERT INTO grades (run_id, criterion_id, kind, verdict, created_at, is_current) "
        "VALUES (?, 'used', 'rule', ?, ?, ?)",
        (run_id, verdict, now(), is_current),
    )


@pytest.fixture
def grader():
    return Grader()


@pytest.fixture
def start(jobs, sample):
    """Queues a batch. Without cases, for one new approved test."""

    def queue(case_ids=None, *, models=(MODEL,), tries=1, version_id=None, selection="all"):
        case_ids = case_ids or [sample.add_case("november")]
        version_id = version_id or sample.version()["id"]
        return jobs.start_batch(
            sample.store, "gl-reconciler", version_id, case_ids, list(models), tries, selection
        )

    return queue


@pytest.fixture
def new_worker(jobs, sample, grader, clock):
    """Makes workers on the manual clock and stops them at the end."""
    workers = []

    def make(runner, **options):
        options = {"grade": grader, "clock": clock, "sleep": clock.sleep, **options}
        worker = jobs.Worker(options.pop("store", sample.store), runner, **options)
        workers.append(worker)
        return worker

    yield make
    clock.close()
    for worker in workers:
        worker.stop()


@pytest.fixture
def drain(jobs, sample, clock):
    """Runs a worker until it is idle, and moves the clock on whenever a batch waits for a limit."""

    def run(*workers, seconds=20):
        problems = []

        def work(worker):
            try:
                worker.run_until_idle()
            except BaseException as error:
                problems.append(error)

        threads = [threading.Thread(target=work, args=(worker,), daemon=True) for worker in workers]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + seconds
        while any(thread.is_alive() for thread in threads):
            assert time.monotonic() < deadline, f"the worker did not become idle: {all_runs(sample)}"
            for batch in sample.store.all("SELECT id FROM batches"):
                until = jobs.progress(sample.store, batch["id"])["waiting_until"]
                if until and until >= clock():
                    time.sleep(SETTLE)
                    clock.advance(until - clock() + 1)
            time.sleep(0.005)
        if problems:
            raise problems[0]

    return run


def all_runs(sample, batch_id=None):
    """Every attempt, oldest first."""
    return sample.store.all(
        "SELECT * FROM runs WHERE batch_id = coalesce(?, batch_id) ORDER BY rowid", (batch_id,)
    )


def statuses(sample, batch_id=None):
    return [run["status"] for run in all_runs(sample, batch_id)]


def batch_row(sample, batch_id):
    return sample.store.one("SELECT * FROM batches WHERE id = ?", (batch_id,))


# --- starting a batch ---------------------------------------------------------------------


def test_a_batch_queues_one_run_per_test_model_and_try(jobs, sample, start):
    ids = [sample.add_case("one"), sample.add_case("two")]
    batch = start(ids, models=[MODEL, OPUS], tries=3, selection="failed")

    queued = all_runs(sample, batch)
    expected = {(case, model, number) for case in ids for model in (MODEL, OPUS) for number in (1, 2, 3)}
    assert {(run["case_id"], run["model"], run["try_no"]) for run in queued} == expected
    assert len(queued) == 12
    assert {(run["kind"], run["status"], run["folder_id"]) for run in queued} == {("test", "queued", "gl-reconciler")}
    row = batch_row(sample, batch)
    assert (json.loads(row["models_json"]), row["tries"], row["selection"]) == ([MODEL, OPUS], 3, "failed")
    progress = jobs.progress(sample.store, batch)
    assert (progress["total"], progress["queued"], progress["running"], progress["done"]) == (12, 12, 0, 0)


@pytest.mark.parametrize("state", ["draft", "retired", "changed on disk"])
def test_only_approved_tests_can_run(sample, start, tmp_path, state):
    good = sample.add_case("good")
    bad = sample.add_case("bad", approved=state != "draft")
    if state == "retired":
        sample.store.execute("UPDATE cases SET status = 'retired' WHERE id = ?", (bad,))
    if state == "changed on disk":
        changed = tmp_path / "cases" / "bad" / "case.yaml"
        changed.parent.mkdir(parents=True)
        changed.write_text(cases.export_yaml(case_doc("bad", title="Something else")))
        cases.import_dir(sample.store, "gl-reconciler", tmp_path / "cases", tmp_path)

    with pytest.raises(ValueError, match="bad"):
        start([good, bad])
    assert all_runs(sample) == [], "nothing may be queued for the good test either"
    assert sample.store.all("SELECT * FROM batches") == []


def test_a_test_or_version_of_another_folder_is_refused(sample, start, tmp_path):
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "SKILL.md").write_text("---\nname: other\ndescription: x\n---\n")
    sample.register(tmp_path / "other", "other")
    own, foreign = sample.add_case("own"), sample.add_case("foreign", folder_id="other")

    with pytest.raises(ValueError):
        start([foreign])
    with pytest.raises(ValueError):
        start([own], version_id=sample.version("other")["id"])
    assert all_runs(sample) == []


def test_a_test_whose_template_is_missing_is_refused(sample, start):
    lost = sample.add_case("lost-files", workspace="old-shop")

    with pytest.raises(ValueError, match="lost-files.*old-shop|old-shop.*lost-files"):
        start([sample.add_case("good"), lost])
    assert all_runs(sample) == [] == sample.store.all("SELECT * FROM batches")


@pytest.mark.parametrize("wrong", [{"tries": 0}, {"tries": -1}, {"models": []}, {"case_ids": []}])
def test_nothing_to_run_is_refused(jobs, sample, wrong):
    options = {"case_ids": [sample.add_case("november")], "models": [MODEL], "tries": 1, **wrong}
    version = sample.version()["id"]

    with pytest.raises(ValueError):
        jobs.start_batch(sample.store, "gl-reconciler", version, selection="all", **options)
    with pytest.raises(ValueError):
        jobs.estimate(sample.store, "gl-reconciler", version, **options)
    assert sample.store.all("SELECT * FROM batches") == []


# --- what a run is given and what is stored -----------------------------------------------


def test_the_approved_version_is_what_runs_even_if_the_test_is_edited_later(sample, start, new_worker, drain, outcome):
    case = sample.add_case("november", title="First")
    edited = cases.save(sample.store, "gl-reconciler", case_doc("november", title="Second"), source="hand", case_id=case)
    assert (edited["version"], edited["status"]) == (2, "approved"), "a direct edit keeps the approval"
    start([case])
    cases.save(sample.store, "gl-reconciler", case_doc("november", title="Third"), source="hand", case_id=case)
    runner = Scripted(outcome())
    drain(new_worker(runner))

    assert runner.requests[0].case_doc["title"] == "Second"
    assert [run["case_version"] for run in all_runs(sample)] == [2]


def test_the_runner_gets_the_run_the_folder_the_chosen_version_and_the_input_files(
    sample, start, new_worker, drain, outcome
):
    first = sample.version()
    (sample.source / "assets" / "policy.txt").write_text("Tolerance: 5\n")
    folders.scan(sample.store, "gl-reconciler")
    assert sample.version()["id"] != first["id"]
    entry = {"path": "in/statement.txt", **cases.add_file(sample.store, "statement.txt", b"4321.17")}
    policy = {"path": "in/policy.txt", "from": "folder:assets/policy.txt"}
    start([sample.add_case("november", files=[entry, policy])], version_id=first["id"])
    runner = Scripted(outcome())
    drain(new_worker(runner))

    [request], [run] = runner.requests, all_runs(sample)
    assert (request.run_id, request.model) == (run["id"], MODEL)
    assert Path(request.dest) == sample.store.path("runs", run["id"])
    assert request.folder["id"] == "gl-reconciler" and "internal-gl" in request.folder["config"]["tools"]
    assert Path(request.version_dir) == sample.store.path("versions", first["hash"])
    contents = {path: Path(source).read_text() for path, source in request.files.items()}
    assert contents == {"in/statement.txt": "4321.17", "in/policy.txt": "Tolerance: 0.50\n"}


def test_the_outcome_is_stored_before_the_run_is_graded(jobs, sample, start, new_worker, drain, grader, outcome):
    batch = start()
    drain(new_worker(Scripted(outcome())))

    [run] = all_runs(sample)
    stored = {
        "status": "done", "error": None, "duration_ms": 1200, "cost_usd": 0.02, "tokens_in": 300, "tokens_out": 40,
        "cli_version": "2.1.355", "final_text": "Reconciled.",
    }  # fmt: skip
    assert {field: run[field] for field in stored} == stored
    assert run["started_at"]
    assert grader.graded == [run["id"]]
    assert {field: grader.rows[0][field] for field in stored} == stored
    assert jobs.progress(sample.store, batch) == {
        "status": "done", "total": 1, "done": 1, "running": 0, "queued": 0, "waiting_until": None, "errors": [],
    }  # fmt: skip
    assert batch_row(sample, batch)["finished_at"]


# --- how many at once ---------------------------------------------------------------------


def test_two_run_at_once_and_never_more(jobs, sample, start, new_worker, drain, outcome):
    together = threading.Barrier(2, timeout=10)  # breaks when the runs come one by one

    def meet(request):
        together.wait()
        time.sleep(0.02)
        return outcome()

    batch = start(tries=6)
    runner = Scripted(meet)
    drain(new_worker(runner))

    assert max(runner.active_at_start) == 2
    assert statuses(sample, batch) == ["done"] * 6


def test_progress_counts_the_runs_while_they_go(jobs, sample, start, new_worker, outcome):
    release = threading.Event()

    def held(request):
        release.wait(10)
        return outcome()

    batch = start(tries=5)
    runner = Scripted(held)
    other_page = Store(sample.store.dir)  # what is shown comes from the database, not the worker
    try:
        new_worker(runner).start()
        wait_for(lambda: len(runner.requests) == 2, "two runs started")
        time.sleep(0.05)
        progress = jobs.progress(other_page, batch)
        assert {key: progress[key] for key in ("status", "total", "done", "running", "queued")} == {
            "status": "running", "total": 5, "done": 0, "running": 2, "queued": 3,
        }  # fmt: skip
    finally:
        release.set()
    wait_for(lambda: jobs.progress(other_page, batch)["status"] == "done", "the batch is done")
    assert jobs.progress(other_page, batch)["done"] == 5


def test_two_workers_on_one_database_never_run_the_same_run(jobs, sample, start, new_worker, drain, grader, outcome):
    batch = start(tries=40)
    first, second = Scripted(outcome()), Scripted(outcome())
    drain(
        new_worker(first, concurrency=3),
        new_worker(second, concurrency=3, store=Store(sample.store.dir)),
    )

    ran = [request.run_id for request in first.requests + second.requests]
    assert len(ran) == len(set(ran)) == 40
    assert sorted(grader.graded) == sorted(ran)
    assert statuses(sample, batch) == ["done"] * 40


def test_stopping_a_worker_loses_no_run(jobs, sample, start, new_worker, drain, outcome):
    release = threading.Event()

    def held(request):
        release.wait(10)
        return outcome()

    batch = start(tries=3)
    first, second = Scripted(held), Scripted(outcome())
    worker = new_worker(first, concurrency=1)
    worker.start()
    wait_for(lambda: first.requests, "the first run started")
    stopping = threading.Thread(target=worker.stop)
    stopping.start()
    time.sleep(0.05)
    release.set()
    stopping.join(10)
    assert not stopping.is_alive()
    started = len(first.requests)
    assert started < 3, "a stopping worker must not start the rest"
    drain(new_worker(second))

    assert jobs.progress(sample.store, batch)["done"] == 3
    assert "running" not in statuses(sample) and "queued" not in statuses(sample)
    assert len(first.requests) == started


class HeldUntilDiscarded(Scripted):
    """Its runs go on until someone discards them, like an agent that is killed. Then `last` is called."""

    def __init__(self, stopped, last=lambda: None):
        self.released = threading.Event()

        def held(request):
            self.released.wait(10)
            last()
            return stopped

        super().__init__(held)
        self.on_discard = self.released.set


def test_stopping_normally_does_not_count_as_an_attempt(jobs, sample, start, new_worker, drain, grader, outcome):
    batch = start()
    for _ in range(4):
        runner = HeldUntilDiscarded(outcome("infra_error", error="Stopped", final_text=None))
        worker = new_worker(runner)
        worker.start()
        wait_for(lambda runner=runner: runner.requests, "the run started")
        worker.stop()
    last = Scripted(outcome())
    drain(new_worker(last))

    assert statuses(sample, batch) == ["infra_error"] * 4 + ["done"]
    assert len(last.requests) == len(grader.graded) == 1
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["done"], progress["errors"]) == ("done", 1, [])


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_result_lost_to_a_busy_database_while_stopping_is_made_up_for(
    jobs, sample, start, new_worker, grader, clock, outcome
):
    """The process is alive, but the worker that owned the run has ended."""
    sample.store.execute("PRAGMA busy_timeout = 20")
    other = sqlite3.connect(sample.store.dir / "evalcore.db", isolation_level=None, check_same_thread=False)
    batch = start()
    first = HeldUntilDiscarded(outcome(), last=lambda: other.execute("BEGIN IMMEDIATE"))
    try:
        worker = new_worker(first)
        worker.start()
        wait_for(lambda: first.requests, "the run started")
        worker.stop()
        other.execute("ROLLBACK")
    finally:
        other.close()
    assert statuses(sample, batch) == ["running"], "the result should have been lost"

    second = Scripted(outcome())
    new_worker(second).start()

    def settled():
        clock.advance(60)  # to the next check for lost runs
        return jobs.progress(sample.store, batch)["status"] == "done"

    wait_for(settled, "the new worker takes the run back")
    assert statuses(sample, batch) == ["infra_error", "done"]
    assert len(second.requests) == len(grader.graded) == 1


def test_a_run_of_another_worker_in_this_process_is_left_alone(sample, start, new_worker, drain, clock, outcome):
    start(tries=2)
    first, second = HeldUntilDiscarded(outcome()), Scripted(outcome())
    new_worker(first, concurrency=1).start()
    wait_for(lambda: first.requests, "the run started")
    worker = new_worker(second)
    for _ in range(2):  # at its start, and at a later check
        drain(worker)
        clock.advance(60)

    assert second.discarded == [] and len(second.requests) == 1
    assert sorted(statuses(sample)) == ["done", "running"]


# --- failures -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "problems, attempts, graded, shown",
    [
        (["agent error"], ["error"], 1, None),
        (["infra", None], ["infra_error", "done"], 1, None),
        (["raises", None], ["infra_error", "done"], 1, None),
        (["infra", "agent error"], ["infra_error", "error"], 1, None),
        (["infra", "infra"], ["infra_error", "infra_error"], 0, "sandbox required"),
        (["raises", "raises"], ["infra_error", "infra_error"], 0, "disk is full"),
    ],
    ids=lambda value: "+".join(map(str, value)) if isinstance(value, list) else "",
)
def test_a_failure_ends_with_the_right_status_and_the_next_test_still_runs(
    jobs, sample, start, new_worker, drain, grader, outcome, broken, problems, attempts, graded, shown
):
    """Only an infrastructure error is tried again, once and under a new id, and it is never graded."""
    known = {
        None: outcome(), "infra": broken, "raises": OSError("disk is full"),
        "agent error": outcome("error", error="No answer within 900 s", final_text=None),
    }  # fmt: skip
    outcomes = [known[problem] for problem in problems]
    bad, good = sample.add_case("bad"), sample.add_case("good")

    def answer(request):
        if request.case_doc["id"] == "good":
            return outcome()
        result = outcomes.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    batch = start([bad, good])
    runner = Scripted(answer)
    drain(new_worker(runner, concurrency=1))

    of_bad = [run for run in all_runs(sample, batch) if run["case_id"] == bad]
    assert [run["status"] for run in of_bad] == attempts
    assert [run["status"] for run in all_runs(sample, batch) if run["case_id"] == good] == ["done"]
    ids = [request.run_id for request in runner.requests]
    assert len(set(ids)) == len(ids) == len(attempts) + 1, "every attempt needs its own id"
    assert {(run["try_no"], run["case_version"], run["model"]) for run in of_bad} == {(1, 1, MODEL)}

    assert sum(run["id"] in grader.graded for run in of_bad) == graded
    assert not [run for run in of_bad if run["status"] == "infra_error" and run["id"] in grader.graded]
    for run, problem in zip(of_bad, problems, strict=True):
        reason = {"infra": "sandbox required", "raises": "disk is full", "agent error": "900 s", None: None}[problem]
        assert run["error"] is None if reason is None else reason in run["error"]

    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["total"], progress["done"]) == ("done", 2, 2)
    if shown:
        [error] = progress["errors"]
        assert shown in error
    else:
        assert progress["errors"] == []


def test_a_grader_that_crashes_does_not_lose_the_run_or_stop_the_worker(
    jobs, sample, start, new_worker, drain, grader, outcome
):
    bad, good = sample.add_case("bad"), sample.add_case("good")
    batch = start([bad, good])

    def grade(store, run_id):
        if store.one("SELECT case_id FROM runs WHERE id = ?", (run_id,))["case_id"] == bad:
            raise RuntimeError("the grader gave no valid answer")
        grader(store, run_id)

    runner = Scripted(outcome())
    drain(new_worker(runner, concurrency=1, grade=grade))

    ungraded, graded = all_runs(sample, batch)
    assert (ungraded["status"], ungraded["final_text"]) == ("done", "Reconciled."), "the agent did its work"
    assert "the grader gave no valid answer" in ungraded["error"]
    assert grader.graded == [graded["id"]]
    assert len(runner.requests) == 2, "the agent must not run again"
    progress = jobs.progress(sample.store, batch)
    assert progress["status"] == "done"
    [error] = progress["errors"]
    assert "the grader gave no valid answer" in error


HALF_AN_EMOJI = "\ud83d"  # models can emit one; it isn't valid text, so SQLite refuses it


@pytest.fixture
def quiet():
    """A log or warning with half an emoji in it would crash pytest-xdist, which sends them as UTF-8."""
    logging.disable()
    yield
    logging.disable(logging.NOTSET)


@pytest.mark.usefixtures("quiet")
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("place", ["final text", "error", "grading problem"])
def test_text_that_sqlite_refuses_is_stored_in_a_clean_form(
    jobs, sample, start, new_worker, drain, grader, outcome, place
):
    text = f"before {HALF_AN_EMOJI} after"
    result = {
        "final text": outcome(final_text=text), "error": outcome("error", error=text), "grading problem": outcome(),
    }[place]  # fmt: skip
    if place == "grading problem":
        grader.problems = [RuntimeError(text)]
    batch = start()
    runner = Scripted(result)
    drain(new_worker(runner), seconds=5)

    assert (len(runner.requests), len(grader.attempts)) == (1, 1)
    [run] = all_runs(sample, batch)
    assert run["status"] == ("error" if place == "error" else "done")
    stored = run["final_text"] if place == "final text" else run["error"]
    assert "before " in stored and " after" in stored
    assert jobs.progress(sample.store, batch)["status"] == "done"


@pytest.mark.usefixtures("quiet")
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_reason_that_sqlite_refuses_still_stops_the_batch(sample, start, new_worker, drain, outcome):
    text = f"Not logged in {HALF_AN_EMOJI}. Start `claude` and log in."
    batch = start(tries=3)
    runner = Scripted(outcome("infra_error", error=text, login_required=True))
    drain(new_worker(runner, concurrency=1), seconds=5)

    assert len(runner.requests) == 1
    assert statuses(sample, batch) == ["infra_error"] * 3
    assert "log in" in batch_row(sample, batch)["error"]


@pytest.mark.parametrize("kind", ["a number too large", "no outcome", "a list as cost", "a list as tokens"])
@pytest.mark.parametrize("times", [1, 2])
def test_a_result_that_cannot_be_recorded_uses_the_retry(
    jobs, sample, start, new_worker, drain, grader, outcome, kind, times
):
    def unstorable(request):
        return {
            "a number too large": outcome(tokens_in=2**70), "no outcome": None,
            "a list as cost": outcome(cost_usd=[0.02]), "a list as tokens": outcome(tokens_out=[40]),
        }[kind]  # fmt: skip

    batch = start()
    runner = Scripted(outcome(), *[unstorable] * times)
    drain(new_worker(runner), seconds=5)

    last = "done" if times == 1 else "infra_error"
    assert statuses(sample, batch) == ["infra_error", last]
    assert len(runner.requests) == 2
    assert all_runs(sample, batch)[0]["error"]
    assert len(grader.graded) == (last == "done")
    assert jobs.progress(sample.store, batch)["status"] == "done"


def test_a_result_is_stored_once_a_busy_database_is_free_again(
    jobs, sample, start, new_worker, grader, outcome
):
    """That passes by itself, so the run isn't given up and the agent isn't started again."""
    sample.store.execute("PRAGMA busy_timeout = 20")  # else SQLite itself waits for longer than the test
    other = sqlite3.connect(sample.store.dir / "evalcore.db", isolation_level=None, check_same_thread=False)
    returned = threading.Event()

    def while_another_program_writes(request):
        other.execute("BEGIN IMMEDIATE")
        returned.set()
        return outcome()

    batch = start()
    runner = Scripted(while_another_program_writes)
    try:
        new_worker(runner).start()
        assert returned.wait(10)
        time.sleep(0.3)
        assert statuses(sample, batch) == ["running"], "the database was busy all this time"
        other.execute("ROLLBACK")
        wait_for(lambda: jobs.progress(sample.store, batch)["status"] == "done", "the batch is done")
    finally:
        other.close()

    assert statuses(sample, batch) == ["done"]
    assert len(runner.requests) == len(grader.graded) == 1


def test_grading_that_ends_its_thread_is_given_up_after_three_times(
    jobs, sample, start, new_worker, grader, clock, outcome
):
    batch = start()
    grader.problems = [SystemExit() for _ in range(20)]
    runner = Scripted(outcome())
    new_worker(runner).start()

    def settled():
        clock.advance(60)  # the worker looks for lost runs only now and then
        return jobs.progress(sample.store, batch)["status"] == "done" or len(grader.attempts) > 4

    wait_for(settled, "the worker gives up")
    assert (len(grader.attempts), len(runner.requests)) == (3, 1)
    [run] = all_runs(sample, batch)
    assert (run["status"], run["final_text"]) == ("done", "Reconciled."), "the agent did its work"
    assert "could not be graded" in run["error"]
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["done"]) == ("done", 1)
    [error] = progress["errors"]
    assert "could not be graded" in error


def test_a_run_that_the_worker_itself_loses_uses_the_retry(jobs, sample, start, new_worker, grader, clock, outcome):
    """Whatever ends its thread, the agent isn't started again and again."""

    def ends_the_thread(request):
        raise SystemExit

    batch = start()
    runner = Scripted(ends_the_thread)
    new_worker(runner).start()

    def settled():
        clock.advance(60)  # the worker looks for lost runs only now and then
        return jobs.progress(sample.store, batch)["status"] == "done" or len(runner.requests) > 3

    wait_for(settled, "the worker gives up")
    assert len(runner.requests) == 2
    assert statuses(sample, batch) == ["infra_error", "infra_error"]
    assert grader.attempts == []


def test_a_damaged_input_file_is_an_infrastructure_error(jobs, sample, start, new_worker, drain, grader, outcome):
    entry = {"path": "statement.txt", **cases.add_file(sample.store, "statement.txt", b"4321.17")}
    bad, good = sample.add_case("bad", files=[entry]), sample.add_case("good")
    batch = start([bad, good])
    sample.store.path("case_files", entry["sha256"]).write_bytes(b"something else")
    runner = Scripted(outcome())
    drain(new_worker(runner, concurrency=1))

    of_bad = [run for run in all_runs(sample, batch) if run["case_id"] == bad]
    assert {run["status"] for run in of_bad} == {"infra_error"}
    assert "statement.txt" in of_bad[-1]["error"]
    assert [request.case_doc["id"] for request in runner.requests] == ["good"]
    assert len(grader.graded) == 1


# --- rate limits --------------------------------------------------------------------------


def waiting_until(jobs, sample, clock, batch):
    """The end of the wait that is going on now."""

    def current():
        progress = jobs.progress(sample.store, batch)
        return progress["status"] == "waiting" and progress["waiting_until"] > clock() and progress

    until = wait_for(current, "the batch waits for the limit")["waiting_until"]
    time.sleep(SETTLE)
    return until


def test_a_limited_run_is_tried_again_when_the_limit_resets(jobs, sample, start, new_worker, clock, limited, outcome):
    batch = start()
    runner = Scripted(outcome(), limited(START + 7200), clock=clock)
    new_worker(runner).start()

    assert waiting_until(jobs, sample, clock, batch) == pytest.approx(START + 7200, abs=1)
    progress = jobs.progress(sample.store, batch)
    assert (progress["total"], progress["done"], progress["queued"], progress["running"]) == (1, 0, 1, 0)
    clock.advance(7190)
    time.sleep(0.05)
    assert len(runner.requests) == 1, "too early"
    clock.advance(11)
    wait_for(lambda: jobs.progress(sample.store, batch)["status"] == "done", "the batch is done")

    first, second = all_runs(sample, batch)
    assert (first["status"], second["status"]) == ("infra_error", "done")
    assert "limit" in first["error"]
    assert first["id"] != second["id"] and first["try_no"] == second["try_no"]
    progress = jobs.progress(sample.store, batch)
    assert (progress["total"], progress["waiting_until"], progress["errors"]) == (1, None, [])


def test_without_a_reset_time_the_waits_double_up_to_15_minutes(
    jobs, sample, start, new_worker, clock, limited, outcome
):
    batch = start()
    runner = Scripted(outcome(), *[limited() for _ in range(6)], clock=clock)
    new_worker(runner).start()
    waits = []
    for _ in range(6):
        until = waiting_until(jobs, sample, clock, batch)
        waits.append(round(until - clock()))
        clock.advance(until - clock() + 1)
    wait_for(lambda: jobs.progress(sample.store, batch)["status"] == "done", "the batch is done")

    assert waits == [60, 120, 240, 480, 900, 900]
    gaps = [later - earlier for earlier, later in zip(runner.times, runner.times[1:], strict=False)]
    assert gaps == [wait + 1 for wait in waits]


def test_a_reset_time_in_the_past_does_not_mean_try_at_once(
    jobs, sample, start, new_worker, clock, limited, outcome
):
    batch = start()
    new_worker(Scripted(outcome(), limited(START - 5), clock=clock)).start()

    assert waiting_until(jobs, sample, clock, batch) == pytest.approx(START + 60, abs=1)


def test_every_batch_waits_for_the_limit(jobs, sample, start, new_worker, clock, limited, outcome):
    case = sample.add_case("november")
    batches = [start([case]), start([case], models=[OPUS])]
    runner = Scripted(outcome(), limited(START + 600), clock=clock)
    new_worker(runner, concurrency=1).start()
    hit = wait_for(
        lambda: [batch for batch in batches if jobs.progress(sample.store, batch)["status"] == "waiting"],
        "a batch waits",
    )
    clock.advance(590)
    time.sleep(0.05)
    assert len(hit) >= 1 and len(runner.requests) == 1, "the other batch must wait too"
    clock.advance(11)

    for batch in batches:
        wait_for(lambda batch=batch: jobs.progress(sample.store, batch)["status"] == "done", "the batch is done")
    assert all(at >= START + 600 for at in runner.times[1:])


def test_after_a_limit_the_rest_of_the_batch_runs_one_at_a_time(
    jobs, sample, start, new_worker, drain, clock, limited, outcome
):
    together = threading.Barrier(2, timeout=10)

    def meet(result, then=lambda: None):
        def answer(request):
            together.wait()
            then()
            return result

        return answer

    def until_the_limit_is_known():
        """Otherwise the free place could rightly be filled just before the limit is."""
        wait_for(lambda: jobs.progress(sample.store, batch)["waiting_until"], "the limit is noted")

    def slow(request):
        time.sleep(0.03)
        return outcome()

    case = sample.add_case("november")
    batch = start([case], tries=6)
    runner = Scripted(slow, meet(limited()), meet(outcome(), until_the_limit_is_known), clock=clock)
    worker = new_worker(runner)
    drain(worker)

    assert jobs.progress(sample.store, batch)["done"] == 6
    assert sorted(statuses(sample, batch)) == ["done"] * 6 + ["infra_error"]
    assert runner.active_at_start[2:] == [1] * 5

    start([case], tries=2)  # a new batch is back to two at once, or the barrier breaks
    runner.outcomes = [meet(outcome()), meet(outcome())]
    drain(worker)
    assert statuses(sample).count("infra_error") == 1


@pytest.mark.parametrize(
    "sequence, last",
    [("limit limit infra ok", "done"), ("infra limit ok", "done"), ("infra limit infra", "infra_error")],
)
def test_a_limit_does_not_use_up_the_retry(
    jobs, sample, start, new_worker, drain, grader, clock, limited, outcome, broken, sequence, last
):
    known = {"limit": limited(), "infra": broken, "ok": outcome()}
    outcomes = [known[name] for name in sequence.split()]
    batch = start()
    runner = Scripted(outcome(), *outcomes, clock=clock)
    drain(new_worker(runner))

    assert statuses(sample, batch) == ["infra_error"] * (len(outcomes) - 1) + [last]
    assert len(runner.requests) == len(outcomes)
    assert len(grader.graded) == (last == "done")
    assert jobs.progress(sample.store, batch)["total"] == 1


def test_a_batch_that_waits_can_be_cancelled(jobs, sample, start, new_worker, clock, limited, outcome):
    batch = start(tries=3)
    runner = Scripted(outcome(), limited(), clock=clock)
    worker = new_worker(runner, concurrency=1)
    worker.start()
    waiting_until(jobs, sample, clock, batch)
    worker.cancel(batch)
    clock.advance(2000)
    time.sleep(0.05)

    assert len(runner.requests) == 1
    assert set(statuses(sample, batch)) == {"infra_error"}
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["queued"], progress["waiting_until"]) == ("cancelled", 0, None)


def test_a_limit_reported_with_a_good_run_does_not_make_anything_wait(
    jobs, sample, start, new_worker, drain, grader, clock, outcome
):
    batch = start(tries=2)
    runner = Scripted(outcome(rate_limit=RateLimit(START + 600, "five_hour")), clock=clock)
    drain(new_worker(runner))

    assert statuses(sample, batch) == ["done", "done"]
    assert len(grader.graded) == 2
    assert runner.times == [START, START]


# --- rate limits while grading ------------------------------------------------------------


def test_a_limit_while_grading_repeats_the_grading_and_not_the_agent(
    jobs, sample, start, new_worker, grader, clock, outcome
):
    batch = start(tries=2)
    grader.problems = [claude_cli.RateLimited(resets_at=START + 600)]
    runner = Scripted(outcome(), clock=clock)
    new_worker(runner, concurrency=1).start()

    assert waiting_until(jobs, sample, clock, batch) == pytest.approx(START + 600, abs=1)
    first = runner.requests[0].run_id
    row = sample.store.one("SELECT * FROM runs WHERE id = ?", (first,))
    assert (row["status"], row["error"], row["final_text"]) == ("done", None, "Reconciled.")
    assert jobs.progress(sample.store, batch)["done"] == 0, "an ungraded run isn't finished"
    clock.advance(590)
    time.sleep(0.05)
    assert (len(runner.requests), grader.attempts) == (1, [first]), "agents and grading must both wait"
    clock.advance(11)
    wait_for(lambda: jobs.progress(sample.store, batch)["status"] == "done", "the batch is done")

    assert statuses(sample, batch) == ["done", "done"]
    second = runner.requests[1].run_id
    assert len(runner.requests) == 2
    assert sorted(grader.attempts) == sorted([first, first, second])
    assert sorted(grader.graded) == sorted([first, second])
    progress = jobs.progress(sample.store, batch)
    assert (progress["done"], progress["waiting_until"], progress["errors"]) == (2, None, [])


def test_the_waits_double_while_grading_too(jobs, sample, start, new_worker, grader, clock, outcome):
    batch = start()
    grader.problems = [claude_cli.RateLimited() for _ in range(3)]
    runner = Scripted(outcome(), clock=clock)
    new_worker(runner).start()
    waits = []
    for _ in range(3):
        until = waiting_until(jobs, sample, clock, batch)
        waits.append(round(until - clock()))
        clock.advance(until - clock() + 1)
    wait_for(lambda: jobs.progress(sample.store, batch)["status"] == "done", "the batch is done")

    assert waits == [60, 120, 240]
    assert len(runner.requests) == 1
    assert len(grader.graded) == 1


def test_a_grading_error_after_a_limit_ends_the_wait(jobs, sample, start, new_worker, drain, grader, outcome):
    batch = start()
    grader.problems = [claude_cli.RateLimited(), RuntimeError("no valid answer")]
    runner = Scripted(outcome())
    drain(new_worker(runner))

    [run] = all_runs(sample, batch)
    assert run["status"] == "done" and "no valid answer" in run["error"]
    assert (len(runner.requests), len(grader.attempts)) == (1, 2)
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["done"]) == ("done", 1)
    [error] = progress["errors"]
    assert "no valid answer" in error


def test_a_restart_grades_nothing_that_is_settled(jobs, sample, start, new_worker, drain, grader, outcome):
    """A grading error, a grader that found nothing to grade, and a run made by hand are all left alone."""
    case = sample.add_case("november")
    start([case])
    drain(new_worker(Scripted(outcome()), grade=lambda store, run_id: None))
    start([case])
    grader.problems = [RuntimeError("no valid answer")]
    drain(new_worker(Scripted(outcome())))
    sample.store.execute(
        "INSERT INTO runs (id, folder_id, version_id, kind, status) VALUES ('by-hand', 'gl-reconciler', ?, 'hand', 'done')",
        (sample.version()["id"],),
    )
    grader.attempts.clear()
    drain(new_worker(Scripted(outcome())))

    assert grader.attempts == []


# --- not logged in ------------------------------------------------------------------------


@pytest.mark.parametrize("beside", ["also logged out", "finishes"])
def test_without_a_login_the_batch_stops_and_says_why(
    jobs, sample, start, new_worker, drain, grader, outcome, logged_out, beside
):
    """Two runs are under way when the first one finds out."""
    together = threading.Barrier(2, timeout=10)
    case = sample.add_case("november")
    batch = start([case], tries=5)

    def finds_out(request):
        together.wait()
        return logged_out

    def other(request):
        together.wait()
        if beside == "finishes":
            wait_for(lambda: batch_row(sample, batch)["error"], "the batch says why it stopped")
            return outcome()
        return logged_out

    runner = Scripted(outcome(), finds_out, other)
    worker = new_worker(runner)
    drain(worker)

    assert len(runner.requests) == 2, "nothing is tried again and nothing else starts"
    good = 1 if beside == "finishes" else 0
    assert sorted(statuses(sample, batch)) == ["done"] * good + ["infra_error"] * (5 - good)
    assert len(grader.graded) == good
    assert all("log in" in run["error"] for run in all_runs(sample, batch) if run["status"] == "infra_error")
    assert "log in" in batch_row(sample, batch)["error"]
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["total"], progress["done"]) == ("done", 5, 5)
    assert progress["errors"] and all("log in" in error for error in progress["errors"])

    later = start([case])  # after logging in
    drain(worker)
    assert statuses(sample, later) == ["done"]


# --- after a crash ------------------------------------------------------------------------

OTHER_PROCESS = """
import sys, time
from evalcore import claude_cli, jobs, runner, store

mode, data, note, claude_bin, runs_root = sys.argv[1:]

def stop_here(run_id):
    with open(note, "w") as file:
        file.write(run_id)
    if mode == "limited":
        raise claude_cli.RateLimited()
    time.sleep(60)

class Agent:
    def run(self, request):
        if mode == "running":
            stop_here(request.run_id)
        return runner.RunOutcome(
            status="done", error=None, duration_ms=1, cost_usd=0.01, tokens_in=1, tokens_out=1, cli_version="2",
            final_text="Reconciled.", rate_limit=None, login_required=False,
        )

    def discard(self, run_id):
        pass

agent = runner.ClaudeCodeRunner(claude_bin=claude_bin, runs_root=runs_root) if mode == "real" else Agent()
jobs.Worker(store.Store(data), agent, grade=lambda store, run_id: stop_here(run_id), concurrency=1).start()
time.sleep(60)
"""


@pytest.fixture
def other_process(sample, tmp_path):
    """Another evalcore that works on the same database.

    It gets stuck while "running" or "grading" a run, or its grading is "limited"; returns it and that run's id.
    With "real" it uses the real runner, and nobody says which run it is in.
    """
    process = None

    def begin(mode="running", claude_bin=FAKE_CLAUDE):
        nonlocal process
        note = tmp_path / "stuck-in"
        note.unlink(missing_ok=True)
        arguments = [mode, sample.store.dir, note, claude_bin, sample.runs_root]
        process = subprocess.Popen([sys.executable, "-c", OTHER_PROCESS, *map(str, arguments)])
        if mode == "real":
            return process, None
        return process, wait_for(lambda: note.exists() and note.read_text(), "the other process is in a run")

    yield begin
    if process:
        process.kill()
        process.wait()


def test_runs_of_a_dead_process_go_back_to_the_queue(
    jobs, sample, start, new_worker, drain, grader, outcome, other_process
):
    batch = start(tries=2)
    process, stuck = other_process()
    process.kill()
    process.wait()
    assert statuses(sample).count("running") == 1
    runner = Scripted(outcome())
    at_discard = []
    runner.on_discard = lambda: at_discard.append((len(runner.requests), len(all_runs(sample))))
    drain(new_worker(runner))

    assert runner.discarded == [stuck]
    assert at_discard == [(0, 2)], "what is left must go before the run is queued again"

    ran = [request.run_id for request in runner.requests]
    assert len(ran) == 2 and stuck not in ran, "a new attempt needs a new id"
    [left] = [run for run in all_runs(sample) if run["id"] == stuck]
    assert left["status"] == "infra_error" and left["error"]
    done = [run for run in all_runs(sample) if run["status"] == "done"]
    assert sorted(run["try_no"] for run in done) == [1, 2]
    assert sorted(grader.graded) == sorted(ran)
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["total"], progress["done"]) == ("done", 2, 2)


@pytest.mark.parametrize("deaths, last", [(2, "done"), (3, "infra_error")])
def test_a_run_that_takes_evalcore_down_is_given_up_after_three_attempts(
    jobs, sample, start, new_worker, drain, grader, outcome, other_process, deaths, last
):
    batch = start()
    for _ in range(deaths):
        process, _ = other_process()
        process.kill()
        process.wait()
    runner = Scripted(outcome())
    drain(new_worker(runner))

    assert statuses(sample, batch) == ["infra_error", "infra_error", last]
    assert len(runner.requests) == len(grader.graded) == 3 - deaths
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["total"], progress["done"]) == ("done", 1, 1)
    if last == "infra_error":
        [error] = progress["errors"]
        assert "3 attempts" in error


def test_runs_of_a_live_process_are_left_alone(jobs, sample, start, new_worker, drain, outcome, other_process):
    batch = start(tries=2)
    _, stuck = other_process()
    runner = Scripted(outcome())
    drain(new_worker(runner))

    assert runner.discarded == [], "a live run must keep its folder"
    assert len(runner.requests) == 1 and runner.requests[0].run_id != stuck
    assert {run["id"]: run["status"] for run in all_runs(sample)} == {
        stuck: "running", runner.requests[0].run_id: "done",
    }  # fmt: skip
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["running"], progress["done"]) == ("running", 1, 1)


@pytest.mark.parametrize("mode", ["grading", "limited"])
def test_a_run_that_a_dead_process_never_graded_is_graded_without_running_again(
    jobs, sample, start, new_worker, drain, grader, outcome, other_process, mode
):
    batch = start()
    process, ungraded = other_process(mode)
    if mode == "limited":
        wait_for(lambda: jobs.progress(sample.store, batch)["status"] == "waiting", "the other process waits")
    process.kill()
    process.wait()
    assert statuses(sample) == ["done"]
    assert jobs.progress(sample.store, batch)["status"] != "done", "it isn't graded yet"
    runner = Scripted(outcome())
    drain(new_worker(runner))

    assert runner.requests == []
    assert grader.graded == [ungraded]
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["done"], progress["errors"]) == ("done", 1, [])


def test_a_run_that_a_live_process_is_grading_is_left_alone(
    jobs, sample, start, new_worker, drain, grader, outcome, other_process
):
    batch = start(tries=2)
    _, theirs = other_process("grading")
    runner = Scripted(outcome())
    drain(new_worker(runner))

    [ours] = [request.run_id for request in runner.requests]
    assert ours != theirs
    assert grader.attempts == [ours]
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["done"]) == ("running", 1)


# --- which tests failed -------------------------------------------------------------------


def test_failed_cases_are_those_that_did_not_pass_every_try_of_their_latest_batch(
    jobs, sample, start, new_worker, drain, outcome, broken
):
    names = ["passes", "flaky", "fails", "never-ran", "ran-after-retry"]
    ids = {name: sample.add_case(name) for name in names}
    queues = {
        "flaky": [outcome(), outcome(final_text="wrong")],
        "fails": [outcome(final_text="wrong"), outcome(final_text="wrong")],
        "never-ran": [broken, broken, broken, broken],
        "ran-after-retry": [broken, outcome(), outcome()],
    }

    def answer(request):
        left = queues.get(request.case_doc["id"])
        return left.pop(0) if left else outcome()

    def failed(version=None, model=MODEL):
        found = jobs.failed_cases(sample.store, version or sample.version()["id"], model)
        return {name for name in names if ids[name] in found}

    assert failed() == set(), "no batch yet"
    worker = new_worker(Scripted(answer), concurrency=1)
    start(list(ids.values()), tries=2)
    drain(worker)
    first_version = sample.version()["id"]
    assert failed() == {"flaky", "fails", "never-ran"}
    assert failed(model=OPUS) == set()

    # A regrade replaces the verdict: only current grades count.
    for run in sample.store.all("SELECT id FROM runs WHERE case_id = ? AND status = 'done'", (ids["fails"],)):
        sample.store.execute("UPDATE grades SET is_current = 0 WHERE run_id = ?", (run["id"],))
        add_grade(sample.store, run["id"], "passed")
    assert failed() == {"flaky", "never-ran"}

    # Later batches for another model or version don't count, the next one for this pair does.
    queues["passes"] = [outcome(final_text="wrong"), outcome(final_text="wrong")]
    start([ids["passes"]], models=[OPUS])
    drain(worker)
    (sample.source / "assets" / "policy.txt").write_text("Tolerance: 5\n")
    folders.scan(sample.store, "gl-reconciler")
    start([ids["passes"]])
    drain(worker)
    assert failed(first_version) == {"flaky", "never-ran"}
    assert failed(first_version, OPUS) == failed() == {"passes"}
    start([ids["flaky"]], version_id=first_version)
    drain(worker)
    assert failed(first_version) == {"never-ran"}, "this batch did not hold it, so its own latest one counts"


def test_a_run_without_grades_has_not_passed(jobs, sample, start, new_worker, drain, outcome):
    def grade(store, run_id):
        raise RuntimeError("no answer")

    case = sample.add_case("november")
    start([case])
    drain(new_worker(Scripted(outcome()), grade=grade))

    assert jobs.failed_cases(sample.store, sample.version()["id"], MODEL) == [case]


# --- estimates ----------------------------------------------------------------------------


@pytest.fixture
def past(sample):
    """Adds a finished run."""

    def add(case_id, seconds, cost, tokens_in, tokens_out, *, model=MODEL, status="done", folder_id="gl-reconciler"):
        count = len(sample.store.all("SELECT id FROM runs"))
        sample.store.execute(
            "INSERT INTO runs (id, folder_id, version_id, case_id, case_version, model, try_no, kind, status, "
            "duration_ms, cost_usd, tokens_in, tokens_out) VALUES (?, ?, ?, ?, 1, ?, 1, 'test', ?, ?, ?, ?, ?)",
            (
                f"past-{count}", folder_id, sample.version(folder_id)["id"], case_id, model, status,
                seconds * 1000, cost, tokens_in, tokens_out,
            ),
        )  # fmt: skip

    return add


@pytest.fixture
def estimate(jobs, sample):
    def ask(case_ids, models=(MODEL,), tries=1, **options):
        return jobs.estimate(
            sample.store, "gl-reconciler", sample.version()["id"], case_ids, list(models), tries, **options
        )

    return ask


def assert_estimate(found, **expected):
    assert found.pop("includes_grading") is False, "so that the dialog can say it"
    assert set(found) == {"runs", "minutes", "tokens", "cost_usd", "basis"}
    assert found == {key: pytest.approx(value) if key != "basis" else value for key, value in expected.items()}


@pytest.fixture
def history(sample, past, tmp_path):
    """Two tests with runs and one without, among runs that must not count."""
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "SKILL.md").write_text("---\nname: other\ndescription: x\n---\n")
    sample.register(tmp_path / "other", "other")
    ids = {name: sample.add_case(name) for name in ("slow", "quick", "new")}
    past(ids["slow"], 60, 0.10, 1000, 100)
    past(ids["slow"], 120, 0.30, 3000, 300)
    past(ids["quick"], 30, 0.05, 500, 100)
    for case in (ids["slow"], ids["new"]):
        past(case, 9000, 90.0, 9_000_000, 9000, status="infra_error")
        past(case, 9000, 90.0, 9_000_000, 9000, model=OPUS)
    past(sample.add_case("foreign", folder_id="other"), 9000, 90.0, 9_000_000, 9000, folder_id="other")
    return ids


def test_an_estimate_uses_past_runs_of_the_same_test_and_model(estimate, history):
    """slow: 90 s, $0.20 and 2200 tokens a run. quick: 30 s, $0.05 and 600 tokens.

    That is 6 minutes of agent time, two at once.
    """
    found = estimate([history["slow"], history["quick"]], tries=3)
    assert_estimate(found, runs=6, minutes=3.0, tokens=8400, cost_usd=0.75, basis="case")


def test_a_test_without_runs_uses_the_folders_runs_with_that_model(estimate, history):
    """The mean of the three runs that count: 70 s, $0.15 and 5000 / 3 tokens."""
    assert_estimate(
        estimate([history["new"]], tries=3), runs=3, minutes=1.75, tokens=5000, cost_usd=0.45, basis="folder"
    )


def test_the_basis_is_the_weakest_one_used(estimate, history):
    found = estimate([history["quick"], history["new"]], tries=3)
    assert_estimate(found, runs=6, minutes=2.5, tokens=6800, cost_usd=0.60, basis="folder")
    assert estimate([history["quick"]], models=[MODEL, "claude-sonnet-5-5"])["basis"] == "default"


# A timeout has no result, so no cost, and takes as long as its limit. A refused request ends at once for free.
WITHOUT_COST = pytest.mark.parametrize("seconds, cost", [(900, None), (1, 0)], ids=["timeout", "API Error: 400"])


@WITHOUT_COST
def test_a_run_without_a_cost_does_not_count(estimate, history, past, seconds, cost):
    for name in ("slow", "new"):
        past(history[name], seconds, cost, 5, 5, status="error")

    found = estimate([history["slow"], history["quick"]], tries=3)
    assert_estimate(found, runs=6, minutes=3.0, tokens=8400, cost_usd=0.75, basis="case")
    found = estimate([history["new"]], tries=3)
    assert_estimate(found, runs=3, minutes=1.75, tokens=5000, cost_usd=0.45, basis="folder")


@WITHOUT_COST
def test_a_history_without_any_cost_is_no_basis(estimate, sample, past, seconds, cost):
    case = sample.add_case("november")
    before = estimate([case])
    past(case, seconds, cost, 5, 5, status="error")

    assert estimate([case]) == before
    assert before["basis"] == "default"


@pytest.mark.parametrize(
    "tries, concurrency, minutes",
    [(4, 1, 6.0), (4, 2, 3.0), (4, 3, 2.0), (4, 4, 1.5), (4, 8, 1.5), (1, 2, 1.5)],
)
def test_the_minutes_are_the_time_you_wait(estimate, history, tries, concurrency, minutes):
    """A run of slow takes 90 s. More places than runs don't make it faster."""
    found = estimate([history["slow"]], tries=tries, concurrency=concurrency)
    assert found["minutes"] == pytest.approx(minutes)
    assert (found["runs"], found["tokens"]) == (tries, pytest.approx(2200 * tries))


def test_without_any_runs_there_is_a_default_per_model(estimate, sample):
    case = sample.add_case("november")
    haiku, opus = estimate([case], tries=2), estimate([case], models=[OPUS], tries=2)
    both = estimate([case], models=[MODEL, OPUS], tries=2)

    assert haiku["basis"] == opus["basis"] == both["basis"] == "default"
    assert min(haiku[key] for key in ("minutes", "tokens", "cost_usd")) > 0
    assert opus["cost_usd"] > haiku["cost_usd"]
    once = estimate([case])
    assert haiku["minutes"] == pytest.approx(once["minutes"]), "two runs at once take as long as one"
    for key in ("runs", "tokens", "cost_usd"):
        assert haiku[key] == pytest.approx(2 * once[key])
    for key in ("runs", "minutes", "tokens", "cost_usd"):
        assert both[key] == pytest.approx(haiku[key] + opus[key])
    assert estimate([case], models=["claude-not-known-yet"])["cost_usd"] > 0


# --- with the real runner and the fake claude ---------------------------------------------


@pytest.fixture
def claude_runner(sample):
    return load("evalcore.runner").ClaudeCodeRunner(runs_root=sample.runs_root)


def test_a_batch_from_start_to_grades(jobs, sample, start, new_worker, drain, grader, clock, claude_runner):
    """One test passes, one agent fails, one hits a limit first, one can't start. Nothing is lost."""
    (sample.root / "fake" / "nothing.jsonl").write_text("")
    good = {"result": "The balance is 4321.17.", "files": {"report.md": "4321.17"}}
    sample.script(
        {"when": {"prompt_contains": "Reconcile limited"}, "times": 1, "rate_limited": True, "resets_at": START + 600},
        {"when": {"prompt_contains": "Reconcile crashing"}, "stderr": "out of memory", "exit_code": 1},
        {"when": {"prompt_contains": "Reconcile unstartable"}, "stream": "nothing.jsonl", "stderr": "no sandbox",
         "exit_code": 1},
        {"tool_calls": [{"server": "internal-gl", "tool": "get_balances", "arguments": {"account": "1000"}}], **good},
    )  # fmt: skip
    names = ("fine", "crashing", "limited", "unstartable")
    ids = {sample.add_case(name): name for name in names}
    batch = start(list(ids))
    drain(new_worker(claude_runner))

    runs = all_runs(sample, batch)
    found = {name: [run["status"] for run in runs if ids[run["case_id"]] == name] for name in names}
    assert found == {
        "fine": ["done"], "crashing": ["error"], "limited": ["infra_error", "done"],
        "unstartable": ["infra_error", "infra_error"],
    }  # fmt: skip
    for run in runs:
        kept = sample.store.path("runs", run["id"])
        assert json.loads((kept / "meta.json").read_text())["prompt"].startswith(f"Reconcile {ids[run['case_id']]}")
        assert (kept / "raw.jsonl").exists()
        assert not (sample.runs_root / run["id"]).exists()
        if run["status"] == "done":
            assert (run["final_text"], run["cost_usd"], run["tokens_in"], run["tokens_out"]) == (
                "The balance is 4321.17.", 0.0125, 3210, 45,
            )  # fmt: skip
            assert "4321.17" in (kept / "tool_calls.jsonl").read_text()
            assert (kept / "after" / "report.md").read_text() == "4321.17"
    assert set(grader.graded) == {run["id"] for run in runs if run["status"] in ("done", "error")}
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["total"], progress["done"]) == ("done", 4, 4)
    [error] = progress["errors"]
    assert "no sandbox" in error


NO_MODEL = "There's an issue with the selected model (claude-haiku-9-9). It may not exist."


def init_event(model):
    return {"type": "system", "subtype": "init", "model": model, "claude_code_version": "2.1.355"}


def answer_event(model, text):
    message = {"role": "assistant", "model": model, "content": [{"type": "text", "text": text}]}
    return {"type": "assistant", "message": message}


def refusal_event(status, text):
    return {
        "type": "result", "subtype": "success", "is_error": True, "api_error_status": status, "result": text,
        "terminal_reason": "api_error", "total_cost_usd": 0,
    }  # fmt: skip


@pytest.mark.parametrize(
    "status, text, stops",
    [
        (404, NO_MODEL, "the model"),
        (402, "API Error: 402 Payment required", "the batch"),
        (403, "API Error: 403 Your account does not have access", "the batch"),
    ],
)
def test_a_refusal_closes_what_would_be_refused_too(
    jobs, sample, start, new_worker, drain, grader, claude_runner, status, text, stops
):
    refused = "claude-haiku-9-9"
    events = [
        init_event(refused),
        {**answer_event("<synthetic>", text), "error": "model_not_found"},  # Claude Code's own words, not an answer
        refusal_event(status, text),
    ]
    (sample.root / "fake" / "refused.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events))
    sample.script({"when": {"model": refused}, "stream": "refused.jsonl", "exit_code": 1}, {"result": "ok"})
    batch = start([sample.add_case("one"), sample.add_case("two")], models=[refused, MODEL], tries=2)
    drain(new_worker(claude_runner, concurrency=1))

    open_models = [MODEL] if stops == "the model" else []
    assert [call["model"] for call in sample.calls()] == [refused] + open_models * 4, "refused once, then not asked again"
    runs = all_runs(sample, batch)
    assert len(runs) == 8, "a refusal is not tried again"
    for run in runs:
        if run["model"] in open_models:
            assert run["status"] == "done"
        else:
            assert run["status"] == "infra_error" and text in run["error"]
    assert set(grader.graded) == {run["id"] for run in runs if run["status"] == "done"}
    progress = jobs.progress(sample.store, batch)
    assert (progress["status"], progress["done"]) == ("done", 8)
    assert progress["errors"] and all(text in error for error in progress["errors"])


@pytest.mark.parametrize(
    "status, text",
    [
        (404, NO_MODEL),
        (402, "API Error: 402 Payment required"),
        (403, "API Error: 403 Your account does not have access"),
    ],
)
def test_a_refusal_after_an_answer_closes_no_other_run(
    sample, start, new_worker, drain, grader, claude_runner, status, text
):
    """The requested model works. What was refused is something this run asked for, such as a subagent's model."""
    events = [init_event(MODEL), answer_event(MODEL, "I'll hand this over."), refusal_event(status, text)]
    (sample.root / "fake" / "midway.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events))
    sample.script({"times": 1, "stream": "midway.jsonl", "exit_code": 1}, {"result": "ok"})
    batch = start(models=[MODEL, OPUS], tries=2)
    drain(new_worker(claude_runner, concurrency=1))

    refused, *others = all_runs(sample, batch)
    assert refused["status"] == "infra_error" and text in refused["error"]
    assert refused["id"] not in grader.graded
    wanted = {(MODEL, 2), (OPUS, 1), (OPUS, 2)}
    assert wanted <= {(run["model"], run["try_no"]) for run in others if run["status"] == "done"}
    assert batch_row(sample, batch)["error"] is None


def meta_of(sample, run):
    return json.loads((sample.store.path("runs", run["id"]) / "meta.json").read_text())


@pytest.mark.parametrize("change", ["edited", "added"])
def test_a_batch_keeps_to_the_templates_it_was_started_with(
    sample, start, new_worker, drain, grader, claude_runner, change
):
    """Otherwise the tries of one batch could start from different files."""
    shop = sample.workspaces / "shop"
    (shop / "models").mkdir(parents=True)
    (shop / "models" / "orders.sql").write_text("select 1")
    uses_it, plain = sample.add_case("uses-it", workspace="shop"), sample.add_case("plain")
    batch = start([uses_it, plain])
    (shop / "models" / ("orders.sql" if change == "edited" else "new.sql")).write_text("select 2")
    drain(new_worker(claude_runner, concurrency=1))

    runs = all_runs(sample, batch)
    stopped = [run for run in runs if run["case_id"] == uses_it]
    assert {run["status"] for run in stopped} == {"infra_error"}
    assert all("shop" in run["error"] and "new batch" in run["error"] for run in stopped)
    assert [run["status"] for run in runs if run["case_id"] == plain] == ["done"]
    assert len(sample.calls()) == len(grader.graded) == 1

    again = start([uses_it])
    drain(new_worker(claude_runner))
    assert statuses(sample, again) == ["done"]


def test_meta_names_the_versions_of_the_test_and_its_template(sample, start, new_worker, drain, claude_runner):
    shop = sample.workspaces / "shop"
    shop.mkdir(parents=True)
    (shop / "orders.sql").write_text("select 1")
    case = sample.add_case("uses-it", workspace="shop")
    doc = case_doc("uses-it", workspace="shop", title="Second")
    cases.save(sample.store, "gl-reconciler", doc, source="hand", case_id=case)
    batch = start([case, sample.add_case("plain")])
    drain(new_worker(claude_runner))

    uses_it, plain = (meta_of(sample, run) for run in all_runs(sample, batch))
    assert (uses_it["case_version"], plain["case_version"]) == (2, 1)
    assert uses_it["template"] == {"name": "shop", "hash": folders.hash_folder(shop)}
    assert plain["template"] is None


# Hangs with one child in its process group and one in a new session; answers normally for another model.
HANGS = f"""
import json, os, subprocess, sys, time
if "claude-hangs" not in sys.argv:
    os.execv(sys.executable, [sys.executable, {str(FAKE_CLAUDE)!r}, *sys.argv[1:]])
children = [subprocess.Popen(["/bin/sleep", "60"], start_new_session=new) for new in (False, True)]
note = os.environ["PROBE_LOG"]
with open(note + ".part", "w") as file:
    json.dump([os.getpid(), *(child.pid for child in children)], file)
os.rename(note + ".part", note)
time.sleep(60)
"""


def is_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_cancel_kills_the_run_with_its_children_and_leaves_other_batches_alone(
    jobs, sample, start, new_worker, grader, tmp_path
):
    hangs = python_program(tmp_path / "hangs", HANGS)
    runner = load("evalcore.runner").ClaudeCodeRunner(claude_bin=str(hangs), runs_root=sample.runs_root)
    case = sample.add_case("november")
    cancelled = start([case], models=["claude-hangs"], tries=2)
    other = start([case])
    worker = new_worker(runner, concurrency=1)
    worker.start()
    pids = []
    try:
        wait_for(sample.probe_log.exists, "the agent runs")
        pids = json.loads(sample.probe_log.read_text())
        assert all(map(is_alive, pids))
        worker.cancel(cancelled)
        wait_for(lambda: not any(map(is_alive, pids)), "the agent and its children are gone")
    finally:
        for pid in filter(is_alive, pids):
            os.kill(pid, signal.SIGKILL)
    wait_for(lambda: jobs.progress(sample.store, other)["status"] == "done", "the other batch is done")
    wait_for(lambda: not jobs.progress(sample.store, cancelled)["running"], "the cancelled run is closed")

    runs = all_runs(sample, cancelled)
    assert len(runs) == 2, "a cancelled run is not tried again"
    assert {run["status"] for run in runs} == {"infra_error"}, "never a failed test"
    assert all("cancel" in run["error"].lower() for run in runs)
    assert jobs.progress(sample.store, cancelled)["status"] == "cancelled"
    [finished] = all_runs(sample, other)
    assert finished["status"] == "done"
    assert grader.graded == [finished["id"]]
    for run in runs:
        wait_for(lambda run=run: not (sample.runs_root / run["id"]).exists(), "the throwaway folder is gone")


def test_after_a_hard_kill_nothing_of_the_old_run_is_left(
    jobs, sample, start, new_worker, drain, claude_runner, other_process, tmp_path
):
    hangs = python_program(tmp_path / "hangs", HANGS)
    batch = start(models=["claude-hangs"])
    process, _ = other_process("real", hangs)
    pids = []
    try:
        wait_for(sample.probe_log.exists, "the agent runs")
        pids = json.loads(sample.probe_log.read_text())
        [old] = all_runs(sample, batch)
        process.kill()
        process.wait()
        assert all(map(is_alive, pids)) and (sample.runs_root / old["id"]).exists(), "a hard kill leaves these"
        drain(new_worker(claude_runner))
        wait_for(lambda: not any(map(is_alive, pids)), "the old agent and its children are gone")
    finally:
        for pid in filter(is_alive, pids):
            os.kill(pid, signal.SIGKILL)

    assert statuses(sample, batch) == ["infra_error", "done"]
    for run in all_runs(sample, batch):
        assert not (sample.runs_root / run["id"]).exists()
