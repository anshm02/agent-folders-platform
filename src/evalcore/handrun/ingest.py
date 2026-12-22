"""Turns the sessions that the hook left in the inbox into runs."""

import fcntl
import hashlib
import shutil
import sqlite3
from pathlib import Path

from evalcore import folders, trace
from evalcore.runqueue import new_run_id
from evalcore.store import Store
from evalcore.trace import Trace


def ingest(store: Store) -> dict:
    """Returns the ids of the new and changed runs, and the entries that couldn't be used, with the reason.

    An entry is first moved to `inbox_taken/`, so the hook can go on writing. If this process dies, the entry is
    still there next time. A damaged one ends up in `inbox_damaged/`.
    """
    report = {"runs": [], "problems": []}
    inbox, taken = store.path("inbox"), store.path("inbox_taken")
    if not inbox.is_dir():
        return report
    with open(store.path("ingest.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # one page load at a time; released when the file closes
        taken.mkdir(exist_ok=True)
        for entry in [*_entries(taken), *_entries(inbox)]:
            try:
                entry = entry.rename(taken / entry.name)
                run_id = _ingest_entry(store, entry)
            except (OSError, sqlite3.Error) as error:  # not the entry's fault, so it is tried again next time
                report["problems"].append({"entry": entry.name, "reason": f"Will be tried again: {error}"})
            except Exception as error:
                _replace(entry, store.path("inbox_damaged", entry.name))
                report["problems"].append({"entry": entry.name, "reason": str(error) or type(error).__name__})
            else:
                if run_id:
                    report["runs"].append(run_id)
    return report


def _entries(directory: Path) -> list[Path]:
    return sorted(path for path in directory.iterdir() if not path.name.startswith("."))


def _replace(source: Path, target: Path) -> None:
    target.parent.mkdir(exist_ok=True)
    if target.exists():
        shutil.rmtree(target)
    source.rename(target)


def _ingest_entry(store: Store, entry: Path) -> str | None:
    """The id of the run that was made or changed, or None if the session has nothing new to grade."""
    if entry.is_symlink() or not entry.is_dir():
        raise ValueError("Not a folder")
    meta = trace.read_json(entry / "meta.json")
    if not isinstance(meta, dict) or not meta.get("session_id") or not meta.get("folders"):
        raise ValueError("meta.json is missing or damaged")
    used = next((folder for folder in meta["folders"] if folders.get(store, folder["folder_id"])), None)
    if used is None:
        raise ValueError("None of its folders is registered")
    parsed = trace.parse(entry)
    if not parsed.steps:
        raise ValueError("raw.jsonl is missing or has no messages")

    last = store.one(
        "SELECT * FROM runs WHERE kind = 'hand' AND session_id = ? ORDER BY rowid DESC LIMIT 1", (meta["session_id"],)
    )
    if last and _what_is_graded(entry, parsed) == _what_is_graded(store.path("runs", last["id"])):
        _fill_in_cost(store, last, entry, parsed)
        shutil.rmtree(entry)
        return None

    values = {
        "folder_id": used["folder_id"],
        "version_id": _version_id(store, used),
        "model": parsed.model,
        "status": "error" if parsed.error else "done",
        "started_at": meta.get("started_at"),
        "duration_ms": parsed.duration_ms,
        "cost_usd": parsed.cost_usd,
        "tokens_in": parsed.tokens_in,
        "tokens_out": parsed.tokens_out,
        "cli_version": parsed.cli_version,
        "final_text": parsed.final_text,
        "error": parsed.error,
    }
    # A run that a person reviewed is never overwritten: the review must stay with what they saw.
    if last and not store.one("SELECT 1 FROM reviews WHERE run_id = ?", (last["id"],)):
        return _update_run(store, last["id"], values, entry)
    prompt = next((step.text for step in parsed.steps if step.kind == "prompt"), "No prompt")
    title = trace.first_line(prompt) + (" (continued)" if last else "")
    return _add_run(store, {**values, "kind": "hand", "session_id": meta["session_id"], "title": title}, entry)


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


def _fill_in_cost(store: Store, run: dict, entry: Path, parsed: Trace) -> None:
    if parsed.cost_usd is None or parsed.cost_usd == run["cost_usd"]:
        return
    with store.transaction():
        store.execute(
            "UPDATE runs SET cost_usd = ?, duration_ms = ? WHERE id = ?",
            (parsed.cost_usd, parsed.duration_ms, run["id"]),
        )
        (entry / "raw.jsonl").replace(store.path("runs", run["id"], "raw.jsonl"))  # has the cost row


def _add_run(store: Store, values: dict, entry: Path) -> str:
    run_id = new_run_id()
    values = {"id": run_id, **values}
    with store.transaction():
        store.execute(
            f"INSERT INTO runs ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", tuple(values.values())
        )
        store.path("runs").mkdir(exist_ok=True)
        entry.rename(store.path("runs", run_id))
    return run_id


def _update_run(store: Store, run_id: str, values: dict, entry: Path) -> str:
    """The session went on, so what was graded is no longer there."""
    with store.transaction():
        store.execute("DELETE FROM grades WHERE run_id = ?", (run_id,))
        store.execute("DELETE FROM failure_summaries WHERE run_id = ?", (run_id,))
        store.execute(
            f"UPDATE runs SET {', '.join(f'{name} = ?' for name in values)} WHERE id = ?", (*values.values(), run_id)
        )
        _replace(entry, store.path("runs", run_id))
    return run_id


def _version_id(store: Store, used: dict) -> int | None:
    """The version that was used. None if it is unknown, or new and no longer on disk as it was."""
    if not used["certain"] or not used["version_hash"]:
        return None
    folder_id, digest = used["folder_id"], used["version_hash"]
    return folders.version_id(store, folder_id, digest) or folders.add_copy(store, folder_id, used["root"], digest)
