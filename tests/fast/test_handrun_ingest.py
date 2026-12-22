"""Inbox entries become runs. The entries come from the real hook."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
from grading_kit import CAUSE, EXPLAINS, USED, FakeGrader, error_while_grading, says
from handrun_kit import (  # noqa: F401 (fixtures)
    RECORDED_ID,
    SEALED,
    away_from_real_claude,
    child_env,
    hand,
    killed_hook,
    make_plugin,
    rows_of,
    skill_text,
    tree,
)  # fmt: skip
from sample_folder import case_doc, load, write

from evalcore import bundle, cases, folders, trace

GL_SKILL = "gl-reconciler:gl-recon"


@pytest.fixture
def ingest(hand):
    module = load("evalcore.handrun.ingest")
    return lambda: module.ingest(hand.store)


def runs(hand):
    return hand.store.all("SELECT * FROM runs ORDER BY session_id")


def versions(hand, folder_id="gl-reconciler"):
    return hand.store.all("SELECT * FROM folder_versions WHERE folder_id = ? ORDER BY number", (folder_id,))


def run_dir(hand, run):
    return hand.data / "runs" / run["id"]


def everything(hand):
    tables = ("runs", "folder_versions", "grades", "reviews", "failure_summaries")
    return {t: hand.store.all(f"SELECT * FROM {t}") for t in tables}, tree(hand.data / "runs")


# --- the run ---------------------------------------------------------------


def test_a_recorded_session_becomes_a_run(hand, ingest):
    event = hand.recorded()
    hand.run_hook(event)

    report = ingest()

    [run] = runs(hand)
    assert report == {"runs": [run["id"]], "problems": []}
    parsed = trace.parse(hand.data / "runs" / run["id"])
    expected = {
        "kind": "hand", "status": "done", "error": None, "folder_id": "gl-reconciler", "session_id": RECORDED_ID,
        "version_id": versions(hand)[0]["id"], "batch_id": None, "case_id": None, "try_no": None,
        "title": "Load the gl-recon skill. Then ask the gl-reconciler agent what its first workflow step is. Then w...",
        "model": "claude-haiku-5-5", "cli_version": "2.1.355", "cost_usd": 0.00393056, "duration_ms": 8644,
        "tokens_in": parsed.tokens_in, "tokens_out": parsed.tokens_out, "final_text": parsed.final_text,
    }  # fmt: skip
    assert {key: run[key] for key in expected} == expected
    assert run["tokens_in"] > 100_000 and run["tokens_out"] > 0
    assert run["started_at"][:19] == rows_of(Path(event["transcript_path"]))[0]["timestamp"][:19]
    assert len(versions(hand)) == 1


def test_the_stored_run_can_be_read_without_a_test(hand, ingest):
    hand.run_hook(hand.recorded())
    ingest()

    [run] = runs(hand)
    loaded = bundle.load(run_dir(hand, run), None)

    assert [step.kind for step in loaded.trace.steps][:2] == ["prompt", "skill"]
    assert "gl-reconciler:gl-reconciler" in {step.actor for step in loaded.trace.steps}  # the subagent's own steps
    assert set(loaded.files) == {"notes/answer.md"}
    assert "Pull balances" in loaded.outputs_text()
    assert loaded.cwd == str(hand.project)
    assert loaded.tool_calls == []


def test_the_title_of_a_slash_command_is_what_was_typed(hand, ingest):
    hand.fire(hand.session().slash(GL_SKILL, hand.skill_dir, "Reconcile November").say("Done."))
    ingest()

    assert runs(hand)[0]["title"] == f"/{GL_SKILL} Reconcile November"


def test_an_unknown_cost_is_empty_not_zero(hand, ingest):
    hand.fire(hand.used().say("Done."))
    ingest()

    [run] = runs(hand)
    assert run["cost_usd"] is None
    assert (run["tokens_in"], run["tokens_out"]) == (20, 10)


def test_an_interrupted_session_says_so(hand, ingest):
    hand.fire(hand.used().user("[Request interrupted by user]"))
    ingest()

    [run] = runs(hand)
    assert (run["status"], run["error"]) == ("error", "Interrupted by the user.")


def test_an_uncertain_folder_stays_uncertain_in_the_run(hand, ingest):
    hand.register(make_plugin(hand.tmp / "fork", body="The fork's way."), "fork")
    hand.fire(hand.session().user("Go").skill(GL_SKILL, "/gone/skills/gl-recon").say("Done."))
    ingest()

    [run] = runs(hand)
    named = json.loads((run_dir(hand, run) / "meta.json").read_text())["folders"]
    assert {f["folder_id"]: f["certain"] for f in named} == {"gl-reconciler": False, "fork": False}
    assert run["folder_id"] in ("gl-reconciler", "fork") and run["version_id"] is None


# --- the version of the folder ---------------------------------------------


def installed_copy(hand, body="Edited after installing."):
    copy = shutil.copytree(hand.folder, hand.home / ".claude" / "plugins" / "cache" / "gl-reconciler")
    return make_plugin(copy, body=body)


def use_copy(hand, copy):
    return hand.fire(hand.session().user("Go").skill(GL_SKILL, copy / "skills" / "gl-recon").say("Done."))


def test_an_installed_copy_that_differs_becomes_a_new_version(hand, ingest):
    copy = installed_copy(hand)
    use_copy(hand, copy)
    ingest()

    [run] = runs(hand)
    first, second = versions(hand)
    assert (second["number"], second["hash"]) == (2, folders.hash_folder(copy))
    assert run["version_id"] == second["id"]
    assert folders.hash_folder(hand.data / "versions" / second["hash"]) == second["hash"]


def test_an_older_version_that_is_known_is_used_again(hand, ingest):
    copy = shutil.copytree(hand.folder, hand.home / "copy")
    make_plugin(hand.folder, body="Changed since.")
    folders.scan(hand.store, "gl-reconciler")
    use_copy(hand, copy)
    ingest()

    first, _second = versions(hand)
    assert runs(hand)[0]["version_id"] == first["id"]


@pytest.mark.parametrize("change", [shutil.rmtree, lambda copy: make_plugin(copy, body="Updated again.")])
def test_a_copy_that_is_gone_or_changed_since_gives_no_version(hand, ingest, change):
    copy = installed_copy(hand)
    use_copy(hand, copy)
    change(copy)
    ingest()

    [run] = runs(hand)
    assert run["version_id"] is None  # rather than one that isn't what ran
    assert len(versions(hand)) == 1


def test_one_skill_installed_by_itself_does_not_become_a_version_of_the_plugin(hand, ingest):
    copy = shutil.copytree(hand.skill_dir, hand.home / ".claude" / "skills" / "gl-recon")
    hand.fire(hand.session().user("Go").skill("gl-recon", copy).say("Done."))
    ingest()

    assert [run["folder_id"] for run in runs(hand)] == ["gl-reconciler"]
    assert len(versions(hand)) == 1


def test_an_installed_copy_never_becomes_the_current_version(hand, ingest):
    def current():
        return folders.current_version(hand.store, "gl-reconciler")

    [first] = versions(hand)
    assert current() == first
    copy = installed_copy(hand)
    write(copy / "only-in-the-copy.md", "x")
    use_copy(hand, copy)
    ingest()
    assert len(versions(hand)) == 2
    assert current() == first

    assert folders.scan(hand.store, "gl-reconciler") is None  # the registered folder didn't change
    assert len(versions(hand)) == 2
    assert current() == first

    write(hand.folder / "rules.md", "New.\n")
    scanned = folders.scan(hand.store, "gl-reconciler")
    assert current() == scanned == versions(hand)[-1]
    assert (scanned["number"], scanned["hash"]) == (3, folders.hash_folder(hand.folder))
    assert json.loads(scanned["files_changed"]) == ["rules.md"]  # since the last scan, not since the copy


def test_the_registered_folder_can_become_what_a_copy_was(hand, ingest):
    copy = installed_copy(hand)
    use_copy(hand, copy)
    ingest()
    make_plugin(hand.folder, body="Edited after installing.")

    folders.scan(hand.store, "gl-reconciler")

    assert folders.current_version(hand.store, "gl-reconciler")["hash"] == folders.hash_folder(copy)


GO_ON = "What about the second break?"


def versions_of(hand, run):
    """The number of the run's version, and those of all versions that the session used."""
    [folder] = json.loads((run_dir(hand, run) / "meta.json").read_text())["folders"]
    numbers = {version["hash"]: version["number"] for version in versions(hand)}
    ids = {version["id"]: version["number"] for version in versions(hand)}
    return ids.get(run["version_id"]), [numbers.get(digest) for digest in folder["versions_used"]]


