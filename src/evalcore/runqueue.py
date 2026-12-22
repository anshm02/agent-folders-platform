"""The state of the queue, all of it in the database, so nothing is lost when a process dies.

An attempt goes from queued to running to its outcome. `done` and `error` attempts are then graded, which
`graded_at` marks. `owner` names the worker and process that are running or grading an attempt. Every attempt is a row
of its own: trying again adds a row for the same test, model and try number, and only the newest counts.

Every method is one short transaction. Nothing slow happens in here.
"""

import os
import uuid
from collections.abc import Callable
from dataclasses import replace

from evalcore import claude_cli
from evalcore.runner import RunOutcome
from evalcore.store import Store, now

# Of one try. Crashes, results that can't be stored and killed processes count; rate limits and normal stops don't.
MAX_ATTEMPTS = 3
MAX_GRADINGS_LOST = 3
FIRST_WAIT_S, LONGEST_WAIT_S = 60, 900
GRADING_FAILED = "Grading failed: "
# The rows for one batch that count: the newest attempt of every try.
NEWEST = "SELECT max(rowid) FROM runs WHERE batch_id = ? GROUP BY case_id, model, try_no"
TO_GRADE = "batch_id IS NOT NULL AND status IN ('done', 'error') AND graded_at IS NULL"
CLAIMABLE = f"owner IS NULL AND (status = 'queued' OR ({TO_GRADE}))"

_working: set[str] = set()  # the owner ids of the workers whose loop is running in this process


def waiting(store: Store) -> int:
    """How many tries a worker would take on now, to run or to grade them."""
    return store.one(f"SELECT count(*) AS n FROM runs WHERE {CLAIMABLE}")["n"]


def cancel(store: Store, batch_id: int) -> None:
    """Close the queued runs. Workers stop the running ones when they see the status."""
    with store.transaction():
        changed = store.execute(
            "UPDATE batches SET status = 'cancelled' WHERE id = ? AND finished_at IS NULL", (batch_id,)
        ).rowcount
        if changed:
            _close_queued(store, batch_id, "Cancelled before it started")
            _finish_batch(store, batch_id)


def _close_queued(store: Store, batch_id: int, reason: str, model: str | None = None) -> None:
    """Of the whole batch, or of one model."""
    store.execute(
        "UPDATE runs SET status = 'infra_error', error = ? "
        "WHERE batch_id = ? AND status = 'queued' AND model = coalesce(?, model)",
        (reason, batch_id, model),
    )


def _finish_batch(store: Store, batch_id: int) -> None:
    """Close the batch if nothing in it is left to run or to grade."""
    left = f"SELECT 1 FROM runs WHERE batch_id = ? AND (status IN ('queued', 'running') OR ({TO_GRADE}))"
    if not store.one(left, (batch_id,)):
        store.execute(
            "UPDATE batches SET finished_at = ?, status = iif(status = 'cancelled', status, 'done') "
            "WHERE id = ? AND finished_at IS NULL",
            (now(), batch_id),
        )


