"""The hook as Claude Code runs it: a process of its own that never disturbs the session."""

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest
from handrun_kit import (  # noqa: F401 (fixtures)
    EVENTS,
    LOG,
    RECORDED,
    RECORDED_ID,
    away_from_real_claude,
    child_env,
    hand,
    killed_hook,
    lock_held,
    make_plugin,
    rows_of,
    tree,
)  # fmt: skip
from sample_folder import write

from evalcore import trace

MB = 1024 * 1024


# --- what is stored --------------------------------------------------------


def test_a_recorded_session_is_stored_whole(hand):
    event = hand.recorded()
    hand.run_hook(event)

    entry = hand.inbox / RECORDED_ID
    rows = rows_of(Path(event["transcript_path"]))
    assert rows_of(entry / "raw.jsonl") == [row for row in rows if row["type"] != "system"]
    assert hand.meta(entry)["dropped_rows"] == {"system:stop_hook_summary": 2}
    assert tree(entry / "subagents").keys() == tree(RECORDED / "subagents").keys()
    assert [s.kind for s in trace.parse(entry).steps] == [s.kind for s in trace.parse(RECORDED).steps]
    assert (entry / "after" / "notes" / "answer.md").read_text().startswith("The first workflow step")
    assert hand.errors() == []


def test_the_entry_describes_the_session(hand):
    session = hand.used().say("Done.")
    meta = hand.meta(hand.fire(session))

    assert meta["session_id"] == "5b0c7d7e-1111-4222-8333-944455556666"
    assert meta["cwd"] == str(hand.project)
    assert meta["started_at"] == session.rows[0]["timestamp"]
    assert meta["ended_at"] == session.rows[-1]["timestamp"]
    assert meta["left_out"] == []


@pytest.mark.parametrize("event", EVENTS)
def test_every_installed_event_stores_the_session(hand, event):
    assert hand.matched(hand.fire(hand.used(), event)) == {"gl-reconciler": True}


def test_an_event_it_does_not_know_is_ignored(hand):
    hand.fire(hand.used(), "PreToolUse")

    assert not hand.inbox.exists() and hand.errors() == []


KEPT = [
    {"type": "system", "subtype": "task_notification", "tool_use_id": "t1", "status": "completed", "summary": "Done"},
    {"type": "agent-setting", "agentSetting": "gl-reconciler:gl-reconciler"},
    {"type": "cost-state", "totalCostUSD": 0.25},
    {"type": "summary", "summary": "Reconciled November"},
    {"type": "ai-title", "aiTitle": "November"},
    {"type": "custom-title", "customTitle": "Close"},
    {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "And December"}},
    {"type": "attachment", "attachment": {"type": "file", "filename": "ledger.csv", "content": "1000,4321.17"}},
]

PRIVATE = "kim@corp.example"  # made up
DROPPED = [
    ("session-owner", {"accountUuid": PRIVATE, "organizationUuid": PRIVATE}),
    ("api-request-blob", {"message": {"role": "user", "content": f"# userEmail\nThe address is {PRIVATE}."}}),
    ("api-request-shape", {"shape": PRIVATE}),
    ("api-request", {"body": PRIVATE}),
    ("api-request-route", {"route": PRIVATE}),
    ("derived-from", {"from": PRIVATE}),
    ("data-flow-records", {"records": [PRIVATE]}),
    ("atis-latch", {"value": PRIVATE}),
    ("queue-operation", {"content": PRIVATE}),
    ("last-prompt", {"lastPrompt": PRIVATE}),
    ("a-type-from-a-later-version", {"message": {"role": "user", "content": PRIVATE}}),
]
DROPPED_ATTACHMENTS = [
    "session_context", "credential_org", "prompt_snapshot", "environment", "skill_listing", "agent_listing_delta",
    "model", "date", "a_kind_from_a_later_version",
]  # fmt: skip
DROPPED_ROWS = {
    **{type: {"type": type, **fields} for type, fields in DROPPED},
    **{f"attachment:{t}": {"type": "attachment", "attachment": {"type": t, "content": PRIVATE}}
       for t in DROPPED_ATTACHMENTS},
    "attachment:unknown": {"type": "attachment", "attachment": PRIVATE},
    # The owner's other hooks, with their command lines and what they printed.
    "system:stop_hook_summary": {
        "type": "system", "subtype": "stop_hook_summary", "hookInfos": [{"command": f"notify --to {PRIVATE}"}],
    },
    "system:a_subtype_from_a_later_version": {
        "type": "system", "subtype": "a_subtype_from_a_later_version", "content": PRIVATE,
    },
    "system:unknown": {"type": "system", "content": PRIVATE},
    "unknown": {"content": PRIVATE},
}  # fmt: skip