@pytest.fixture(params=["ingested in between", "not ingested in between"])
def in_between(request, ingest):
    return ingest if request.param == "ingested in between" else lambda: None


def test_editing_the_folder_does_not_change_which_version_was_used(hand, ingest, in_between):
    session = hand.used().say("Done.")
    hand.fire(session)
    in_between()
    make_plugin(hand.folder, body="Edited since.")

    hand.fire(session.user(GO_ON).say("A timing difference."), "SessionEnd")
    ingest()

    [run] = runs(hand)
    assert run["final_text"] == "A timing difference."
    assert versions_of(hand, run) == (1, [1])


def test_the_last_use_decides_and_all_versions_are_named(hand, ingest, in_between):
    session = hand.used().say("Done.")
    hand.fire(session)
    in_between()
    make_plugin(hand.folder, body="Edited since.")
    hand.fire(session.user(GO_ON).skill(GL_SKILL, hand.skill_dir).say("A timing difference."))
    in_between()
    hand.fire(session.user("Thanks.").say("You're welcome."), "SessionEnd")
    ingest()

    [run] = runs(hand)
    assert versions(hand)[-1]["hash"] == folders.hash_folder(hand.folder)
    assert versions_of(hand, run) == (2, [1, 2])


@pytest.mark.parametrize("used_again", [False, True])
def test_a_continued_run_has_the_version_of_its_last_use(hand, ingest, used_again):
    session = hand.used().say("Done.")
    hand.fire(session)
    ingest()
    [reviewed] = runs(hand)
    review(hand, reviewed)
    before = stored(hand, reviewed)
    make_plugin(hand.folder, body="Edited since.")

    session.user(GO_ON)
    if used_again:
        session.skill(GL_SKILL, hand.skill_dir)
    hand.fire(session.say("A timing difference."), "SessionEnd")
    [new] = ingest()["runs"]

    run = hand.store.one("SELECT * FROM runs WHERE id = ?", (new,))
    assert versions_of(hand, run) == ((2, [1, 2]) if used_again else (1, [1]))
    assert stored(hand, reviewed) == before


