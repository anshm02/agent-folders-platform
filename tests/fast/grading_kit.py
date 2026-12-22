"""Finished runs and a fake AI grader, for the tests of `grading.py` and `results.py`.

`Lab` queues batches with the real `jobs.start_batch` and then fills in what came of each try, so no agent runs.
"""

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_programs import fake_claude
from handrun_kit import Session
from run_dirs import answering, call, make_run, skill, write_rows
from sample_folder import MODEL, case_doc, json_lines, wait_for

from evalcore import cases, folders, jobs
from evalcore.runqueue import new_run_id
from evalcore.store import now

QUOTE = "The wire fee was booked twice"
REPORT = f"# Breaks\n\n{QUOTE}, on Monday and on Tuesday.\n"
RESETS_AT = 1_797_934_800

USED = {"id": "used", "text": "Uses the skill", "kind": "rule", "stage": "pull",
        "rule": {"type": "skill_used", "any_of": ["gl-recon"]}}  # fmt: skip
CAUSE = {"id": "cause", "text": "Names the duplicate fee", "kind": "ai", "stage": "trace",
         "instructions": "Look in the report."}  # fmt: skip
POLITE = {"id": "polite", "text": "Is polite to the controller", "kind": "ai", "instructions": "A greeting is enough."}
WROTE_REPORT = {"id": "report", "text": "Writes the report", "kind": "rule",
                "rule": {"type": "file_exists", "path": "report.md"}}  # fmt: skip
STAGES = [
    {"id": "pull", "title": "Pull balances", "match": {"tools": ["mcp__internal-gl__*"]}},
    {"id": "trace", "title": "Trace causes", "match": {"files": ["*report*"]}},
]
SUMMARY = {
    "context": "The cash account had one break.",
    "task": "The agent had to name its cause.",
    "action": "It wrote a report without a cause.",
    "result": "The controller can't tell what to fix.",
}


# --- the AI grader ------------------------------------------------------------------------


class FakeGrader:
    """The fake `claude` that the AI grader asks. The agent has a script and a log of its own, in `Sample`."""

    def __init__(self, folder: Path):
        folder.mkdir()
        self.log, self.rules, self.binary = folder / "calls.jsonl", folder / "script.json", fake_claude(folder)
        self.answers()

    def answers(self, *rules):
        """The first rule that fits a question and isn't used up answers it. Clears the log."""
        self.rules.write_text(json.dumps(rules))
        Path(f"{self.rules}.uses.json").unlink(missing_ok=True)
        self.log.unlink(missing_ok=True)

    def replays(self, name, *events):
        """Stores a stream for a rule's `stream`."""
        (self.rules.parent / name).write_text("".join(json.dumps(event) + "\n" for event in events))
        return name

    @property
    def calls(self):
        return json_lines(self.log)


def asked_for(criterion_id):
    """Fits the question about this criterion."""
    return {"when": {"prompt_contains": f'<criterion id="{criterion_id}">'}}


def says(criterion_id, verdict, reason="Because of the report.", quote=QUOTE, **rule):
    answer = {"criterion_id": criterion_id, "findings": "The report, first line.", "verdict": verdict,
              "reason": reason, "quotes": [quote]}  # fmt: skip
    return {**asked_for(criterion_id), "structured": answer, **rule}


ASKED_FOR_SUMMARY = {"when": {"prompt_contains": "<failed_checks>"}}
EXPLAINS = {**ASKED_FOR_SUMMARY, "structured": SUMMARY}
OUT_OF_ORDER = {"stderr": "the grader is out of order", "exit_code": 1}
LIMITED = {"rate_limited": True, "resets_at": RESETS_AT}


# --- what came of a try -------------------------------------------------------------------


def tried(status="done", grades=None, **row):
    return {"status": status, "grades": grades or {}, "row": row}


def passed(**row):
    return tried(grades={"used": "passed", "cause": "passed"}, **row)


def failed(**row):
    return tried(grades={"used": "passed", "cause": "failed"}, **row)


def not_graded(why="Not logged in"):
    """What the worker leaves behind when `grade_run` raises."""
    return tried(error=f"Grading failed: {why}")


