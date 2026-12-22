"""Turns the sessions that the hook left in the inbox into runs."""

import fcntl
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

from evalcore import folders, measures, trace
from evalcore.handrun import hook, write_atomic
from evalcore.runqueue import new_run_id
from evalcore.store import Store
from evalcore.trace import Trace


def ingest(store: Store) -> dict:
    """Returns the ids of the new and changed runs, and the entries that couldn't be used, with the reason.

    An entry is first moved to `inbox_taken/`, so the hook can go on writing, and stays there until its run is
    stored. A damaged one ends up in `inbox_damaged/`.
    """
    report = {"runs": [], "problems": []}
    inbox, taken = store.path("inbox"), store.path("inbox_taken")
    if not inbox.is_dir():
        return report
    with open(store.path("ingest.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # one page load at a time; released when the file closes
        taken.mkdir(exist_ok=True)
        _undo_unfinished(store, taken)
        waiting = _entries(taken)
        try:
            with hook.locked(inbox):
                hook.clean_up(inbox)
                names = {entry.name for entry in waiting}  # their newer entries wait for the next time
                waiting += [e.rename(taken / e.name) for e in _entries(inbox) if e.name not in names]
        except TimeoutError as error:
            report["problems"].append({"entry": inbox.name, "reason": f"Will be tried again: {error}"})
        for entry in waiting:
            try:
                run_id = _ingest_entry(store, entry)
            except (OSError, sqlite3.Error) as error:  # not the entry's fault, so it is tried again next time
                report["problems"].append({"entry": entry.name, "reason": f"Will be tried again: {error}"})
            except Exception as error:
                damaged = store.path("inbox_damaged", entry.name)
                damaged.parent.mkdir(exist_ok=True)
                shutil.rmtree(damaged, ignore_errors=True)
                entry.rename(damaged)
                report["problems"].append({"entry": entry.name, "reason": str(error) or type(error).__name__})
            else:
                if run_id:
                    report["runs"].append(run_id)
            finally:
                _undo_unfinished(store, taken)
    return report


def _entries(directory: Path) -> list[Path]:
    return sorted(path for path in directory.iterdir() if not path.name.startswith("."))


def _ingest_entry(store: Store, entry: Path) -> str | None:
    """The id of the run that was made or changed, or None if the session has nothing new to grade."""
    if entry.is_symlink() or not entry.is_dir():
        raise ValueError("Not a folder")
    meta = hook.read_json(entry / "meta.json")
    if not meta.get("session_id") or not meta.get("folders"):
        raise ValueError("meta.json is missing or damaged")
    if not any(folders.get(store, folder["folder_id"]) for folder in meta["folders"]):
        raise ValueError("None of its folders is registered")
    parsed = trace.parse(entry)
    if not parsed.steps:
        raise ValueError("raw.jsonl is missing or has no messages")

    with store.transaction():  # one for all, so that nobody can review the run between the check and the change
        run_id, has_news = _store_run(store, entry, meta, parsed)
    # Only now is the run safe. The new name comes first: _undo_unfinished must never find half of an `.old-` folder.
    old, done = entry.with_name(f".old-{run_id}"), entry.with_name(f".done-{run_id}")
    if old.exists():
        old.rename(done)
    shutil.rmtree(entry)
    shutil.rmtree(done, ignore_errors=True)
    return run_id if has_news else None


def _store_run(store: Store, entry: Path, meta: dict, parsed: Trace) -> tuple[str, bool]:
    """The run's id, and whether there is something new to grade."""
    last = store.one(
        "SELECT * FROM runs WHERE kind = 'hand' AND session_id = ? ORDER BY rowid DESC LIMIT 1", (meta["session_id"],)
    )
    measured = {name: measures.amount(getattr(parsed, name)) for name in ("cost_usd", "duration_ms")}
    if last:
        run_dir = store.path("runs", last["id"])
        stored = hook.read_json(run_dir / "meta.json")
        if hook.progress_of(stored) >= hook.progress_of(meta):
            return last["id"], False  # from an older event, whose hook was slower
        hook.keep_versions(meta, stored)
        # In the entry itself: after a crash it is ingested again, and `stored` may be gone by then.
        write_atomic(entry / "meta.json", json.dumps(meta, indent=1).encode())
        if _what_is_graded(entry, parsed) == _what_is_graded(run_dir):
            _update(store, last["id"], measured)
            _put_files(store, last["id"], entry)
            return last["id"], False

    used = next(folder for folder in meta["folders"] if folders.get(store, folder["folder_id"]))
    values = {
        **measured,
        "folder_id": used["folder_id"],
        "version_id": _version_id(store, used),
        "model": parsed.model,
        "status": "error" if parsed.error else "done",
        "started_at": measures.time(meta.get("started_at")),
        "tokens_in": parsed.tokens_in,
        "tokens_out": parsed.tokens_out,
        "cli_version": parsed.cli_version,
        "final_text": parsed.final_text,
        "error": parsed.error,
        "revision": json.dumps(hook.progress_of(meta)),  # a check that is going on sees by it that this is new
    }
    # A run that a person reviewed is never overwritten: the review must stay with what they saw.
    if last and not store.one("SELECT 1 FROM reviews WHERE run_id = ?", (last["id"],)):
        run_id = last["id"]
        store.execute("DELETE FROM grades WHERE run_id = ?", (run_id,))
        store.execute("DELETE FROM failure_summaries WHERE run_id = ?", (run_id,))
        # The check was about the old content.
        _update(store, run_id, {**values, "checked_case_id": None, "checked_case_version": None})
    else:
        run_id = new_run_id()
        prompt = next((step.text for step in parsed.steps if step.kind == "prompt"), "No prompt")
        title = trace.first_line(prompt) + (" (continued)" if last else "")
        values |= {"id": run_id, "kind": "hand", "session_id": meta["session_id"], "title": title}
        store.execute(
            f"INSERT INTO runs ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", tuple(values.values())
        )
    _put_files(store, run_id, entry)
    return run_id, True


def _update(store: Store, run_id: str, values: dict) -> None:
    store.execute(
        f"UPDATE runs SET {', '.join(f'{name} = ?' for name in values)} WHERE id = ?", (*values.values(), run_id)
    )


def _put_files(store: Store, run_id: str, entry: Path) -> None:
    """Copy the entry to the run's folder. What was there stays in `.old-<run id>` until the database has the run."""
    run_dir, new, old = store.path("runs", run_id), entry.with_name(f".new-{run_id}"), entry.with_name(f".old-{run_id}")
    shutil.rmtree(new, ignore_errors=True)
    shutil.copytree(entry, new)
    if run_dir.exists():
        run_dir.rename(old)
    else:
        run_dir.parent.mkdir(exist_ok=True)
        old.mkdir()  # empty: there was no run
    new.rename(run_dir)


def _undo_unfinished(store: Store, taken: Path) -> None:
    """Take back the files of runs that the database may not have, after an error or a crash.

    If the database does have the run, no harm is done: while there is an `.old-` folder, the entry is still there
    too, and is ingested again.
    """
    for old in taken.glob(".old-*"):
        run_dir = store.path("runs", old.name.removeprefix(".old-"))
        shutil.rmtree(run_dir, ignore_errors=True)
        if any(old.iterdir()):
            old.rename(run_dir)
        else:
            old.rmdir()
    for rest in [*taken.glob(".new-*"), *taken.glob(".done-*")]:
        shutil.rmtree(rest, ignore_errors=True)


def _what_is_graded(run_dir: Path, parsed: Trace | None = None) -> tuple:
    """The steps and the files. The rest, such as a cost row that arrives late, changes no verdict."""
    parsed = parsed or trace.parse(run_dir)
    after = run_dir / "after"
    files = {
        path.relative_to(after).as_posix(): hashlib.sha256(path.read_bytes()).digest()
        for path in after.rglob("*")
        if path.is_file()
    }
    return parsed.steps, parsed.error, files


def _version_id(store: Store, used: dict) -> int | None:
    """The version that was used. None if it is unknown, or new and no longer on disk as it was."""
    if not used["certain"] or not used["version_hash"]:
        return None
    folder_id, digest = used["folder_id"], used["version_hash"]
    return folders.version_id(store, folder_id, digest) or folders.add_copy(store, folder_id, used["root"], digest)