def edited(hand):
    write(hand.skill_dir / "SKILL.md", skill_text(body="Edited."))


def edited_with_an_old_date(hand):
    """As `cp -p` and unpacking do."""
    path = hand.skill_dir / "SKILL.md"
    before = path.stat()
    write(path, skill_text(body="Edited."))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def file_added(hand):
    write(hand.folder / "rules.md", "New.")


def file_removed(hand):
    (hand.folder / "agents" / "gl-reconciler.md").unlink()


@pytest.mark.parametrize("change", [edited, edited_with_an_old_date, file_added, file_removed])
def test_a_folder_that_changed_after_the_use_and_before_the_event_gives_no_version(hand, ingest, change):
    """The hook sees only the folder as it is now. Whether that is what was used can't be known any more."""
    session = hand.used()
    change(hand)
    hand.fire(session.say("Done."))
    ingest()

    [run] = runs(hand)
    assert versions_of(hand, run) == (None, [None])


def test_a_session_without_an_event_before_the_edit_gives_no_version(hand, ingest):
    session = hand.used().say("Done.")  # and then the terminal was closed
    edited(hand)

    hand.fire(session.user(GO_ON).say("A timing difference."), "SessionEnd")
    ingest()

    [run] = runs(hand)
    assert versions_of(hand, run) == (None, [None])


def test_a_forked_session_whose_use_came_before_an_edit_gives_no_version(hand, ingest):
    original = hand.used(id="original").say("Done.")
    hand.fire(original)
    ingest()
    edited(hand)
    fork = hand.session(id="fork")
    fork.rows = [{**row, "sessionId": "fork"} for row in original.rows]  # copied with ids and times
    fork.count = original.count

    hand.fire(fork.user(GO_ON).say("A timing difference."))
    ingest()

    found = {run["session_id"]: versions_of(hand, run) for run in runs(hand)}
    assert found == {"original": (1, [1]), "fork": (None, [None])}


def test_an_unknown_version_does_not_hide_the_ones_that_are_known(hand, ingest, in_between):
    session = hand.used().say("Done.")
    hand.fire(session)
    in_between()
    session.skill(GL_SKILL, hand.skill_dir)
    edited(hand)
    hand.fire(session.say("Done again."))
    in_between()
    ingest()
    [run] = runs(hand)
    assert versions_of(hand, run) == (None, [1, None])

    hand.fire(session.skill(GL_SKILL, hand.skill_dir).say("And again."))
    ingest()

    [run] = runs(hand)
    assert versions_of(hand, run) == (2, [1, None, 2])


def test_the_time_of_each_use_counts(hand, ingest):
    """Two uses in one turn, and an edit between them: only the second is sure."""
    session = hand.used()
    edited(hand)
    hand.fire(session.skill(GL_SKILL, hand.skill_dir).say("Done."))
    ingest()

    [run] = runs(hand)
    assert versions_of(hand, run) == (2, [None, 2])


