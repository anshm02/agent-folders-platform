"""Work that takes minutes and was started from a page: drafting, checks for a session, grading again.

Each job is a row in the database and belongs to a place, such as the drafts of a folder or one run. A place has one
job at a time, also when two processes are asked at once, and its page shows the latest one. Test runs have a queue of
their own (`jobs.py`).

While a job is worked on, its process holds a lock on a file. The lock ends with the process, however that ends, so
a job without one was interrupted.
"""

import contextlib
import fcntl
import json
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from evalcore import claude_cli
from evalcore.store import Store, now

WORKING, DONE, FAILED, INTERRUPTED = "working", "done", "failed", "interrupted"
log = logging.getLogger(__name__)


class Busy(ValueError):
    """Something else is being worked on at this place, or with the same runs."""


@dataclass(frozen=True)
class Job:
    thread: threading.Thread
    stopping: threading.Event


_jobs: list[Job] = []  # of this process
_is_open = True  # until this process ends
_changing = threading.Lock()  # held to begin a job, and to end them all


def start(store: Store, place: str, task: str, work: Callable[[], dict | None], uses: Sequence[str] = ()) -> int:
    """Do `work` in a thread, and return the job's id. If this place is at the same task already, that job's id.

    `work` returns what the page needs to know of the outcome, or raises. `task` says in words what is being done.
    `uses` is what no other job may work on meanwhile, wherever it was started. In a transaction, the work begins once
    that is committed.
    """
    with store.transaction():
        last = latest(store, place)
        if last and last["state"] == WORKING:
            if last["task"] == task:
                return last["id"]
            raise Busy("Something else is being worked on here. Wait until it is done, then try again.")
        if any(set(uses) & set(json.loads(job["uses_json"])) for job in _working(store)):
            raise Busy("This is being worked on from another page. Wait until it is done, then try again.")
        if last and last["state"] == INTERRUPTED:
            store.execute("UPDATE background_jobs SET state = ? WHERE id = ?", (INTERRUPTED, last["id"]))
            _lock_path(store, last["id"]).unlink(missing_ok=True)
        job_id = store.execute(
            "INSERT INTO background_jobs (place, task, state, uses_json, started_at) VALUES (?, ?, ?, ?, ?)",
            (place, task, WORKING, json.dumps(uses), now()),
        ).lastrowid
        lock = _lock(_lock_path(store, job_id))
        store.when_it_ends(lambda is_committed: _begin(store, job_id, work, lock) if is_committed else lock.close())
    return job_id


def _begin(store: Store, job_id: int, work: Callable, lock: TextIO) -> None:
    stopping = threading.Event()
    thread = threading.Thread(target=_run, args=(store, job_id, work, lock, stopping), daemon=True)
    with _changing:
        if not _is_open:
            lock.close()  # so it shows as interrupted
            return
        _jobs[:] = [job for job in _jobs if job.thread.is_alive()] + [Job(thread, stopping)]
        thread.start()


def _working(store: Store) -> list[dict]:
    rows = store.all("SELECT id, uses_json FROM background_jobs WHERE state = ?", (WORKING,))
    return [row for row in rows if _is_locked(_lock_path(store, row["id"]))]


def latest(store: Store, place: str) -> dict | None:
    """The last job of this place: {id, place, task, state, reason, result, started_at, ended_at}."""
    row = store.one("SELECT max(id) AS id FROM background_jobs WHERE place = ?", (place,))
    return get(store, row["id"])


def get(store: Store, job_id: int | str | None) -> dict | None:
    """`state` is working, done, failed (`reason` says why) or interrupted. `result` is what the work returned, or
    {}."""
    row = _row(store, job_id)
    if row and row["state"] == WORKING and not _is_locked(_lock_path(store, row["id"])):
        row = _row(store, job_id)  # again, because it may have ended just now
        if row["state"] == WORKING:
            row["state"] = INTERRUPTED
    return row


def _row(store: Store, job_id: int | str | None) -> dict | None:
    row = store.one("SELECT * FROM background_jobs WHERE id = ?", (job_id,))
    if row:
        row["result"] = json.loads(row.pop("result_json") or "{}")
    return row


def stop() -> None:
    """Stop the jobs of this process, and every `claude` that they started. They then show as interrupted, and so
    does any that is started from now on."""
    global _is_open
    with _changing:
        _is_open = False
        for job in _jobs:
            job.stopping.set()
    for job in _jobs:
        job.thread.join()


def open_again() -> None:
    """After `stop`, for another app in this process."""
    global _is_open
    with _changing:
        _is_open = True


def _run(store: Store, job_id: int, work: Callable, lock: TextIO, stopping: threading.Event) -> None:
    try:
        with lock, claude_cli.stopped_by(stopping):
            state, reason, result = _outcome(work)
            store.execute(
                "UPDATE background_jobs SET state = ?, reason = ?, result_json = ?, ended_at = ? WHERE id = ?",
                (state, reason, json.dumps(result), now(), job_id),
            )
    except claude_cli.Stopped:
        pass  # without its lock it shows as interrupted
    finally:
        _lock_path(store, job_id).unlink(missing_ok=True)


def _outcome(work: Callable[[], dict | None]) -> tuple[str, str | None, dict]:
    try:
        return DONE, None, work() or {}
    except claude_cli.Stopped:
        raise
    except Exception as error:
        is_explained = isinstance(error, ValueError) or type(error).__module__.startswith("evalcore.")
        if not is_explained:
            log.exception("Work in the background failed")
        return FAILED, str(error) or type(error).__name__, {}


# --- the lock


def _lock_path(store: Store, job_id: int) -> Path:
    return store.path("background", f"{job_id}.lock")


def _lock(path: Path) -> TextIO:
    path.parent.mkdir(exist_ok=True)
    file = open(path, "w")
    fcntl.flock(file, fcntl.LOCK_EX)
    return file


def _is_locked(path: Path) -> bool:
    with contextlib.suppress(FileNotFoundError), open(path) as file:
        try:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False
