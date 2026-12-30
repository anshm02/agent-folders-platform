"""What people say about tests: approved, not right, removed. Everything is kept with their name and their reason.

Somebody else can be asked with a link. Whoever has it sees these tests and nothing else.
"""

import json
import secrets

from evalcore import background, cases, reviews
from evalcore.drafting import suite
from evalcore.store import Store, now

APPROVED, REWRITE, REMOVED, MARK = "approved", "rewrite", "removed", "mark"
NEEDS_REASON = "Say what’s wrong first."
NEEDS_PERSON = "Write their name first."
STOPPED_EARLY = "It was stopped, probably because the app was closed."
BEING_REWRITTEN = "Somebody asked for another version of this test. You can check it in a few minutes."
MOST_TYPED = suite.MOST_TYPED
NAME_LENGTH = 80


def approve(store: Store, case: dict, person: str) -> None:
    """The version that the person saw, if it is still the current one."""
    with store.transaction():
        if is_being_rewritten(store, case["id"]):
            raise ValueError(BEING_REWRITTEN)
        cases.approve(store, case["id"], person, case["version"])
        _note(store, case, person, APPROVED, None)


def rewrite(store: Store, case: dict, person: str, why: str) -> None:
    """The AI writes the test again from the person's words. It waits for approval again."""
    why = _reason(why)
    with store.transaction():
        if is_being_rewritten(store, case["id"]):
            raise ValueError(BEING_REWRITTEN)
        suite.rewrite(store, case["id"], why)  # first, because it may be refused; it begins once this is committed
        cases.send_back(store, case["id"])
        _note(store, case, person, REWRITE, why)


def remove(store: Store, case: dict, person: str, why: str) -> None:
    why = _reason(why)
    with store.transaction():
        cases.retire(store, case["id"])
        _note(store, case, person, REMOVED, why)


def change_mark(store: Store, case: dict, person: str, grade: dict, says: str, why: str) -> None:
    """The person disagrees with how one point of a try was marked. Doing it again takes that back."""
    why = _reason(why)
    with store.transaction():
        reviews.review(store, grade["id"], grade["verdict"] != grade["graded_as"], why)
        _note(store, case, person, MARK, f"{says}: {why}")


def _reason(why: str) -> str:
    why = why.strip()
    if not why:
        raise ValueError(NEEDS_REASON)
    if len(why) > MOST_TYPED:
        raise ValueError(f"This is too long. Use at most {MOST_TYPED:,} characters.")
    return why


def _note(store: Store, case: dict, person: str, verdict: str, why: str | None) -> None:
    store.execute(
        "INSERT INTO test_reviews (folder_id, case_id, case_version, person, verdict, why, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (case["folder_id"], case["id"], case["version"], person, verdict, why, now()),
    )


def history(store: Store, case_id: int) -> list[dict]:
    """{person, verdict, why, case_version, created_at}, the newest first."""
    return store.all("SELECT * FROM test_reviews WHERE case_id = ? ORDER BY id DESC", (case_id,))


def is_being_rewritten(store: Store, case_id: int) -> bool:
    job = background.latest(store, suite.rewriting_place(case_id))
    return bool(job) and job["state"] == background.WORKING


def failed_rewrite(store: Store, case: dict) -> str | None:
    """Why the last rewrite left the test as it was. None if it worked, or if somebody has decided since."""
    job = background.latest(store, suite.rewriting_place(case["id"]))
    if not job or job["state"] in (background.WORKING, background.DONE):
        return None
    last = next(iter(history(store, case["id"])), None)
    if not last or last["verdict"] != REWRITE:
        return None
    return job["reason"] or STOPPED_EARLY


# --- asking somebody else


def ask(store: Store, folder_id: str, person: str, note: str, asked_by: str) -> str:
    """Returns the token for the link. It holds for the tests that wait for review now."""
    person = " ".join(person.split())[:NAME_LENGTH]
    if not person:
        raise ValueError(NEEDS_PERSON)
    waiting = [case["id"] for case in cases.drafts(store, folder_id)]
    if not waiting:
        raise ValueError("There is nothing left to review.")
    token = secrets.token_urlsafe(18)
    store.execute(
        "INSERT INTO review_requests (token, folder_id, person, note, case_ids_json, asked_by, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (token, folder_id, person, note.strip()[:MOST_TYPED] or None, json.dumps(waiting), asked_by, now()),
    )
    return token


def request(store: Store, token: str) -> dict | None:
    """{token, folder_id, person, note, asked_by, tests: the ones that it still holds for}"""
    row = store.one("SELECT * FROM review_requests WHERE token = ?", (token,))
    return row and _with_tests(store, row)


def requests(store: Store, folder_id: str) -> list[dict]:
    """Those that still lead somewhere, the newest first."""
    rows = store.all("SELECT * FROM review_requests WHERE folder_id = ? ORDER BY rowid DESC", (folder_id,))
    return [_with_tests(store, row) for row in rows]


def end_request(store: Store, folder_id: str, token: str) -> None:
    """From now on its link leads nowhere. What the person said stays."""
    store.execute("DELETE FROM review_requests WHERE token = ? AND folder_id = ?", (token, folder_id))


def _with_tests(store: Store, row: dict) -> dict:
    """A test that was approved since and then sent back is another matter, so an old link doesn't hold for it."""
    settled = store.all(
        "SELECT DISTINCT case_id FROM test_reviews WHERE folder_id = ? AND verdict = ? AND created_at >= ?",
        (row["folder_id"], APPROVED, row["created_at"]),
    )
    settled = {one["case_id"] for one in settled}
    found = [cases.get(store, case_id) for case_id in json.loads(row.pop("case_ids_json"))]
    tests = [case for case in found if case and (
        case["status"] == "approved" or (case["status"] == "draft" and case["id"] not in settled))]  # fmt: skip
    return {**row, "tests": tests}


# --- who is at this computer


def person_here(store: Store, usual: str) -> str:
    row = store.one("SELECT value FROM settings WHERE name = 'person'")
    return row["value"] if row else usual


def name_person(store: Store, name: str) -> None:
    name = " ".join(name.split())[:NAME_LENGTH]
    if not name:
        raise ValueError("Write your name first.")
    store.execute("INSERT OR REPLACE INTO settings (name, value) VALUES ('person', ?)", (name,))