def test_junk_in_the_folder_is_no_change(hand, ingest):
    junk = [hand.folder / ".DS_Store", hand.skill_dir / "__pycache__" / "check.pyc"]
    for path in junk:
        write(path, "old")
    session = hand.used()
    for path in junk:
        write(path, "new")
    hand.fire(session.say("Done."))
    ingest()

    [run] = runs(hand)
    assert versions_of(hand, run) == (1, [1])


def by_skill(hand, session):
    session.skill(GL_SKILL, hand.skill_dir)


def by_slash_command(hand, session):
    session.slash(GL_SKILL, hand.skill_dir)


@pytest.mark.parametrize("use", [by_skill, by_slash_command])
def test_a_use_that_is_gone_from_the_transcript_does_not_decide_the_version(hand, ingest, in_between, use):
    session = hand.session().user("Reconcile November.")
    use(hand, session)
    hand.fire(session.say("Done. " * 100))
    in_between()
    edited(hand)

    session.rows = [{"type": "summary", "summary": "Two breaks."}]  # compacted
    use(hand, session.user(GO_ON))
    hand.fire(session.say("A timing difference."))
    ingest()

    [run] = runs(hand)
    assert run["final_text"] == "A timing difference."  # shorter, but newer
    version, used = versions_of(hand, run)
    assert (version, used[-1]) == (2, 2)


@pytest.mark.parametrize("use", [by_skill, by_slash_command])
def test_after_a_rewind_the_last_use_that_is_left_decides(hand, ingest, in_between, use):
    session = hand.session().user("Reconcile November.")
    use(hand, session)
    hand.fire(session.say("Done."))
    in_between()
    kept = list(session.rows)
    edited(hand)
    use(hand, session.user(GO_ON))
    hand.fire(session.say("A timing difference."))
    in_between()

    session.rows = kept
    hand.fire(session.user("Thanks."))
    hand.fire(session.say("You're welcome."))
    ingest()

    [run] = runs(hand)
    assert run["final_text"] == "You're welcome."
    assert versions_of(hand, run)[0] == 1


# --- the same session again ------------------------------------------------


def grade(hand, run):
    made = hand.store.execute(
        "INSERT INTO grades (run_id, criterion_id, kind, verdict, created_at) VALUES (?, 'c', 'ai', 'passed', 't')",
        (run["id"],),
    )
    hand.store.execute("INSERT INTO failure_summaries (run_id, context) VALUES (?, 'x')", (run["id"],))
    return made.lastrowid


def review(hand, run):
    """Grades the run, then a person disagrees."""
    hand.store.execute(
        "INSERT INTO reviews (grade_id, run_id, criterion_id, ai_verdict, human_verdict, agrees, created_at) "
        "VALUES (?, ?, 'c', 'passed', 'failed', 0, 't')",
        (grade(hand, run), run["id"]),
    )


def stored(hand, run):
    """The run's row and files, to see whether anything about it changed."""
    return hand.store.one("SELECT * FROM runs WHERE id = ?", (run["id"],)), tree(run_dir(hand, run))


def judgements(hand, run):
    id = (run["id"],)
    return [
        len(hand.store.all("SELECT id FROM grades WHERE run_id = ? AND is_current = 1", id)),
        len(hand.store.all("SELECT id FROM reviews WHERE run_id = ?", id)),
        len(hand.store.all("SELECT run_id FROM failure_summaries WHERE run_id = ?", id)),
    ]


def test_ingesting_twice_changes_nothing(hand, ingest):
    hand.run_hook(hand.recorded())
    ingest()
    before = everything(hand)

    assert ingest() == {"runs": [], "problems": []}
    assert everything(hand) == before


def test_a_session_that_went_on_updates_its_run(hand, ingest):
    session = hand.used().write("draft.md").say("First answer.")
    hand.fire(session)
    ingest()
    [first] = runs(hand)
    (hand.project / "draft.md").unlink()

    hand.fire(session.user("And December?").write("final.md").say("Second answer.").cost(0.25), "SessionEnd")
    assert ingest() == {"runs": [first["id"]], "problems": []}

    [run] = runs(hand)
    assert (run["id"], run["title"]) == (first["id"], "Reconcile November.")
    assert (run["final_text"], run["cost_usd"]) == ("Second answer.", 0.25)
    assert set(bundle.load(run_dir(hand, run), None).files) == {"final.md"}
    assert [p.name for p in (hand.data / "runs").iterdir()] == [run["id"]]