@pytest.mark.parametrize("row", KEPT, ids=lambda row: row.get("attachment", row)["type"])
def test_rows_that_grading_needs_are_kept_as_they_are(hand, row):
    session = hand.used().agent("Explore")
    session.rows.insert(1, row)
    session.agents["a1"][1].insert(0, row)

    entry = hand.fire(session)

    assert rows_of(entry / "raw.jsonl") == session.rows
    assert rows_of(entry / "subagents" / "agent-a1.jsonl") == session.agents["a1"][1]
    assert hand.meta(entry)["dropped_rows"] == {}


@pytest.mark.parametrize("name", DROPPED_ROWS)
def test_every_other_row_is_dropped_and_counted(hand, name):
    """Real transcripts hold copies of whole requests, with the user's address, memory and CLAUDE.md."""
    session = hand.used().agent("Explore")
    kept, kept_inside = list(session.rows), list(session.agents["a1"][1])
    session.rows.insert(1, DROPPED_ROWS[name])
    session.rows.append(DROPPED_ROWS[name])
    session.agents["a1"][1].insert(0, DROPPED_ROWS[name])

    entry = hand.fire(session)

    assert rows_of(entry / "raw.jsonl") == kept
    assert rows_of(entry / "subagents" / "agent-a1.jsonl") == kept_inside
    assert PRIVATE.encode() not in b"".join(content or b"" for _, content in tree(entry).values())
    assert hand.meta(entry)["dropped_rows"] == {name: 3}


def test_a_kept_attachment_loses_its_rendered_copy(hand):
    row = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "And December"}}
    session = hand.used()
    session.rows.append({**row, "rendered": [{"content": PRIVATE}]})

    entry = hand.fire(session)

    assert rows_of(entry / "raw.jsonl")[-1] == row
    assert PRIVATE not in (entry / "raw.jsonl").read_text()


def test_an_email_address_in_the_conversation_stays(hand):
    entry = hand.fire(hand.used().user("Send it to ops@corp.example"))

    assert "ops@corp.example" in (entry / "raw.jsonl").read_text()


# --- the files the session wrote -------------------------------------------


def after(entry):
    return {name for name, (kind, _) in tree(entry / "after").items() if kind != "other"}


def left_out(hand, entry):
    return {item["path"]: item["reason"] for item in hand.meta(entry)["left_out"]}


def test_files_that_were_written_or_edited_are_kept_with_their_paths(hand):
    write(hand.project / "only-read.md", "x")
    write(hand.project / "not-allowed.md", "x")
    session = hand.used().write("out/report.md", "Two breaks.\n").write("ledger.csv", b"\xff\x00\x01", tool="Edit")
    session.write("book.ipynb", "{}", tool="NotebookEdit")
    session.call("Read", file_path=str(hand.project / "only-read.md"))
    session.call("Edit", file_path=str(hand.project / "not-allowed.md"), output="denied", is_error=True)
    session.agent("Explore", lambda sub: sub.write("by-subagent.md"))

    entry = hand.fire(session)

    assert after(entry) == {"out/report.md", "ledger.csv", "book.ipynb", "by-subagent.md"}
    assert (entry / "after" / "ledger.csv").read_bytes() == b"\xff\x00\x01"


def test_paths_are_relative_to_where_the_session_started(hand):
    """The agent may change folders, and the event then names the new one."""
    session = hand.used().write("report.md").save()

    hand.run_hook(hand.event(session.id, session.transcript, cwd=hand.project / "sub"))

    assert after(hand.inbox / session.id) == {"report.md"}
    assert hand.meta(hand.inbox / session.id)["cwd"] == str(hand.project)


