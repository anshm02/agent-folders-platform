"""Where a folder stands: connected, tests generated, reviewed, passed. And what to do next.

A test counts as passed only if every try passed that it had as it is now, with the folder as it is now. So a change to
the test or to the folder starts it over, and one failed try can't be made good by trying again.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from evalcore import approvals, background, cases, folders, jobs, results, runqueue, shown, starting
from evalcore.drafting import guide, suite
from evalcore.store import Store

ENOUGH_TRIES = 3  # before people rely on the agent
FIRST_TRIES = 1


class State(StrEnum):
    """Of one test."""

    TO_REVIEW = "to_review"
    REWRITING = "rewriting"
    NOT_RUN = "not_run"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"


class Next(StrEnum):
    """What the folder's page offers."""

    READING = "reading"
    READING_FAILED = "reading_failed"
    GENERATE = "generate"
    GENERATING = "generating"
    GENERATING_STOPPED = "generating_stopped"
    REVIEW = "review"
    REWRITING = "rewriting"
    RUN = "run"
    RUNNING = "running"
    FAILED = "failed"
    RUN_MORE = "run_more"
    READY = "ready"


REVIEWED = (State.NOT_RUN, State.RUNNING, State.PASSED, State.FAILED)


@dataclass
class Test:
    case: dict
    state: State
    tries: list[dict] = field(default_factory=list)  # from results.py, the oldest first
    order: int = 0  # among the tests of the folder and those that are still to be written
    problem: str | None = None  # why the last try gave no result

    __test__ = False  # pytest would take it for a test

    @property
    def id(self) -> int:
        return self.case["id"]

    @property
    def slug(self) -> str:
        return self.case["slug"]

    @property
    def title(self) -> str:
        return self.case["doc"]["title"]

    @property
    def group(self) -> str:
        return shown.group_of(self.case["doc"])

    @property
    def is_reviewed(self) -> bool:
        return self.state in REVIEWED

    @property
    def counted(self) -> int:
        return sum(one["result"] in ("passed", "failed") for one in self.tries)

    @property
    def passes(self) -> int:
        return sum(one["result"] == "passed" for one in self.tries)

    @property
    def failed_try(self) -> dict | None:
        """The newest one."""
        return next((one for one in reversed(self.tries) if one["result"] == "failed"), None)

    @property
    def shown_try(self) -> dict | None:
        """The one that tells most: a failed one, or else the newest with a result."""
        counted = [one for one in self.tries if one["result"] in ("passed", "failed")]
        return self.failed_try or (counted[-1] if counted else None)


@dataclass
class Standing:
    folder: dict
    guide: guide.Guide
    tests: list[Test]
    briefs: list[dict]  # tests that are still to be written
    next: Next
    problem: str | None = None  # why reading, generating or running stopped
    reading: str | None = None  # working | failed, if the guide is not about the folder as it is now
    reading_problem: str | None = None
    is_newer_on_disk: bool = False  # the folder on this computer was changed and nobody has looked yet
    waiting_until: float | None = None  # the usage limit, in seconds since 1970
    has_older_results: bool = False  # of another version of the folder
    tries_done: int = 0  # of what runs now
    tries_total: int = 0

    def having(self, *states: State) -> list[Test]:
        return [test for test in self.tests if test.state in states]

    @property
    def to_review(self) -> list[Test]:
        return self.having(State.TO_REVIEW)

    @property
    def reviewed(self) -> list[Test]:
        return self.having(*REVIEWED)

    @property
    def failed(self) -> list[Test]:
        return self.having(State.FAILED)

    @property
    def passed(self) -> list[Test]:
        return self.having(State.PASSED)

    @property
    def not_run(self) -> list[Test]:
        return self.having(State.NOT_RUN)

    @property
    def to_run(self) -> list[Test]:
        """Without a result yet, or whose last try gave none."""
        return [test for test in self.having(State.NOT_RUN, State.PASSED) if not test.counted or test.problem]

    @property
    def writing(self) -> list[dict]:
        return [brief for brief in self.briefs if brief["state"] == "writing"]

    @property
    def unfinished(self) -> list[dict]:
        """The briefs that nobody is writing: they failed or were stopped."""
        return [brief for brief in self.briefs if brief["state"] != "writing"]

    @property
    def total(self) -> int:
        """With the tests that are being written."""
        return len(self.tests) + len(self.briefs)

    def place_of(self, test: Test) -> int:
        """Its number among all tests, from 1. It stays the same while the others are written and reviewed."""
        return self.tests.index(test) + 1 + sum(brief["id"] < test.order for brief in self.briefs)

    @property
    def fewest_passes(self) -> int:
        """How many times every test has passed."""
        return min((test.passes for test in self.reviewed), default=0)

    @property
    def was_changed(self) -> bool:
        """The folder is newer than its last results."""
        return self.is_newer_on_disk or (self.has_older_results and not any(test.counted for test in self.tests))