def test_the_same_content_again_keeps_the_grades_and_reviews(hand, ingest):
    session = hand.used().write("report.md").say("Done.")
    hand.fire(session)
    ingest()
    [run] = runs(hand)
    review(hand, run)

    hand.fire(session, "SessionEnd")
    ingest()

    assert [r["id"] for r in runs(hand)] == [run["id"]]
    assert judgements(hand, run) == [1, 1, 1]


def go_on(hand, session, change):
    if change == "another answer":
        session.user("Look again.").say("There is a third break.")
    else:
        write(hand.project / "report.md", "Three breaks.\n")
    hand.fire(session, "SessionEnd")


CHANGES = pytest.mark.parametrize("change", ["another answer", "another file"])


@CHANGES
def test_other_content_drops_grades_that_nobody_reviewed(hand, ingest, change):
    session = hand.used().write("report.md").say("Done.")
    hand.fire(session)
    ingest()
    [run] = runs(hand)
    grade(hand, run)

    go_on(hand, session, change)
    ingest()

    assert [r["id"] for r in runs(hand)] == [run["id"]]
    assert judgements(hand, run) == [0, 0, 0]


@CHANGES
def test_a_reviewed_run_stays_and_the_session_goes_on_in_a_new_one(hand, ingest, change):
    session = hand.used().write("report.md").say("Done.")
    hand.fire(session)
    ingest()
    [reviewed] = runs(hand)
    review(hand, reviewed)
    before = stored(hand, reviewed)

    go_on(hand, session, change)
    report = ingest()

    assert stored(hand, reviewed) == before
    assert judgements(hand, reviewed) == [1, 1, 1]
    [new] = [run for run in runs(hand) if run["id"] != reviewed["id"]]
    assert report == {"runs": [new["id"]], "problems": []}
    assert (new["title"], new["session_id"], new["kind"]) == ("Reconcile November. (continued)", session.id, "hand")
    assert judgements(hand, new) == [0, 0, 0]
    loaded = bundle.load(run_dir(hand, new), None)
    if change == "another answer":
        assert new["final_text"] == "There is a third break."
    else:
        assert loaded.file_text("report.md") == "Three breaks.\n"


def check(hand, run):
    """Checks the run with a test, twice, so that there is an old set of grades too. Returns the test's id."""
    doc = case_doc("november", tools={})
    case = cases.save(hand.store, "gl-reconciler", doc, source="hand")["id"]
    for _ in range(2):
        load("evalcore.grading").check_run(hand.store, run["id"], case)
    return case


def check_of(hand, run_id):
    row = hand.store.one("SELECT * FROM runs WHERE id = ?", (run_id,))
    result = load("evalcore.results").run_result(hand.store, run_id)["result"]
    return row["checked_case_id"], row["checked_case_version"], result


@CHANGES
def test_other_content_drops_a_check_that_nobody_reviewed(hand, ingest, change):
    """Its grades were about work that is no longer what the run shows."""
    session = hand.used().write("report.md").say("Done.")
    hand.fire(session)
    ingest()
    [run] = runs(hand)
    case = check(hand, run)
    hand.fire(session, "SessionEnd")  # the same content again
    ingest()
    assert check_of(hand, run["id"]) == (case, 1, "passed")

    go_on(hand, session, change)
    ingest()

    assert [r["id"] for r in runs(hand)] == [run["id"]]
    assert check_of(hand, run["id"]) == (None, None, "not_checked")
    assert hand.store.all("SELECT * FROM grades") == [], "the replaced ones neither"


def test_a_session_that_goes_on_during_its_check_drops_the_new_grades(hand, ingest, monkeypatch):
    """They are about the session as it was, and the run already shows the new one."""
    answer = "I looked at the whole account."
    session = hand.used().say(answer)
    hand.fire(session)
    ingest()
    [run] = runs(hand)
    criteria = [{**USED, "stage": None}, {**CAUSE, "stage": None}]
    doc = case_doc("november", tools={}, criteria=criteria)
    case = cases.save(hand.store, "gl-reconciler", doc, source="hand")["id"]
    ai = FakeGrader(hand.tmp / "fake grader")
    monkeypatch.setenv("EVALCORE_CLAUDE_BIN", str(ai.binary))
    ai.answers(says("cause", "failed", quote=answer, sleep_s=2), EXPLAINS)

    def go_on():
        hand.fire(session.user("Go on.").say("There is a third break."))
        assert ingest()["runs"] == [run["id"]]

    check_run = load("evalcore.grading").check_run
    error = error_while_grading(ai, lambda: check_run(hand.store, run["id"], case), go_on)

    assert isinstance(error, ValueError), error
    assert hand.store.all("SELECT * FROM grades") == []
    assert check_of(hand, run["id"]) == (None, None, "not_checked")
    assert runs(hand)[0]["final_text"] == "There is a third break."