def test_a_project_reached_through_a_link_is_still_the_project(hand):
    """Like /tmp on macOS, which is /private/tmp."""
    link = hand.tmp / "short"
    link.symlink_to(hand.project)
    session = hand.used(cwd=link).write("a.md")
    write(hand.project / "b.md", "x")

    assert after(hand.fire(session.wrote(hand.project / "b.md"))) == {"a.md", "b.md"}


def test_files_outside_the_project_are_kept_apart(hand):
    elsewhere = hand.tmp / "elsewhere" / "x.md"

    entry = hand.fire(hand.used().write(elsewhere).write("../../" + str(hand.tmp.name) + "/up.md"))

    assert after(entry) == {f"_outside{elsewhere}", f"_outside{hand.tmp}/up.md"}


def test_a_large_file_is_named_but_not_copied(hand):
    session = hand.used().write("fits.bin", b"x" * 5_000_000).write("large.bin", b"x" * (5 * MB + 1))

    entry = hand.fire(session)

    assert after(entry) == {"fits.bin"}
    assert left_out(hand, entry) == {str(hand.project / "large.bin"): "too_large"}


@pytest.mark.parametrize(
    "name",
    [".env", ".env.production", "certs/server.pem", "id_rsa", ".ssh/id_ed25519", "private.key", "credentials.json",
     ".aws/credentials", "SERVER.PEM", ".git-credentials", ".envrc", "prod.env", ".claude.json", ".ssh/config",
     ".ssh/keys/work/deploy", ".aws/config", ".kube/config", ".gnupg/pubring.kbx", ".claude/settings.json",
     ".claude/settings.local.json"],
)  # fmt: skip
def test_a_file_that_looks_like_credentials_is_named_but_not_copied(hand, name):
    harmless = {"keynotes-environment.md", ".claude/agents/notes.md", "settings.json"}
    session = hand.used().write(name, "hunter2-on-disk")
    for other in harmless:
        session.write(other)

    entry = hand.fire(session)

    assert after(entry) == harmless
    assert left_out(hand, entry) == {str(hand.project / name): "credentials"}
    assert not [name for name, (_, content) in tree(entry).items() if b"hunter2-on-disk" in (content or b"")]


def test_a_link_does_not_hide_that_a_folder_holds_credentials(hand):
    secret = write(hand.home / ".ssh" / "config", "hunter2-on-disk")
    (hand.project / "notes").symlink_to(secret.parent)

    entry = hand.fire(hand.used().wrote(hand.project / "notes" / "config"))

    assert after(entry) == set()
    assert left_out(hand, entry) == {str(hand.project / "notes" / "config"): "credentials"}


def test_all_files_together_stay_under_50_mb(hand):
    session = hand.used()
    names = {f"{n}.bin" for n in range(11)}
    for name in sorted(names):
        with open(hand.project / name, "wb") as file:
            file.truncate(5_000_000)
        session.wrote(hand.project / name)

    entry = hand.fire(session)

    kept = after(entry)
    shutil.rmtree(entry / "after")  # pytest keeps its folders for a while
    assert len(kept) == 10
    assert left_out(hand, entry) == {str(hand.project / name): "too_large" for name in names - kept}


def test_links_are_not_followed_out_of_the_project(hand):
    secret = write(hand.tmp / "private" / "secret.txt", "do-not-copy")
    (hand.project / "link.txt").symlink_to(secret)
    (hand.project / "folder").symlink_to(secret.parent)
    session = hand.used().wrote(hand.project / "link.txt").wrote(hand.project / "folder" / "secret.txt")
    subagents = session.agent("Explore").save().transcript.with_suffix("") / "subagents"
    (subagents / "agent-zz.jsonl").symlink_to(secret)

    entry = hand.fire(session)

    stored = tree(entry)
    assert not [name for name, (kind, _) in stored.items() if kind == "link"]
    # The second path really is a file outside the project, so it may be kept there and nowhere else.
    places = {name for name, (_, content) in stored.items() if b"do-not-copy" in (content or b"")}
    assert places <= {f"after/_outside{secret}"}
    assert left_out(hand, entry)[str(hand.project / "link.txt")] == "link"


