"""Batches of runs, and the worker that runs and grades them in threads."""

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from evalcore import cases, claude_cli, folders, runqueue, templates
from evalcore.estimates import check_selection, estimate
from evalcore.runner import AgentRunner, RunOutcome, RunRequest
from evalcore.store import Store, now

__all__ = ["Worker", "estimate", "failed_cases", "progress", "start_batch"]

POLL_S = 0.2
ABANDONED_CHECK_S = 30
BUSY = {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
log = logging.getLogger(__name__)


def start_batch(
    store: Store,
    folder_id: str,
    version_id: int,
    case_ids: list[int],
    models: list[str],
    tries: int,
    selection: str,
) -> int:
    """Queue every test, model and try. Only approved tests can run, at their current version."""
    check_selection(case_ids, models, tries)
    case_ids, models = list(dict.fromkeys(case_ids)), list(dict.fromkeys(models))
    if not store.one("SELECT 1 FROM folder_versions WHERE id = ? AND folder_id = ?", (version_id, folder_id)):
        raise ValueError(f"The folder {folder_id!r} has no version with the id {version_id}")
    chosen = [_approved(store, folder_id, case_id) for case_id in case_ids]
    pinned = _template_hashes(folders.get(store, folder_id), chosen)
    with store.transaction():
        batch_id = store.execute(
            "INSERT INTO batches (folder_id, version_id, models_json, tries, selection, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'queued', ?)",
            (folder_id, version_id, json.dumps(models), tries, selection, now()),
        ).lastrowid
        for case in chosen:
            for model in models:
                for try_no in range(1, tries + 1):
                    store.execute(
                        "INSERT INTO runs (id, batch_id, folder_id, version_id, case_id, case_version, model, "
                        "try_no, template_hash, kind, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'test', 'queued')",
                        (
                            runqueue.new_run_id(), batch_id, folder_id, version_id, case["id"], case["version"],
                            model, try_no, pinned.get(case["doc"].get("workspace")),
                        ),
                    )  # fmt: skip
    return batch_id


def _approved(store: Store, folder_id: str, case_id: int) -> dict:
    case = cases.get(store, case_id)
    if case is None or case["folder_id"] != folder_id:
        raise ValueError(f"The folder {folder_id!r} has no test with the id {case_id}")
    if case["status"] != "approved":
        raise ValueError(f"The test {case['slug']!r} is not approved (it is {case['status']})")
    return case


def _template_hashes(folder: dict, chosen: list[dict]) -> dict[str, str]:
    """By name. Every run of the batch must start from these files."""
    hashes = {}
    for case in chosen:
        name = case["doc"].get("workspace")
        if name and name not in hashes:
            try:
                _, hashes[name] = templates.find(folder, name)
            except ValueError as error:
                raise ValueError(f"The test {case['slug']!r} can't run. {error}") from error
    return hashes


def progress(store: Store, batch_id: int) -> dict:
    """Counts tries, not attempts. A try is done when it's graded or can't be run.

    `status` is queued, running, waiting (for a rate limit, until `waiting_until`), done or cancelled.
    """
    # One query, so the numbers belong together.
    rows = store.all(
        "SELECT r.status, r.error, r.graded_at, r.owner, c.slug, b.status AS batch_status, l.until "
        "FROM runs r JOIN batches b ON b.id = r.batch_id JOIN cases c ON c.id = r.case_id, rate_limit l "
        f"WHERE r.rowid IN ({runqueue.NEWEST}) ORDER BY r.rowid",
        (batch_id,),
    )
    if not rows:
        raise ValueError(f"No batch with the id {batch_id}")
    done = [row for row in rows if row["status"] == "infra_error" or row["graded_at"]]
    running = sum(row["owner"] is not None for row in rows)
    queued = len(rows) - len(done) - running
    status, until = rows[0]["batch_status"], rows[0]["until"] if queued else None
    problems = [
        f"{row['slug']}: {row['error']}"
        for row in done
        if row["status"] == "infra_error" or runqueue.GRADING_FAILED in (row["error"] or "")
    ]
    return {
        "status": "waiting" if until and status != "cancelled" else status,
        "total": len(rows),
        "done": len(done),
        "running": running,
        "queued": queued,
        "waiting_until": until,
        "errors": list(dict.fromkeys(problems)),
    }


def failed_cases(store: Store, version_id: int, model: str) -> list[int]:
    """The tests that did not pass every try in the latest batch for this version and model."""
    latest = store.one(
        "SELECT max(batch_id) AS id FROM runs WHERE version_id = ? AND model = ?", (version_id, model)
    )["id"]
    rows = store.all(
        "SELECT case_id, min(status = 'done' AND error IS NULL AND graded_at IS NOT NULL AND coalesce("
        "(SELECT min(verdict = 'passed') FROM grades WHERE run_id = runs.id AND is_current), 0)) AS passed "
        f"FROM runs WHERE model = ? AND rowid IN ({runqueue.NEWEST}) GROUP BY case_id ORDER BY case_id",
        (model, latest),
    )
    return [row["case_id"] for row in rows if not row["passed"]]


@dataclass
class Job:
    run: dict
    thread: threading.Thread
    discarded: bool = False


class Worker:
    """Runs the queue. A stopped worker can't be started again; make a new one.

    One loop hands out the work and each run gets a thread. The loop polls the database, so it also sees
    what other processes queue or cancel.
    """

    def __init__(
        self,
        store: Store,
        runner: AgentRunner,
        grade: Callable[[Store, str], object],
        concurrency: int = 2,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._store, self._runner, self._grade = store, runner, grade
        self._concurrency, self._clock, self._sleep = concurrency, clock, sleep
        self._queue = runqueue.Queue(store, clock)
        self._jobs: list[Job] = []  # only the loop touches it
        self._next_check = 0.0
        self._stopping = threading.Event()
        self._looping = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Work in the background until `stop`."""
        self._thread = threading.Thread(target=self._loop, args=(False,), name="evalcore-worker", daemon=True)
        self._thread.start()

    def run_until_idle(self) -> None:
        """Work until nothing is left that this process could do."""
        self._loop(until_idle=True)

    def stop(self) -> None:
        """Stop the agents that are running and put their runs back in the queue. Waits for all threads."""
        self._stopping.set()
        with self._looping:
            pass  # the loop has ended, and its jobs before it
        if self._thread:
            self._thread.join()

    def cancel(self, batch_id: int) -> None:
        """Drop the queued runs of a batch and stop the running ones. What has finished is still graded."""
        runqueue.cancel(self._store, batch_id)

    # --- the loop

    def _loop(self, until_idle: bool) -> None:
        with self._looping:
            self._queue.open()
            try:
                while not self._stopping.is_set():
                    try:
                        if self._step():
                            continue
                        if until_idle and not self._jobs and not self._queue.has_work():
                            return
                    except Exception:
                        if until_idle:
                            raise
                        log.exception("The worker had a problem and goes on")
                    self._sleep(POLL_S)
            except BaseException:
                self._stopping.set()
                raise
            finally:
                for job in self._jobs:
                    self._discard(job)
                for job in self._jobs:
                    job.thread.join()
                self._queue.close()

    def _step(self) -> bool:
        """Do what can be done now. True if a run was started or taken up for grading."""
        self._jobs = [job for job in self._jobs if job.thread.is_alive()]
        if self._clock() >= self._next_check:
            self._next_check = self._clock() + ABANDONED_CHECK_S
            self._take_back()
        if self._jobs:
            cancelled = self._queue.cancelled_batches()
            for job in self._jobs:
                if job.run["batch_id"] in cancelled:
                    self._discard(job)
        if len(self._jobs) >= self._queue.places(self._concurrency):
            return False
        run = self._queue.claim()
        if run is None:
            return False
        thread = threading.Thread(target=self._work, args=(run,), name=f"evalcore-run-{run['id']}", daemon=True)
        self._jobs.append(Job(run, thread))
        thread.start()
        return True

    def _take_back(self) -> None:
        for run in self._queue.abandoned({job.run["id"] for job in self._jobs}):
            note = ""
            if run["status"] == "running":
                try:
                    self._runner.discard(run["id"])
                except Exception as error:
                    note = f". What it left could not be removed: {error}"
            self._queue.take_back(run, note)

    def _discard(self, job: Job) -> None:
        if job.discarded:
            return
        job.discarded = True
        try:
            self._runner.discard(job.run["id"])
        except Exception:
            log.exception("Could not stop the run %s; it goes on to its end", job.run["id"])

    # --- one job, in its own thread

    def _work(self, run: dict) -> None:
        if run["status"] == "running":
            if not self._record(run, self._run_agent(run)):
                return
        self._grade_run(run)

    def _record(self, run: dict, outcome: RunOutcome) -> bool:
        """True if the run should be graded now."""
        try:
            return self._insist(lambda: self._queue.record(run, outcome, stopping=self._stopping.is_set()))
        except Exception as error:
            problem = RunOutcome("infra_error", f"The result could not be stored: {error}")
            return self._insist(lambda: self._queue.record(run, problem, stopping=self._stopping.is_set()))

    def _run_agent(self, run: dict) -> RunOutcome:
        try:
            return self._runner.run(self._request(run))
        except Exception as error:
            return RunOutcome("infra_error", str(error) or type(error).__name__)

    def _request(self, run: dict) -> RunRequest:
        doc = cases.get(self._store, run["case_id"], run["case_version"])["doc"]
        version = self._store.one("SELECT hash FROM folder_versions WHERE id = ?", (run["version_id"],))
        version_dir = self._store.path("versions", version["hash"])
        return RunRequest(
            run_id=run["id"],
            case_doc=doc,
            folder=folders.get(self._store, run["folder_id"]),
            version_dir=version_dir,
            model=run["model"],
            dest=self._store.path("runs", run["id"]),
            files=cases.resolve_files(self._store, doc, version_dir),
            case_version=run["case_version"],
            template_hash=run["template_hash"],
        )

    def _grade_run(self, run: dict) -> None:
        try:
            self._grade(self._store, run["id"])
        except claude_cli.RateLimited as limit:
            resets_at = limit.resets_at
            self._insist(lambda: self._queue.grading_limited(run, resets_at))
        except Exception as error:
            problem = str(error) or type(error).__name__
            self._insist(lambda: self._queue.graded(run, problem))
        else:
            self._insist(lambda: self._queue.graded(run))

    def _insist[T](self, note: Callable[[], T]) -> T:
        """Keep trying to store a result while another program writes to the database: that passes."""
        while True:
            try:
                return note()
            except sqlite3.OperationalError as error:
                busy = (getattr(error, "sqlite_errorcode", None) or 0) & 0xFF in BUSY  # the low byte is the kind
                if not busy or self._stopping.is_set():
                    raise  # the run is found and taken back later
                log.exception("Could not store a result; trying again")
                self._sleep(POLL_S)