def test_a_reviewed_check_stays_and_the_continued_run_is_not_checked(hand, ingest):
    session = hand.used().say("One.")
    hand.fire(session)
    ingest()
    [first] = runs(hand)
    case = check(hand, first)
    [grade_id] = [row["id"] for row in hand.store.all("SELECT id FROM grades WHERE is_current")]
    load("evalcore.grading").review(hand.store, grade_id, True, "")

    hand.fire(session.user("Go on.").say("Two."))
    [second] = ingest()["runs"]

    assert second != first["id"]
    assert check_of(hand, first["id"]) == (case, 1, "passed")
    assert check_of(hand, second) == (None, None, "not_checked")


def test_a_continued_run_is_updated_until_it_is_reviewed_too(hand, ingest):
    session = hand.used().say("One.")
    hand.fire(session)
    ingest()
    [first] = runs(hand)
    review(hand, first)
    hand.fire(session.user("Go on.").say("Two."))
    [second] = ingest()["runs"]

    hand.fire(session.user("Go on.").say("Three."))
    assert ingest()["runs"] == [second]
    hand.fire(session)
    assert ingest()["runs"] == []  # the same content again

    review(hand, {"id": second})
    hand.fire(session.user("Go on.").say("Four."))
    [third] = ingest()["runs"]

    answers = {run["id"]: (run["final_text"], run["title"]) for run in runs(hand)}
    assert answers == {
        first["id"]: ("One.", "Reconcile November."),
        second: ("Three.", "Reconcile November. (continued)"),
        third: ("Four.", "Reconcile November. (continued)"),
    }


@pytest.mark.parametrize("reviewed", [True, False])
def test_a_cost_that_arrives_late_is_filled_in_and_nothing_else_changes(hand, ingest, reviewed):
    """Claude Code writes the cost row late, so the first Stop may not have it. It isn't something to grade."""
    session = hand.used().say("Done.")
    hand.fire(session)
    ingest()
    [run] = runs(hand)
    (review if reviewed else grade)(hand, run)
    before = judgements(hand, run)
    assert run["cost_usd"] is None

    hand.fire(session.cost(0.25), "SessionEnd")
    ingest()

    [after] = runs(hand)
    assert (after["id"], after["cost_usd"], after["title"]) == (run["id"], 0.25, run["title"])
    assert judgements(hand, run) == before


@CHANGES
@pytest.mark.parametrize("judge", [grade, review])
def test_an_older_event_that_arrives_after_the_newer_one_was_ingested(hand, ingest, judge, change):
    session = hand.used().write("report.md").say("Done.")
    older = shutil.move(hand.fire(session), hand.tmp / "older")  # its hook was slower
    go_on(hand, session, change)
    ingest()
    [run] = runs(hand)
    judge(hand, run)
    before, judged = stored(hand, run), judgements(hand, run)

    shutil.move(older, hand.inbox / session.id)
    assert ingest() == {"runs": [], "problems": []}

    assert [r["id"] for r in runs(hand)] == [run["id"]]
    assert stored(hand, run) == before and judgements(hand, run) == judged
    assert list(hand.inbox.iterdir()) == []


def test_an_entry_that_a_killed_hook_had_moved_away_is_ingested(hand, ingest):
    killed_hook(hand.inbox, hand.fire(hand.used().say("Done.")), minutes=11)

    report = ingest()

    [run] = runs(hand)
    assert report == {"runs": [run["id"]], "problems": []}
    assert run["final_text"] == "Done."
    assert list(hand.inbox.iterdir()) == []


# --- when the database fails -----------------------------------------------


@pytest.fixture
def commit_fails_once(hand, monkeypatch):
    """The first transaction that changes a run or its grades is rolled back at its end, as when the disk is full."""

    def rows():
        return runs(hand), hand.store.all("SELECT * FROM grades")

    def start():
        real, failed = hand.store.transaction, []

        @contextmanager
        def transaction():
            before = rows()
            with real():
                yield
                if rows() != before and not failed:
                    failed.append(True)
                    raise sqlite3.OperationalError("database or disk is full")

        monkeypatch.setattr(hand.store, "transaction", transaction)
        return failed

    return start


def run_folders(hand):
    return sorted(p.name for p in (hand.data / "runs").glob("*"))