def test_what_is_no_longer_a_file_is_named(hand):
    (hand.project / "now-a-folder").mkdir()
    os.mkfifo(hand.project / "pipe")  # opening it would wait forever
    session = hand.used().write("kept.md")
    for name in ("deleted.md", "now-a-folder", "pipe"):
        session.wrote(hand.project / name)

    entry = hand.fire(session)

    assert after(entry) == {"kept.md"}
    assert left_out(hand, entry) == {
        str(hand.project / "deleted.md"): "missing",
        str(hand.project / "now-a-folder"): "not_a_file",
        str(hand.project / "pipe"): "not_a_file",
    }


# --- several events and sessions -------------------------------------------


def test_a_second_event_replaces_the_entry(hand):
    session = hand.used().write("draft.md").agent("Explore")
    hand.fire(session)
    (hand.project / "draft.md").unlink()
    shutil.rmtree(session.transcript.with_suffix(""))
    session.agents.clear()

    entry = hand.fire(session.write("final.md").say("Done."), "SessionEnd")

    assert after(entry) == {"final.md"}
    assert not list(entry.glob("subagents/*"))
    assert rows_of(entry / "raw.jsonl") == session.rows
    assert [p.name for p in hand.inbox.iterdir()] == [session.id]


def test_events_at_the_same_time_do_not_mix(hand):
    sessions = []
    for name in ("one", "two"):
        cwd = hand.tmp / name
        session = hand.used(id=name, cwd=cwd).write("report.md", f"By {name}.\n" * 20_000)
        sessions.append(session.agent("Explore", lambda sub, name=name: sub.say(name)).save())

    running = []
    for _ in range(4):
        for session, event in zip(sessions, ("SubagentStop", "Stop"), strict=True):
            stdin = write(hand.tmp / "events" / f"{len(running)}.json", json.dumps(hand.event_of(session, event)))
            with open(stdin) as opened:
                running.append(
                    subprocess.Popen(
                        hand.command(), stdin=opened, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        env=child_env(hand.home),
                    )
                )  # fmt: skip
    assert [(p.communicate(timeout=30)[0], p.returncode) for p in running] == [(b"", 0)] * 8

    assert hand.errors() == []
    assert sorted(p.name for p in hand.inbox.iterdir()) == ["one", "two"]
    for session in sessions:
        entry = hand.inbox / session.id
        assert rows_of(entry / "raw.jsonl") == session.rows
        assert rows_of(entry / "subagents" / "agent-a1.jsonl") == session.agents["a1"][1]
        assert (entry / "after" / "report.md").read_text() == f"By {session.id}.\n" * 20_000
        assert hand.meta(entry)["session_id"] == session.id


def wait_for_copy(hand, process):
    """Until the hook's temporary folder is there. None if the hook was faster."""
    while process.poll() is None:
        if found := list(hand.inbox.glob(".tmp-*")):
            return found[0]
    return None


def compacted(session, answer):
    """The transcript was rewritten and is shorter now. The skill was used again after that."""
    session.rows = [{"type": "summary", "summary": "Two breaks."}]
    return session.skill("gl-reconciler:gl-recon", session.hand.skill_dir).say(answer)


def grown(session, answer):
    return session.user("And December?").say(answer)


@pytest.mark.parametrize("change", [grown, compacted])
def test_an_older_event_that_finishes_last_does_not_replace_the_entry(hand, change):
    """Stop and SessionEnd come close together. The older hook starts first, but has to wait for the inbox."""
    session = hand.used().say("First answer. " * 100).save()
    other_data = hand.tmp / "other-data"
    write(other_data / "registry.json", (hand.data / "registry.json").read_text())

    with lock_held(hand.inbox):
        older = hand.start_hook(session)
        assert wait_for_copy(hand, older), "the older hook didn't wait for the lock"
        time.sleep(0.05)
        hand.fire(change(session, "Second answer."), "SessionEnd", data=other_data)
        (other_data / "inbox" / session.id).rename(hand.inbox / session.id)
        newest = tree(hand.inbox / session.id)
    assert (older.communicate(timeout=30)[0], older.returncode) == (b"", 0)

    assert tree(hand.inbox / session.id) == newest
    assert [p.name for p in hand.inbox.iterdir()] == [session.id]
    assert hand.errors() == []  # it saw that it was older, and didn't just give up waiting