def of(store: Store, folder_id: str) -> Standing:
    folder = folders.get(store, folder_id)
    version = folders.current_version(store, folder_id)
    model = model_of(store, folder_id)
    # The jobs before what they change, so that nothing is missed in between.
    reading = background.latest(store, guide.place(folder_id))
    generating = background.latest(store, suite.place(folder_id))
    briefs = suite.unwritten(store, folder_id)
    tries = results.all_tries(store, version["id"], model)
    places = suite.order(store, folder_id)
    tests = [_test(store, case, tries.get(case["id"], [])) for case in cases.in_use(store, folder_id)]
    for test in tests:
        test.order = places.get(test.id, 0)  # those that were there before any were generated come first
    tests.sort(key=lambda test: (test.order, test.id))
    older = store.one(
        "SELECT 1 FROM runs WHERE folder_id = ? AND version_id != ? AND kind = 'test' AND status = 'done' LIMIT 1",
        (folder_id, version["id"]),
    )
    standing = Standing(folder, guide.get(store, folder_id), tests, briefs, Next.READY, has_older_results=bool(older))
    if standing.guide.version_id != version["id"] and (reading or standing.guide.is_read):
        is_working = bool(reading) and reading["state"] == background.WORKING
        standing.reading = "working" if is_working else "failed"
        standing.reading_problem = reading["reason"] if reading and not is_working else None
    standing.next = _next(standing, generating)
    if standing.next in (Next.RUN_MORE, Next.READY) and _is_newer_on_disk(folder, version):
        standing.is_newer_on_disk, standing.next = True, Next.RUN
    _add_progress(store, standing, version)
    return standing


def _is_newer_on_disk(folder: dict, version: dict) -> bool:
    try:
        return Path(folder["path"]).is_dir() and folders.hash_folder(folder["path"]) != version["hash"]
    except OSError:
        return False


def model_of(store: Store, folder_id: str) -> str:
    """The one that the folder was tested with last."""
    last = store.one("SELECT model FROM runs WHERE folder_id = ? AND kind = 'test' ORDER BY rowid DESC LIMIT 1", (folder_id,))
    return last["model"] if last else starting.DEFAULT_MODEL


def _test(store: Store, case: dict, tries: list[dict]) -> Test:
    if case["status"] != "approved":
        return Test(case, State.REWRITING if approvals.is_being_rewritten(store, case["id"]) else State.TO_REVIEW)
    if any(one["pending"] for one in tries):
        return Test(case, State.RUNNING, tries)
    test = Test(case, State.NOT_RUN, tries)
    if test.failed_try:
        test.state = State.FAILED
    elif test.counted:
        test.state = State.PASSED
    if tries and tries[-1]["result"] in ("not_run", "not_graded"):
        test.problem = tries[-1]["reason"]
    return test


