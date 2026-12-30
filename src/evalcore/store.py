"""SQLite plus plain files, all under one data directory."""

import fcntl
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS folders (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    description TEXT,
    layout TEXT NOT NULL,
    config_json TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS folder_versions (
    id INTEGER PRIMARY KEY,
    folder_id TEXT NOT NULL REFERENCES folders(id),
    number INTEGER NOT NULL,
    hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    note TEXT,
    files_changed TEXT,  -- JSON list of paths, compared with the folder's version before; empty for version 1
    from_copy INTEGER NOT NULL DEFAULT 0,  -- an installed copy that a session used, so never the current version
    UNIQUE (folder_id, number)
);
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY,
    folder_id TEXT NOT NULL REFERENCES folders(id),
    slug TEXT NOT NULL,
    status TEXT NOT NULL,
    source TEXT,
    source_ref TEXT,
    current_version INTEGER,
    approved_by TEXT,
    approved_at TEXT,
    UNIQUE (folder_id, slug)
);
CREATE TABLE IF NOT EXISTS case_versions (
    case_id INTEGER NOT NULL REFERENCES cases(id),
    version INTEGER NOT NULL,
    doc_json TEXT NOT NULL,
    hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (case_id, version)
);
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY,
    folder_id TEXT NOT NULL REFERENCES folders(id),
    version_id INTEGER NOT NULL REFERENCES folder_versions(id),
    models_json TEXT NOT NULL,
    tries INTEGER NOT NULL,
    selection TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    error TEXT,  -- why the whole batch stopped
    one_at_a_time INTEGER NOT NULL DEFAULT 0  -- set when it hits a rate limit
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY NOT NULL,  -- also the name of its directory in runs/
    batch_id INTEGER REFERENCES batches(id),
    folder_id TEXT NOT NULL REFERENCES folders(id),
    version_id INTEGER REFERENCES folder_versions(id),
    case_id INTEGER REFERENCES cases(id),
    case_version INTEGER,
    model TEXT,
    try_no INTEGER,
    kind TEXT NOT NULL CHECK (kind IN ('test', 'hand')),
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'error', 'infra_error')),
    started_at TEXT,
    duration_ms INTEGER,
    cost_usd REAL,
    tokens_in INTEGER,
    tokens_out INTEGER,
    cli_version TEXT,
    final_text TEXT,
    error TEXT,
    session_id TEXT,
    title TEXT,
    owner TEXT,  -- the worker and process that are running or grading it now
    template_hash TEXT,  -- of the test's workspace template when the batch was started
    retried INTEGER NOT NULL DEFAULT 0,  -- this attempt is the retry after an infrastructure error
    attempt INTEGER NOT NULL DEFAULT 1,  -- of this try, not counting rate limits and normal stops
    gradings_lost INTEGER NOT NULL DEFAULT 0,  -- how often a grading ended without a result
    graded_at TEXT,  -- when grading ended, also if it failed
    checked_case_id INTEGER REFERENCES cases(id),  -- hand runs only: the test that its grades come from
    checked_case_version INTEGER,
    revision TEXT  -- hand runs only: the hook event that the content is from, so new content has a new one
);
CREATE INDEX IF NOT EXISTS runs_by_version ON runs (version_id, case_id, model, batch_id);
CREATE INDEX IF NOT EXISTS runs_by_batch ON runs (batch_id);
-- One row, because the subscription's limit holds for every batch.
CREATE TABLE IF NOT EXISTS rate_limit (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    until REAL,  -- seconds since 1970; NULL when nothing waits
    wait_s INTEGER NOT NULL DEFAULT 0  -- the last wait, doubled each time until something succeeds
);
INSERT OR IGNORE INTO rate_limit (id) VALUES (1);
CREATE TABLE IF NOT EXISTS grades (
    id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    criterion_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('passed', 'failed')),
    reason TEXT,
    evidence_json TEXT,
    stage TEXT,
    grader_version TEXT,  -- from here to duration_ms only for the AI grader
    fingerprint TEXT,  -- of the grader's prompts, settings and code
    grader_model TEXT,
    findings TEXT,
    left_out TEXT,  -- JSON list: what the grader did not see
    cost_usd REAL,
    duration_ms INTEGER,
    created_at TEXT NOT NULL,
    is_current INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS grades_by_run ON grades (run_id);