def test_a_transcript_that_got_shorter_replaces_the_longer_one(hand):
    session = hand.used().say("First answer. " * 100)
    hand.fire(session)

    entry = hand.fire(compacted(session, "Second answer."))

    assert rows_of(entry / "raw.jsonl") == session.rows


def test_the_hook_does_not_wait_long_for_the_inbox(hand):
    """The owner's session waits for the hook."""
    session = hand.used()
    entry = hand.fire(session)
    before = tree(entry)

    with lock_held(hand.inbox):
        started = time.monotonic()
        hand.fire(session.say("Done."), timeout=10)
        waited = time.monotonic() - started

    assert 1 < waited < 5
    assert len(hand.errors()) == 1
    assert [p.name for p in hand.inbox.iterdir()] == [session.id]
    assert tree(entry) == before
    hand.fire(session)
    assert rows_of(entry / "raw.jsonl") == session.rows


@pytest.mark.parametrize(
    "id", ["../../x", "../registry.json", "a/b", "/{tmp}/elsewhere", "..", ".", "", "../inbox-2/x", "a\0b"]
)
def test_a_session_id_cannot_lead_out_of_the_inbox(hand, id):
    session = hand.used(id=id.replace("{tmp}", str(hand.tmp))).write("report.md").save()
    before = tree(hand.tmp, ignore=["scratch-tmp"])

    hand.run_hook(hand.event_of(session))

    ours = ["scratch-tmp", "data/inbox", f"data/{LOG}"]
    assert tree(hand.tmp, ignore=ours) == before
    entries = list(hand.inbox.iterdir()) if hand.inbox.exists() else []
    assert all((entry / "meta.json").is_file() for entry in entries)
    assert entries or len(hand.errors()) == 1  # stored under a safe name, or refused


def test_an_entry_that_is_a_link_is_not_written_through(hand):
    session = hand.used()
    target = hand.tmp / "elsewhere"
    write(target / "keep.md", "x")
    hand.inbox.mkdir()
    (hand.inbox / session.id).symlink_to(target)

    hand.fire(session)

    assert tree(target) == {"keep.md": ("file", b"x")}


# --- when something is wrong -----------------------------------------------


def broken_event(hand, session):
    return '{"session_id": "5b0c7d7e", "prompt": "payroll'


def event_that_is_a_list(hand, session):
    return ["payroll"]


def no_event(hand, session):
    return ""


def event_that_is_not_text(hand, session):
    return b"\xff\xfe\x00payroll"


def missing_transcript(hand, session):
    session.transcript.unlink()
    return hand.event_of(session)


def no_transcript_path(hand, session):
    event = hand.event_of(session)
    del event["transcript_path"]
    return event


def transcript_that_is_a_folder(hand, session):
    session.transcript.unlink()
    session.transcript.mkdir()
    return hand.event_of(session)


def broken_registry(hand, session):
    (hand.data / "registry.json").write_text('[{"folder_id": ')
    return hand.event_of(session)


def registry_of_another_shape(hand, session):
    (hand.data / "registry.json").write_text('{"folders": 3}')
    return hand.event_of(session)


def unreadable_registry(hand, session):
    (hand.data / "registry.json").chmod(0)
    return hand.event_of(session)


def inbox_that_is_a_file(hand, session):
    hand.inbox.write_text("x")
    return hand.event_of(session)


UNKNOWN_SESSION = [
    broken_event, event_that_is_a_list, no_event, event_that_is_not_text, missing_transcript, no_transcript_path,
    transcript_that_is_a_folder, broken_registry, registry_of_another_shape, unreadable_registry,
]  # fmt: skip