def test_a_new_run_is_not_lost_when_the_commit_fails(hand, ingest, commit_fails_once):
    hand.fire(hand.used().write("report.md").say("Done."))
    failed = commit_fails_once()

    report = ingest()
    assert failed and report["runs"] == [] and len(report["problems"]) == 1
    assert runs(hand) == [] and run_folders(hand) == []

    report = ingest()
    [run] = runs(hand)
    assert report == {"runs": [run["id"]], "problems": []}
    assert run_folders(hand) == [run["id"]]
    assert run["final_text"] == "Done."
    assert set(bundle.load(run_dir(hand, run), None).files) == {"report.md"}


@CHANGES
def test_an_update_is_not_lost_when_the_commit_fails(hand, ingest, commit_fails_once, change):
    session = hand.used().write("report.md").say("Done.")
    hand.fire(session)
    ingest()
    [run] = runs(hand)
    grade(hand, run)
    before = stored(hand, run)
    go_on(hand, session, change)
    failed = commit_fails_once()

    report = ingest()
    assert failed and report["runs"] == [] and len(report["problems"]) == 1
    assert stored(hand, run) == before  # the row and the files still belong together
    assert judgements(hand, run) == [1, 0, 1]
    assert run_folders(hand) == [run["id"]]

    assert ingest() == {"runs": [run["id"]], "problems": []}
    assert judgements(hand, run) == [0, 0, 0]
    assert run_folders(hand) == [run["id"]]
    [after] = runs(hand)
    if change == "another answer":
        assert after["final_text"] == "There is a third break."
    else:
        assert bundle.load(run_dir(hand, after), None).file_text("report.md") == "Three breaks.\n"


CRASH_AFTER_COMMIT = """
import os, sys
from contextlib import contextmanager
from evalcore.handrun.ingest import ingest
from evalcore.store import Store

store, depth = Store(sys.argv[1]), 0
real, before = store.transaction, store.all("SELECT * FROM runs")

@contextmanager
def transaction():
    global depth
    depth += 1
    with real():
        yield
    depth -= 1
    if depth == 0 and store.all("SELECT * FROM runs") != before:
        os._exit(9)

store.transaction = transaction
ingest(store)
"""


@pytest.mark.parametrize("used_again", [False, True])
def test_a_crash_right_after_the_commit_does_not_change_a_continued_run(hand, ingest, used_again):
    session = hand.used().say("Done.")
    hand.fire(session)
    ingest()
    [reviewed] = runs(hand)
    review(hand, reviewed)
    before = stored(hand, reviewed)
    edited(hand)
    session.user(GO_ON)
    if used_again:
        session.skill(GL_SKILL, hand.skill_dir)
    hand.fire(session.say("A timing difference."), "SessionEnd")

    crashed = subprocess.run(
        [*SEALED, sys.executable, "-c", CRASH_AFTER_COMMIT, str(hand.data)], capture_output=True, text=True,
        env=child_env(hand.home), timeout=60,
    )  # fmt: skip
    assert crashed.returncode == 9, crashed.stderr
    [committed] = [run for run in runs(hand) if run["id"] != reviewed["id"]]
    ingest()

    [new] = [run for run in runs(hand) if run["id"] != reviewed["id"]]
    assert new == committed
    assert new["title"] == "Reconcile November. (continued)"
    assert versions_of(hand, new) == ((2, [1, 2]) if used_again else (1, [1]))
    assert bundle.load(run_dir(hand, new), None).trace.final_text == "A timing difference."
    assert stored(hand, reviewed) == before
    assert run_folders(hand) == sorted([reviewed["id"], new["id"]])


def test_a_review_that_arrives_at_the_last_moment_is_respected(hand, ingest, monkeypatch):
    session = hand.used().write("report.md").say("Done.")
    hand.fire(session)
    ingest()
    [run] = runs(hand)
    before = stored(hand, run)
    go_on(hand, session, "another answer")
    real, reviewed = hand.store.transaction, []

    @contextmanager
    def transaction():
        if not reviewed:
            reviewed.append(True)
            review(hand, run)  # just before ingest gets the database to itself
        with real():
            yield

    monkeypatch.setattr(hand.store, "transaction", transaction)
    [new] = ingest()["runs"]

    assert reviewed and new != run["id"]
    assert stored(hand, run) == before
    assert judgements(hand, run) == [1, 1, 1]