-- One per grade. Of several about the same run and criterion, the newest counts.
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY,
    grade_id INTEGER REFERENCES grades(id),
    run_id TEXT NOT NULL REFERENCES runs(id),
    criterion_id TEXT NOT NULL,
    criterion_text TEXT,  -- as the person saw it: a review holds only for this wording
    ai_verdict TEXT,
    human_verdict TEXT NOT NULL,
    agrees INTEGER,
    why TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS failure_summaries (
    run_id TEXT PRIMARY KEY NOT NULL REFERENCES runs(id),
    context TEXT,
    task TEXT,
    action TEXT,
    result TEXT,
    error TEXT,  -- why there is no summary
    grader_version TEXT
);
-- What a page started and does not wait for. See background.py.
CREATE TABLE IF NOT EXISTS background_jobs (
    id INTEGER PRIMARY KEY,
    place TEXT NOT NULL,  -- where it was started. A place has one job at a time
    task TEXT NOT NULL,  -- what is being done, in words
    state TEXT NOT NULL CHECK (state IN ('working', 'done', 'failed', 'interrupted')),
    reason TEXT,  -- why it failed
    result_json TEXT,
    uses_json TEXT NOT NULL,  -- what no other job may work on meanwhile, such as the runs that are graded
    started_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE INDEX IF NOT EXISTS background_jobs_by_place ON background_jobs (place);
-- Forms that were accepted, so that sending one twice does its work once.
CREATE TABLE IF NOT EXISTS sent_forms (
    key TEXT PRIMARY KEY NOT NULL,  -- made when the form was opened
    content_hash TEXT NOT NULL,  -- of everything else in it
    leads_to TEXT NOT NULL,  -- the address that its answer led to
    notice_json TEXT,  -- what that page says about it
    sent_at TEXT NOT NULL
);
-- What a folder does, in plain words, as the AI read it. See guide.py.
CREATE TABLE IF NOT EXISTS guides (
    folder_id TEXT PRIMARY KEY NOT NULL REFERENCES folders(id),
    version_id INTEGER NOT NULL REFERENCES folder_versions(id),
    guide_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
-- Tests that were asked for: each is one situation, which becomes a test when it is written. See suite.py.
CREATE TABLE IF NOT EXISTS briefs (
    id INTEGER PRIMARY KEY,
    folder_id TEXT NOT NULL REFERENCES folders(id),
    job_id INTEGER,  -- of the background job that writes it
    group_id TEXT,
    title TEXT NOT NULL,
    situation TEXT NOT NULL,
    rule_json TEXT,  -- the sentence of the folder that it is about: {path, quote}
    case_id INTEGER,  -- the test that it became
    problem TEXT,  -- why it did not become one
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS briefs_by_folder ON briefs (folder_id);
-- Everything that people said about tests, for good. See approvals.py.
CREATE TABLE IF NOT EXISTS test_reviews (
    id INTEGER PRIMARY KEY,
    folder_id TEXT NOT NULL REFERENCES folders(id),
    case_id INTEGER NOT NULL,
    case_version INTEGER NOT NULL,
    person TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('approved', 'rewrite', 'removed', 'mark')),
    why TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS test_reviews_by_case ON test_reviews (case_id);
-- Somebody was asked to review tests, and opens them with a link that has the token.
CREATE TABLE IF NOT EXISTS review_requests (
    token TEXT PRIMARY KEY NOT NULL,
    folder_id TEXT NOT NULL REFERENCES folders(id),
    person TEXT NOT NULL,
    note TEXT,
    case_ids_json TEXT NOT NULL,
    asked_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY NOT NULL,
    value TEXT NOT NULL
);
"""


def now() -> str:
    """The current UTC time, as stored in every `*_at` column."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    """One connection shared by all threads, behind one lock."""

    def __init__(self, data_dir: str | Path):
        self.dir = Path(data_dir).absolute()
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._waiting: list[Callable[[bool], None]] = []  # for the end of the open transaction
        # isolation_level=None: each statement commits itself unless transaction() is open.
        self._db = sqlite3.connect(
            self.dir / "evalcore.db", timeout=30, isolation_level=None, check_same_thread=False
        )
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        # Switching to WAL fails if another thread or process is doing it too, whatever the timeout.
        with open(self.dir / "setup.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # released when the file closes
            self._db.execute("PRAGMA journal_mode = WAL")
            self._db.executescript(SCHEMA)

    def execute(self, sql: str, params=()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, params)

    def one(self, sql: str, params=()) -> dict | None:
        with self._lock:
            row = self._db.execute(sql, params).fetchone()
        return dict(row) if row else None

    def all(self, sql: str, params=()) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._db.execute(sql, params)]

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """All or nothing. Other threads wait; a nested transaction joins the outer one."""
        with self._lock:
            if self._db.in_transaction:
                yield
                return
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                self._tell_waiting(False)
                raise
            self._tell_waiting(True)

    def when_it_ends(self, act: Callable[[bool], None]) -> None:
        """Call `act` when the open transaction has ended, with whether it was committed."""
        self._waiting.append(act)

    def _tell_waiting(self, is_committed: bool) -> None:
        waiting, self._waiting = self._waiting, []
        for act in waiting:
            act(is_committed)

    def path(self, *parts: str) -> Path:
        """A path in the data directory. Refuses anything outside it."""
        path = self.dir.joinpath(*parts)
        if not path.resolve().is_relative_to(self.dir.resolve()):
            raise ValueError(f"Path leaves the data directory: {'/'.join(parts)}")
        return path
