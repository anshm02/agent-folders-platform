"""What people say about grades, and what that says about the AI grader.

A review belongs to one run and one criterion as it was worded. It holds for every later grade of the two.
"""

import hashlib
import json
from collections import defaultdict

from evalcore import cases
from evalcore.store import Store, now

OPPOSITE = {"passed": "failed", "failed": "passed"}


def review(store: Store, grade_id: int, right: bool, why: str) -> None:
    """Say whether the verdict of this grade is right. Replaces what was said about the same grade before."""
    with store.transaction():
        grade = store.one(
            "SELECT g.*, r.kind AS run_kind FROM grades g JOIN runs r ON r.id = g.run_id WHERE g.id = ?", (grade_id,)
        )
        if grade is None:
            raise ValueError(f"No grade with the id {grade_id}")
        if grade["run_kind"] == "hand" and not grade["is_current"]:
            # It may come from another test, so nobody can say how its criterion was worded.
            raise ValueError("This session was checked again meanwhile. Reload the page and look at the new grade.")
        run_id, criterion_id, verdict = grade["run_id"], grade["criterion_id"], grade["verdict"]
        text = cases.criterion_text(cases.docs_of_runs(store, [run_id])[run_id], criterion_id)
        store.execute("DELETE FROM reviews WHERE grade_id = ?", (grade_id,))
        store.execute(
            "INSERT INTO reviews (grade_id, run_id, criterion_id, criterion_text, ai_verdict, human_verdict, agrees, "
            "why, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                grade_id, run_id, criterion_id, text, verdict, verdict if right else OPPOSITE[verdict], bool(right),
                why, now(),
            ),
        )  # fmt: skip


def that_count(store: Store, run_ids: list[str] | None = None) -> dict[tuple[str, str, str], dict]:
    """The newest review for each run id, criterion id and criterion text. Of all runs, or of these."""
    rows = store.all(
        "SELECT * FROM reviews WHERE ?1 IS NULL OR run_id IN (SELECT value FROM json_each(?1)) ORDER BY id",
        (None if run_ids is None else json.dumps(run_ids),),
    )
    return {_subject(row): row for row in rows}


def _subject(review: dict) -> tuple[str, str, str]:
    return review["run_id"], review["criterion_id"], review["criterion_text"]


# --- the Grader page


def grader_stats(store: Store) -> dict:
    """How many grades of the AI grader were checked, and how many agree with what the person says now."""
    counting = that_count(store)
    rows = store.all(
        "SELECT v.*, g.grader_version FROM reviews v JOIN grades g ON g.id = v.grade_id WHERE g.kind = 'ai'"
    )
    agreements = defaultdict(list)
    for row in rows:
        agreements[row["grader_version"]].append(row["ai_verdict"] == counting[_subject(row)]["human_verdict"])
    by_version = [
        {"version": version, "checked": len(agreed), "agreed": sum(agreed)}
        for version, agreed in sorted(agreements.items(), key=lambda item: (len(item[0]), item[0]))  # v2 before v10
    ]
    return {
        "checked": sum(version["checked"] for version in by_version),
        "agreed": sum(version["agreed"] for version in by_version),
        "by_version": by_version,
    }


def to_check(store: Store, n: int) -> list[dict]:
    """Up to `n` current AI grades that nobody checked: first those without a verified quote, then a random mix."""
    grades = store.all(
        "SELECT id, run_id, criterion_id, verdict, EXISTS (SELECT 1 FROM json_each(evidence_json) "
        "WHERE value ->> 'verified') AS proven FROM grades WHERE is_current AND kind = 'ai'"
    )
    counting = that_count(store)
    docs = cases.docs_of_runs(store, list({run_id for run_id, _, _ in counting}))
    unchecked = []
    for grade in _mixed(grades):
        run_id, criterion_id = grade["run_id"], grade["criterion_id"]
        if (run_id, criterion_id, cases.criterion_text(docs.get(run_id), criterion_id)) not in counting:
            unchecked.append(grade["id"])
    shown = _described(store, unchecked[:n])
    return [shown[grade_id] for grade_id in unchecked[:n]]


def _mixed(grades: list[dict]) -> list[dict]:
    """Unproven ones first, passes and fails in turn, otherwise in a random order that is always the same.

    Checked grades must be in the list too: without them, the others would change places after each answer.
    """
    groups, places = defaultdict(int), {}
    for grade in sorted(grades, key=lambda grade: hashlib.sha256(str(grade["id"]).encode()).digest()):
        group = (grade["proven"], grade["verdict"])
        places[grade["id"]] = (grade["proven"], groups[group], grade["verdict"])
        groups[group] += 1
    return sorted(grades, key=lambda grade: places[grade["id"]])


def corrections(store: Store) -> list[dict]:
    """Where a person disagrees with the AI grader, the newest first."""
    wrong = [review for review in that_count(store).values() if not review["agrees"]]
    shown = _described(store, [review["grade_id"] for review in wrong])
    entries = []
    for review in sorted(wrong, key=lambda review: review["id"], reverse=True):
        entry = shown[review["grade_id"]]
        if entry["graded_by"] == "ai":
            said = {key: review[key] for key in ("ai_verdict", "human_verdict", "why")}
            entries.append({**entry, **said, "text": review["criterion_text"]})
    return entries


def _described(store: Store, grade_ids: list[int]) -> dict[int, dict]:
    """By grade id, the grade with its run, as the Grader page shows it."""
    rows = store.all(
        "SELECT g.id AS grade_id, g.run_id, r.kind, r.title, r.model, g.criterion_id, g.reason, g.verdict, "
        "g.evidence_json, g.grader_version, g.kind AS graded_by FROM grades g JOIN runs r ON r.id = g.run_id "
        "WHERE g.id IN (SELECT value FROM json_each(?))",
        (json.dumps(grade_ids),),
    )
    docs = cases.docs_of_runs(store, list({row["run_id"] for row in rows}))
    for row in rows:
        doc = docs[row["run_id"]]
        row["evidence"] = json.loads(row.pop("evidence_json") or "[]")
        row["text"] = cases.criterion_text(doc, row["criterion_id"])
        if row["kind"] == "test":
            row["title"] = doc["title"]
    return {row["grade_id"]: row for row in rows}