def infra(error="Rate limit: no answer", **row):
    return tried("infra_error", error=error, **row)


QUEUED, RUNNING = tried("queued"), tried("running")


class Lab:
    def __init__(self, sample):
        self.sample, self.store = sample, sample.store
        folder = folders.get(self.store, "gl-reconciler")
        config = json.dumps({**folder["config"], "stages": STAGES})
        self.store.execute("UPDATE folders SET config_json = ? WHERE id = ?", (config, folder["id"]))

    @property
    def version(self):
        return self.sample.version()["id"]

    def new_version(self):
        """Edits the folder. Returns the id of the version before and of the new one."""
        before = self.version
        policy = self.sample.source / "assets" / "policy.txt"
        policy.write_text(policy.read_text() + "One more line.\n")
        folders.scan(self.store, "gl-reconciler")
        assert self.version != before
        return before, self.version

    def case(self, slug, criteria=(USED, CAUSE), **changes):
        return self.sample.add_case(slug, criteria=list(criteria), **changes)

    def edit(self, case_id, **changes):
        doc = {**cases.get(self.store, case_id)["doc"], **changes}
        cases.save(self.store, "gl-reconciler", doc, source="hand", case_id=case_id)

    # --- runs with their grades already in the database

    def batch(self, tries, *, model=MODEL, version=None):
        """`tries` is {case id: [what came of try 1, of try 2, ...]}, as many for each. Returns the batch's id."""
        [count] = {len(outcomes) for outcomes in tries.values()}
        batch = jobs.start_batch(
            self.store, "gl-reconciler", version or self.version, list(tries), [model], count, "all"
        )
        for run in self.runs(batch):
            self.finish(run, tries[run["case_id"]][run["try_no"] - 1])
        return batch

    def runs(self, batch):
        return self.store.all("SELECT * FROM runs WHERE batch_id = ? ORDER BY case_id, try_no, rowid", (batch,))

    def run_of(self, batch, case_id):
        """The only run of a test in this batch."""
        [run] = [run for run in self.runs(batch) if run["case_id"] == case_id]
        return run["id"]

    def finish(self, run, outcome):
        ended = outcome["status"] in ("done", "error")
        row = {
            "status": outcome["status"], "cost_usd": 0.02 if ended else None, "duration_ms": 1000 if ended else None,
            "graded_at": now() if ended else None, **outcome["row"],
        }  # fmt: skip
        changes = ", ".join(f"{name} = ?" for name in row)
        self.store.execute(f"UPDATE runs SET {changes} WHERE id = ?", (*row.values(), run["id"]))
        self.write_meta(run)
        for criterion_id, verdict in outcome["grades"].items():
            self.add_grade(run["id"], criterion_id, verdict)

    def write_meta(self, run):
        folder = self.store.path("runs", run["id"])
        folder.mkdir(parents=True, exist_ok=True)
        template = {"name": "shop", "hash": run["template_hash"]} if run["template_hash"] else None
        (folder / "meta.json").write_text(json.dumps({"run_id": run["id"], "template": template}))

    def try_again(self, run_id, outcome):
        """A second attempt of the same try, as the worker makes one after an infrastructure error."""
        new = new_run_id()
        columns = "batch_id, folder_id, version_id, case_id, case_version, model, try_no, kind, template_hash"
        self.store.execute(
            f"INSERT INTO runs (id, status, retried, {columns}) "
            f"SELECT ?, 'queued', 1, {columns} FROM runs WHERE id = ?",
            (new, run_id),
        )
        self.finish(self.store.one("SELECT * FROM runs WHERE id = ?", (new,)), outcome)
        return new

    def hand_run(self, title):
        """A run from a person's own session: it belongs to no test."""
        run_id = new_run_id()
        self.store.execute(
            "INSERT INTO runs (id, folder_id, version_id, model, kind, status, title) "
            "VALUES (?, 'gl-reconciler', ?, ?, 'hand', 'done', ?)",
            (run_id, self.version, MODEL, title),
        )
        return run_id

    def add_grade(self, run_id, criterion_id, verdict, *, version="v1", verified=True, current=1):
        """A rule's grade for the criteria `used` and `report`, the AI grader's for any other."""
        rule = criterion_id in ("used", "report")
        evidence = [{"quote": QUOTE, "where": "report.md", "verified": verified, "context": QUOTE}]
        return self.store.execute(
            "INSERT INTO grades (run_id, criterion_id, kind, verdict, reason, evidence_json, stage, grader_version, "
            "created_at, is_current) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)",
            (
                run_id, criterion_id, "rule" if rule else "ai", verdict, f"It {verdict}.", json.dumps(evidence),
                None if rule else version, now(), current,
            ),
        ).lastrowid  # fmt: skip

    # --- runs with their files, to be graded

    def finished_run(self, criteria=(USED, CAUSE), *, slug="november", status="done", error=None, wrote=True):
        """A new test and its one run, not graded yet. The agent used the skill, and `wrote` the report or not."""
        case_id = self.case(slug, criteria)
        batch = self.batch({case_id: [tried(status, error=error, graded_at=None)]})
        run_id = self.run_of(batch, case_id)
        folder = self.store.path("runs", run_id)
        (folder / "meta.json").unlink()
        write = answering(call("Write", file_path="report.md", content=REPORT), "File created")
        make_run(
            folder, skill("gl:gl-recon"), *([write] if wrote else []),
            prompt=case_doc(slug)["prompt"], final="I looked at the account.",
            work={"report.md": REPORT} if wrote else {},
        )  # fmt: skip
        return run_id

    def finished_hand_run(self, prompt, *, wrote=True):
        """A person's own session as `ingest` stores it. The agent used the skill, and `wrote` the report or not."""
        run_id = self.hand_run("Reconcile Monday")
        folder, project = self.store.path("runs", run_id), self.sample.root / "project"
        (folder / "after").mkdir(parents=True)
        session = Session(SimpleNamespace(home=self.sample.root), "a-session", project)
        session.user(prompt).skill("gl:gl-recon", self.sample.source / "skills" / "gl-recon")
        if wrote:
            session.wrote(project / "report.md")
            (folder / "after" / "report.md").write_text(REPORT)
        write_rows(folder / "raw.jsonl", session.say("I looked at the account.").rows)
        (folder / "meta.json").write_text(json.dumps({"session_id": session.id, "cwd": str(project), "folders": []}))
        return run_id

    def note_check(self, run_id, case_id, version=1):
        """What `check_run` notes on a hand run, for tests that put the grades in the database themselves."""
        self.store.execute(
            "UPDATE runs SET checked_case_id = ?, checked_case_version = ? WHERE id = ?", (case_id, version, run_id)
        )

    # --- what is stored

    def grades(self, run_id, *, current=1):
        """{criterion id: verdict}, and proof that no criterion has two."""
        rows = self.rows(run_id, current=current)
        found = {row["criterion_id"]: row["verdict"] for row in rows}
        assert len(found) == len(rows), f"a criterion has two current grades: {rows}"
        return found

    def rows(self, run_id, *, current=1):
        return self.store.all("SELECT * FROM grades WHERE run_id = ? AND is_current = ? ORDER BY id", (run_id, current))

    def grade_id(self, run_id, criterion_id="cause"):
        [found] = [row["id"] for row in self.rows(run_id) if row["criterion_id"] == criterion_id]
        return found


def error_while_grading(ai, grade, meanwhile):
    """Calls `grade` in a thread and `meanwhile` as soon as the AI grader is asked. Returns what `grade` raised.

    The grader's answer needs a `sleep_s` that is long enough for `meanwhile`.
    """
    raised = []

    def work():
        try:
            grade()
        except Exception as error:
            raised.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    try:
        wait_for(lambda: ai.calls, "the grader is asked")
        meanwhile()
    finally:
        thread.join()
    return raised[0] if raised else None


@pytest.fixture
def lab(sample):
    return Lab(sample)


@pytest.fixture
def ai(sample, tmp_path, monkeypatch):
    """The fake `claude` for the grader only. `sample` comes first: it sets the same variable."""
    fake = FakeGrader(tmp_path / "fake grader")
    monkeypatch.setenv("EVALCORE_CLAUDE_BIN", str(fake.binary))
    return fake