@pytest.mark.parametrize("breaking", [*UNKNOWN_SESSION, inbox_that_is_a_file])
def test_a_failure_is_one_line_in_the_log_and_nothing_else(hand, breaking):
    event = breaking(hand, hand.used().save())  # run_hook checks the exit code and the silence
    before = tree(hand.data, ignore=["registry.json", LOG]) if breaking is not unreadable_registry else None

    hand.run_hook(event)
    assert len(hand.errors()) == 1
    hand.run_hook(event)

    assert len(hand.errors()) == 2
    assert all(line.strip() for line in hand.errors())
    if before is not None:
        assert tree(hand.data, ignore=["registry.json", LOG]) == before


@pytest.mark.parametrize("breaking", UNKNOWN_SESSION)
def test_the_log_does_not_say_which_session_failed(hand, breaking):
    """The hook can't know yet whether the session used a registered folder."""
    session = hand.used().user("payroll").save()
    hand.run_hook(breaking(hand, session))

    [line] = hand.errors()
    for private in (session.id, "5b0c7d7e", str(hand.project), str(session.transcript), str(hand.home), "payroll"):
        assert private not in line


def test_a_read_only_data_folder(hand):
    session = hand.used().save()
    before = tree(hand.data)
    hand.data.chmod(0o500)
    try:
        hand.run_hook(hand.event_of(session))
        assert tree(hand.data) == before
    finally:
        hand.data.chmod(0o700)


def test_a_missing_data_folder_is_not_created(hand):
    hand.fire(hand.used(), data=hand.tmp / "deleted")

    assert not (hand.tmp / "deleted").exists()


def test_a_full_disk_keeps_the_entry_from_before(hand):
    entry = hand.fire(hand.used())
    before = tree(hand.inbox)

    # /usr/bin/python3 may rewrite its own cache of about 200 KB first, so the limit is well above that.
    hand.fire(hand.used().user("x" * 2_500_000), "SessionEnd", limit=2_000_000)

    assert len(hand.errors()) == 1
    assert tree(entry) == {name.split("/", 1)[1]: v for name, v in before.items() if "/" in name}
    assert [p.name for p in hand.inbox.iterdir()] == [entry.name]  # and no half-written one


def with_many_files(hand, session):
    """Enough to interrupt the hook while it copies them."""
    for n in range(3000):
        write(hand.project / f"{n}.md", "private")
        session.wrote(hand.project / f"{n}.md")
    return session.save()


def stopped_while_copying(hand, session):
    """Start the hook and send SIGTERM, as after the 30 s timeout, once its temporary folder is there."""
    process = hand.start_hook(session)
    try:
        if not wait_for_copy(hand, process):
            return False
        process.send_signal(signal.SIGTERM)
        assert process.communicate(timeout=30)[0] == b""
        return True
    finally:
        process.kill()
        process.communicate()


def test_a_hook_that_is_stopped_leaves_nothing_behind(hand):
    session = hand.used()
    entry = hand.fire(session)
    before = tree(entry)
    with_many_files(hand, session)

    assert any(stopped_while_copying(hand, session) for _ in range(5)), "it was always done before the signal"

    assert [p.name for p in hand.inbox.iterdir()] == [session.id]
    assert tree(entry) == before


def frozen_while_copying(hand, session):
    """The laptop slept, and in the meantime another hook took the temporary folder for abandoned."""
    process = hand.start_hook(session)
    try:
        if not wait_for_copy(hand, process):
            return False
        process.send_signal(signal.SIGSTOP)
        time.sleep(0.05)
        work = list(hand.inbox.glob(".tmp-*"))
        for folder in work:
            shutil.rmtree(folder)
        process.send_signal(signal.SIGCONT)
        assert (process.communicate(timeout=30)[0], process.returncode) == (b"", 0)
        return bool(work)
    finally:
        process.kill()
        process.communicate()


def frozen_while_waiting(hand, session):
    with lock_held(hand.inbox):
        process = hand.start_hook(session)
        assert wait_for_copy(hand, process)
        time.sleep(0.3)  # all is copied by now
        for folder in hand.inbox.glob(".tmp-*"):
            shutil.rmtree(folder)
    assert (process.communicate(timeout=30)[0], process.returncode) == (b"", 0)
    return True