def _next(standing: Standing, generating: dict | None) -> Next:
    if not standing.tests and standing.reading and not generating:
        standing.problem = standing.reading_problem
        return Next.READING if standing.reading == "working" else Next.READING_FAILED
    if generating and generating["state"] == background.WORKING:
        return Next.GENERATING
    was_stopped = bool(generating) and generating["state"] != background.DONE
    if was_stopped or standing.unfinished:
        standing.problem = (generating["reason"] if was_stopped else None) or _first(standing.unfinished)
    if not standing.tests:
        if was_stopped or standing.unfinished:
            return Next.GENERATING_STOPPED
        return Next.GENERATING if standing.writing else Next.GENERATE
    if standing.having(State.RUNNING):
        return Next.RUNNING
    if was_stopped and any(brief["group_id"] for brief in standing.unfinished) and not standing.failed:
        return Next.GENERATING_STOPPED
    if standing.to_review:
        return Next.REVIEW
    if standing.having(State.REWRITING) or standing.writing:
        return Next.REWRITING
    if standing.failed:
        return Next.FAILED
    if standing.to_run:
        standing.problem = _first([vars(test) for test in standing.to_run])
        return Next.RUN
    if standing.unfinished:  # a test that somebody wanted is missing, so this is not the end
        return Next.GENERATING_STOPPED
    return Next.READY if standing.fewest_passes >= ENOUGH_TRIES else Next.RUN_MORE


def _first(some: list[dict]) -> str | None:
    return next((one["problem"] for one in some if one["problem"]), None)


def _add_progress(store: Store, standing: Standing, version: dict) -> None:
    for batch in results.open_batches(store, standing.folder["id"]):
        if batch["version_id"] != version["id"]:
            continue
        progress = jobs.progress(store, batch["id"])
        standing.tries_done += progress["done"]
        standing.tries_total += progress["total"]
        standing.waiting_until = progress["waiting_until"] or standing.waiting_until


def take_up_change(store: Store, folder_id: str) -> None:
    """After a new version was stored: what still runs on an older one ends, and the AI reads the new one."""
    with store.transaction():
        version = folders.current_version(store, folder_id)
        for batch in results.open_batches(store, folder_id):
            if batch["version_id"] != version["id"]:
                runqueue.cancel(store, batch["id"])
        guide.start(store, folder_id)


# --- running


def run(store: Store, folder_id: str) -> int:
    """Run what has no result yet, or else each test as often as it is missing to ENOUGH_TRIES. A test that failed is
    left alone, because another try wouldn't change that. Returns how many tests."""
    with store.transaction():
        needs = _needed(of(store, folder_id))
        _start(store, folder_id, needs)
        return sum(map(len, needs.values()))


def _needed(standing: Standing) -> dict[int, list[Test]]:
    """By number of tries, the tests that need them. Nothing while others run, which an older page may not know."""
    if standing.having(State.RUNNING):
        return {}
    needs = {}
    for test in standing.to_run or ([] if standing.failed else standing.passed):
        tries = max(1, ENOUGH_TRIES - test.counted) if test.counted else FIRST_TRIES
        if test.counted < ENOUGH_TRIES or test.problem:
            needs.setdefault(tries, []).append(test)
    return needs


def run_again(store: Store, folder_id: str) -> int:
    """All approved tests once more, after they all passed."""
    with store.transaction():
        tests = of(store, folder_id).reviewed
        _start(store, folder_id, {FIRST_TRIES: tests} if tests else {})
        return len(tests)


def _start(store: Store, folder_id: str, needs: dict[int, list[Test]]) -> None:
    version, model = folders.current_version(store, folder_id), model_of(store, folder_id)
    for tries, tests in needs.items():
        jobs.start_batch(store, folder_id, version["id"], [test.id for test in tests], [model], tries, "all")


def stop(store: Store, folder_id: str) -> None:
    for batch in results.open_batches(store, folder_id):
        runqueue.cancel(store, batch["id"])