class Queue:
    """The queue as one worker sees it."""

    def __init__(self, store: Store, clock: Callable[[], float]):
        self._store, self._clock = store, clock
        self._pid = os.getpid()
        self._start = claude_cli.process_start(self._pid)
        self._owner = f"{uuid.uuid4().hex} {self._pid} {self._start}"

    def open(self) -> None:
        """This worker's loop starts."""
        _working.add(self._owner)

    def close(self) -> None:
        """It has ended, with all its threads. Whatever it still owns can be taken back."""
        _working.discard(self._owner)

    # --- taking work

    def places(self, concurrency: int) -> int:
        """How many runs may go at once: one, while a batch that hit a limit is unfinished."""
        limited = "SELECT 1 FROM batches WHERE one_at_a_time AND finished_at IS NULL"
        return 1 if self._store.one(limited) else concurrency

    def has_work(self) -> bool:
        return self._store.one(f"SELECT 1 FROM runs WHERE {CLAIMABLE}") is not None

    def claim(self) -> dict | None:
        """The next run to start (now `running`) or to grade, for this worker only."""
        if not self.has_work():
            return None  # without the write lock that a transaction takes
        with self._store.transaction():
            if self._is_waiting():
                return None
            run = self._store.one(
                f"SELECT * FROM runs WHERE {CLAIMABLE} ORDER BY status = 'queued', batch_id, rowid LIMIT 1"
            )
            if run is None:
                return None
            if run["status"] == "queued":
                run |= {"status": "running", "started_at": now()}
                self._store.execute(
                    "UPDATE batches SET status = 'running' WHERE id = ? AND status = 'queued'", (run["batch_id"],)
                )
            self._store.execute(
                "UPDATE runs SET owner = ?, status = ?, started_at = ? WHERE id = ?",
                (self._owner, run["status"], run["started_at"], run["id"]),
            )
            return run

    def cancelled_batches(self) -> set[int]:
        """The cancelled ones that still have something going on."""
        rows = self._store.all("SELECT id FROM batches WHERE status = 'cancelled' AND finished_at IS NULL")
        return {row["id"] for row in rows}

    # --- noting what came of it

    def record(self, run: dict, outcome: RunOutcome, *, stopping: bool) -> bool:
        """Store the outcome of a running attempt. True if this worker should grade it now.

        `stopping` means that this worker is about to end, and may have stopped the run itself.
        """
        outcome = replace(outcome, error=valid_text(outcome.error), final_text=valid_text(outcome.final_text))
        with self._store.transaction():
            if outcome.status != "infra_error":
                self._set_result(run, outcome, owner=None if stopping else self._owner)
                self._note_success()
                return not stopping

            self._set_result(run, outcome, owner=None)
            if outcome.rate_limit:
                self._note_limit(run["batch_id"], outcome.rate_limit.resets_at)
            if outcome.login_required or outcome.refused == "account":
                self._store.execute(
                    "UPDATE batches SET error = ? WHERE id = ?", (outcome.error, run["batch_id"])
                )
                _close_queued(self._store, run["batch_id"], outcome.error)
            if outcome.refused == "model":
                _close_queued(self._store, run["batch_id"], outcome.error, run["model"])
                _finish_batch(self._store, run["batch_id"])
            elif outcome.rate_limit:
                self._try_again(run, run["retried"], run["attempt"])
            else:
                self._try_again(run, run["retried"] + (not stopping), run["attempt"] + (not stopping))
            return False

    def graded(self, run: dict, problem: str | None = None) -> None:
        """Grading has ended, with a problem or without."""
        with self._store.transaction():
            error = self._store.one("SELECT error FROM runs WHERE id = ?", (run["id"],))["error"]
            if problem is None:
                self._note_success()
            else:
                problem = GRADING_FAILED + valid_text(problem)
                error = f"{error}. {problem}" if error else problem
            self._store.execute(
                "UPDATE runs SET graded_at = ?, owner = NULL, error = ? WHERE id = ?", (now(), error, run["id"])
            )
            _finish_batch(self._store, run["batch_id"])

    def grading_stopped(self, run: dict) -> None:
        """This worker is ending. The next one grades the run."""
        self._store.execute("UPDATE runs SET owner = NULL WHERE id = ?", (run["id"],))

    def grading_limited(self, run: dict, resets_at: float | None) -> None:
        """Only the grading is done again, not the run."""
        with self._store.transaction():
            self._store.execute("UPDATE runs SET owner = NULL WHERE id = ?", (run["id"],))
            self._note_limit(run["batch_id"], resets_at)

    def _set_result(self, run: dict, outcome: RunOutcome, owner: str | None) -> None:
        self._store.execute(
            "UPDATE runs SET status = ?, error = ?, duration_ms = ?, cost_usd = ?, tokens_in = ?, tokens_out = ?, "
            "cli_version = ?, final_text = ?, owner = ? WHERE id = ?",
            (
                outcome.status, outcome.error, outcome.duration_ms, outcome.cost_usd, outcome.tokens_in,
                outcome.tokens_out, outcome.cli_version, outcome.final_text, owner, run["id"],
            ),
        )  # fmt: skip

    def _try_again(self, run: dict, retried: int, attempt: int) -> None:
        """Queue a new attempt with these counts, unless the batch was stopped or a count is too high."""
        batch = self._store.one("SELECT status, error FROM batches WHERE id = ?", (run["batch_id"],))
        if batch["status"] == "cancelled":
            self._store.execute("UPDATE runs SET error = 'Cancelled while it was running' WHERE id = ?", (run["id"],))
        elif batch["error"] is not None or retried > 1:
            pass
        elif attempt > MAX_ATTEMPTS:
            self._store.execute(
                "UPDATE runs SET error = error || ? WHERE id = ?",
                (f". Given up after {MAX_ATTEMPTS} attempts", run["id"]),
            )
        else:
            self._store.execute(
                "INSERT INTO runs (id, batch_id, folder_id, version_id, case_id, case_version, model, try_no, kind, "
                "template_hash, status, retried, attempt) SELECT ?, batch_id, folder_id, version_id, case_id, "
                "case_version, model, try_no, kind, template_hash, 'queued', ?, ? FROM runs WHERE id = ?",
                (new_run_id(), retried, attempt, run["id"]),
            )
        _finish_batch(self._store, run["batch_id"])

    # --- the rate limit

    def _is_waiting(self) -> bool:
        """Also ends the wait when its time has come."""
        self._store.execute("UPDATE rate_limit SET until = NULL WHERE until <= ?", (self._clock(),))
        return self._store.one("SELECT until FROM rate_limit")["until"] is not None

    def _note_limit(self, batch_id: int, resets_at: float | None) -> None:
        self._store.execute("UPDATE batches SET one_at_a_time = 1 WHERE id = ?", (batch_id,))
        limit, time = self._store.one("SELECT until, wait_s FROM rate_limit"), self._clock()
        until, wait_s = limit["until"] or 0, limit["wait_s"]
        if resets_at and resets_at > time:
            until = max(until, resets_at)
        elif until <= time:  # else it's the same limit, met by a run that started before the wait
            wait_s = min(max(FIRST_WAIT_S, 2 * wait_s), LONGEST_WAIT_S)
            until = time + wait_s
        self._store.execute("UPDATE rate_limit SET until = ?, wait_s = ?", (until, wait_s))

    def _note_success(self) -> None:
        self._store.execute("UPDATE rate_limit SET wait_s = 0")

    # --- what was left behind

    def abandoned(self, active: set[str]) -> list[dict]:
        """Left `running` or half graded by dead processes, ended workers, or this worker outside its `active` runs."""
        rows = self._store.all("SELECT * FROM runs WHERE owner IS NOT NULL")
        lost = [row for row in rows if row["owner"] == self._owner and row["id"] not in active]
        others = [row for row in rows if row["owner"] != self._owner]
        if others and self._start and claude_cli.process_start(self._pid) == self._start:
            # If even this process weren't found, the list of processes would prove nothing.
            alive = {owner for owner in {row["owner"] for row in others} if self._is_alive(owner)}
            lost += [row for row in others if row["owner"] not in alive]
        return lost

    def _is_alive(self, owner: str) -> bool:
        _, pid, start = owner.split(" ", 2)
        if (int(pid), start) == (self._pid, self._start):
            return owner in _working
        return claude_cli.process_start(int(pid)) == start

    def take_back(self, run: dict, note: str = "") -> None:
        """Put abandoned work back in the queue: the run, or only its grading. Not without end."""
        with self._store.transaction():
            same = "SELECT 1 FROM runs WHERE id = ? AND owner = ? AND status = ?"
            if not self._store.one(same, (run["id"], run["owner"], run["status"])):
                return  # another worker was faster
            if run["status"] == "running":
                self._store.execute(
                    "UPDATE runs SET owner = NULL, status = 'infra_error', error = ? WHERE id = ?",
                    (valid_text("evalcore stopped during this run" + note), run["id"]),
                )
                by_us = run["owner"] == self._owner  # then it's a failure like any other
                self._try_again(run, run["retried"] + by_us, run["attempt"] + 1)
                return
            lost = run["gradings_lost"] + 1
            self._store.execute("UPDATE runs SET owner = NULL, gradings_lost = ? WHERE id = ?", (lost, run["id"]))
            if lost >= MAX_GRADINGS_LOST:
                self.graded(run, f"the run could not be graded, {lost} times without a result")


def valid_text(text: str | None) -> str | None:
    """Models can write half an emoji, which isn't valid text, so SQLite refuses it."""
    return text and text.encode(errors="replace").decode()


def without_grading_problem(error: str | None) -> str | None:
    """What a run's `error` says about the agent, without what `graded` added."""
    agents, added, _ = (error or "").partition(GRADING_FAILED)
    return (agents.removesuffix(". ") if added else agents) or None


def new_run_id() -> str:
    return uuid.uuid4().hex