@pytest.mark.parametrize("earlier_entry", [True, False])
@pytest.mark.parametrize("freeze", [frozen_while_copying, frozen_while_waiting])
def test_a_hook_whose_folder_was_cleaned_up_never_stores_half_an_entry(hand, freeze, earlier_entry):
    session = hand.used().write("report.md")
    if earlier_entry:
        before = tree(hand.fire(session))
    hand.inbox.mkdir(exist_ok=True)
    if freeze is frozen_while_copying:
        with_many_files(hand, session)
    session.say("Done.").save()

    assert any(freeze(hand, session) for _ in range(5)), "it was always done before the signal"

    entry = hand.inbox / session.id
    assert [p.name for p in hand.inbox.iterdir()] in ([], [session.id])
    if entry.exists() and not (earlier_entry and tree(entry) == before):  # then it must be whole
        assert rows_of(entry / "raw.jsonl") == session.rows
        assert len(after(entry)) == (3001 if freeze is frozen_while_copying else 1)
    assert entry.exists() or not earlier_entry


@pytest.mark.parametrize("newer_entry", [False, True])
def test_the_next_event_cleans_up_after_a_hook_that_was_killed(hand, newer_entry):
    """The power went between moving the old entry away and putting the new one in its place."""
    session = hand.used(id="other").say("First answer.")
    entry = hand.fire(session)
    old = entry.rename(hand.tmp / "old")
    if newer_entry:
        hand.fire(session.user("Go on.").say("Second answer."))
    expected = tree(entry if newer_entry else old)
    killed = killed_hook(hand.inbox, old, minutes=11)
    running = killed_hook(hand.inbox, None, minutes=1, name=".tmp-running")

    hand.fire(hand.used(id="mine"))

    assert not killed.exists() and running.exists()
    assert sorted(p.name for p in hand.inbox.iterdir()) == [".tmp-running", "mine", "other"]
    assert tree(entry) == expected
    assert hand.errors() == []


def test_a_damaged_line_is_dropped_and_the_rest_stored(hand):
    session = hand.used().save()
    with open(session.transcript, "a") as transcript:
        transcript.write(f'{{"type": "api-request-blob", "message": "{PRIVATE}')  # still being written

    hand.run_hook(hand.event_of(session))

    entry = hand.inbox / session.id
    assert rows_of(entry / "raw.jsonl") == session.rows
    assert hand.meta(entry)["dropped_rows"] == {"unreadable": 1}
    assert hand.errors() == []


# --- runs started by the platform itself -----------------------------------


@pytest.mark.parametrize("breaking", [None, broken_event, missing_transcript, broken_registry])
def test_an_eval_run_is_never_stored_nor_logged(hand, breaking):
    session = hand.used().save()
    event = breaking(hand, session) if breaking else hand.event_of(session)
    before = tree(hand.data)

    hand.run_hook(event, env={"EVALCORE_RUN": "1"})

    assert tree(hand.data) == before


def test_an_eval_run_does_not_wait_for_the_hook(hand):
    """It exits before it reads the event."""
    process = subprocess.Popen(
        hand.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env=child_env(hand.home, EVALCORE_RUN="1"),
    )  # fmt: skip
    try:
        assert process.wait(timeout=10) == 0
        assert process.stdout.read() == b""
    finally:
        process.kill()
        process.communicate()


# --- speed -----------------------------------------------------------------


@pytest.mark.parametrize("matching", [True, False])
def test_a_20_mb_transcript_takes_under_a_second(hand, matching):
    session = hand.session().user("Reconcile November.")
    for n in range(500):  # each names the skill, so a plain text search doesn't settle it
        mention = f"{n} gl-reconciler:gl-recon Base directory for this skill: {hand.skill_dir}\n"
        session.call("Read", file_path=f"/data/{n}.csv", output=mention + "1000,4321.17\n" * 3200)
    if matching:
        session.write("report.md").skill("gl-reconciler:gl-recon", hand.skill_dir)
    session.save()
    assert session.transcript.stat().st_size > 20 * MB

    def seconds():
        started = time.monotonic()
        hand.run_hook(hand.event_of(session))
        return time.monotonic() - started

    # The best of a few: other tests are running on this machine too.
    assert any(seconds() < 1 for _ in range(5))
    assert (hand.inbox / session.id).exists() == matching