def test_two_page_loads_at_once_make_one_run(hand, ingest):
    for id in ("one", "two", "three"):
        hand.fire(hand.used(id=id).write(f"{id}.md").say("Done."))
    failures = []
    ready = threading.Barrier(4)

    def load_page():
        ready.wait()
        try:
            failures.extend(ingest()["problems"])
        except Exception as error:
            failures.append(error)

    threads = [threading.Thread(target=load_page) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert failures == []
    assert [run["session_id"] for run in runs(hand)] == ["one", "three", "two"]
    assert sorted(p.name for p in (hand.data / "runs").iterdir()) == sorted(run["id"] for run in runs(hand))
    for run in runs(hand):
        assert f"{run['session_id']}.md" in bundle.load(run_dir(hand, run), None).files


# --- damaged entries -------------------------------------------------------


def no_meta(entry):
    (entry / "meta.json").unlink()


def broken_meta(entry):
    (entry / "meta.json").write_text('{"session_id": ')


def meta_of_another_shape(entry):
    (entry / "meta.json").write_text("[]")


def no_transcript(entry):
    (entry / "raw.jsonl").unlink()


def transcript_of_garbage(entry):
    (entry / "raw.jsonl").write_text("not json\n\x00\x01\n")


def folder_that_is_not_registered(entry):
    meta = json.loads((entry / "meta.json").read_text())
    meta["folders"][0]["folder_id"] = "unknown"
    (entry / "meta.json").write_text(json.dumps(meta))


@pytest.mark.parametrize(
    "damage",
    [no_meta, broken_meta, meta_of_another_shape, no_transcript, transcript_of_garbage, folder_that_is_not_registered],
)
def test_a_damaged_entry_is_reported_once_and_kept_aside(hand, ingest, damage):
    for id in ("a-good", "b-bad", "c-good"):
        entry = hand.fire(hand.used(id=id).write("report.md").say("Done."))
        if id == "b-bad":
            damage(entry)
            damaged = tree(entry)

    report = ingest()

    assert [run["session_id"] for run in runs(hand)] == ["a-good", "c-good"]
    assert sorted(report["runs"]) == sorted(p.name for p in (hand.data / "runs").iterdir())
    [problem] = report["problems"]
    assert problem["entry"] == "b-bad" and problem["reason"]
    assert not (hand.inbox / "b-bad").exists()
    assert tree(hand.data / "inbox_damaged" / "b-bad") == damaged
    assert ingest() == {"runs": [], "problems": []}


def test_a_session_can_be_damaged_twice_and_then_arrive(hand, ingest):
    session = hand.used().say("Done.")
    for _ in range(2):
        no_meta(hand.fire(session))
        assert len(ingest()["problems"]) == 1

    hand.fire(session)

    assert ingest()["problems"] == [] and len(runs(hand)) == 1


def test_an_entry_that_is_still_being_written_is_left_alone(hand, ingest):
    hand.fire(hand.used().say("Done."))
    half = write(hand.inbox / ".tmp-5b0c" / "raw.jsonl", '{"type":')  # temporary names start with a dot

    report = ingest()

    assert len(report["runs"]) == 1 and report["problems"] == []
    assert half.exists()


def test_without_an_inbox_there_is_nothing_to_do(hand, ingest):
    assert ingest() == {"runs": [], "problems": []}


# --- values that make no sense ------------------------------------------------------------


@pytest.mark.parametrize("started_at", ["garbage", "2026-13-45T10:00:00Z", "0001-01-01T00:00:00Z", 5, ["2026"], ""])
def test_an_unusable_start_is_stored_as_unknown(hand, ingest, started_at):
    entry = hand.fire(hand.used().say("Done.").cost(0.25))
    meta = json.loads((entry / "meta.json").read_text())
    (entry / "meta.json").write_text(json.dumps({**meta, "started_at": started_at}))

    assert ingest()["problems"] == []

    [run] = runs(hand)
    assert (run["started_at"], run["cost_usd"], run["duration_ms"]) == (None, 0.25, 9000)


@pytest.mark.parametrize(
    "value", ["lots", -5, float("nan"), float("inf"), [5], 10**400], ids=lambda value: str(value)[:9]
)
@pytest.mark.parametrize("field, column", [("totalCostUSD", "cost_usd"), ("totalDuration", "duration_ms")])
def test_an_unusable_cost_or_duration_is_stored_as_unknown(hand, ingest, field, column, value):
    session = hand.used().say("Done.").cost(0.25)
    session.rows[-1][field] = value
    hand.fire(session)

    assert ingest()["problems"] == []

    [run] = runs(hand)
    assert run[column] is None
    assert run["started_at"] and {run["cost_usd"], run["duration_ms"]} - {None} <= {0.25, 9000}


def test_a_session_whose_first_row_has_no_real_time_is_kept(hand, ingest):
    """The way an unusable start gets into the inbox."""
    session = hand.used().say("Done.")
    session.rows[0]["timestamp"] = "garbage"
    hand.fire(session)

    assert ingest()["problems"] == []

    [run] = runs(hand)
    assert run["final_text"] == "Done."
    assert run["started_at"] != "garbage"
