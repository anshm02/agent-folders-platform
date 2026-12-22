"""The other calls to Claude, each once: the AI grader, drafting, and a model that doesn't exist.

Uses the subscription: two Sonnet calls (a third if a draft needs its repair request). The run with the unknown
model is refused before it uses any tokens.
"""

import json

import pytest
from live_kit import LimitReached, approved, limit_is_a_skip, queue_one_try, small_folder, work_off_queue, write

from evalcore import bundle, cases, drafting, folders, grader, results
from evalcore.store import Store

pytestmark = pytest.mark.live

UNKNOWN = "claude-no-such-model-0"


@pytest.fixture
def library(tmp_path):
    store = Store(tmp_path / "data")
    folders.register(store, small_folder(tmp_path / "overdue-letters"), folder_id="overdue-letters")
    return store


def test_the_grader_passes_what_is_plainly_right_and_quotes_it(tmp_path):
    answer = "The library charges 5 euros for a lost membership card. A first card is free."
    events = [
        {"type": "system", "subtype": "init", "cwd": "/work", "model": "claude-haiku-5-5", "skills": []},
        {"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": answer}]}},
        {"type": "result", "subtype": "success", "is_error": False, "result": answer, "num_turns": 1},
    ]
    write(tmp_path / "raw.jsonl", "".join(json.dumps(event) + "\n" for event in events))
    criterion = {
        "id": "fee", "kind": "ai", "text": "The answer says that a lost membership card costs 5 euros",
        "instructions": "Pass if the final answer gives 5 euros as the price for a lost card. Fail otherwise.",
    }  # fmt: skip
    case = {
        "id": "lost-card", "prompt": "What does the library charge for a lost membership card?",
        "expected": "5 euros.", "criteria": [criterion],
    }  # fmt: skip
    material = bundle.load(tmp_path, case)

    with limit_is_a_skip():
        [grade] = grader.grade(material, [criterion])

    assert (grade.criterion_id, grade.verdict) == ("fee", "passed"), grade.reason
    assert grade.findings.strip() and grade.reason.strip()
    proofs = [item for item in grade.evidence if item["verified"]]
    assert any("5 euros" in item["quote"] and item["where"] for item in proofs), grade.evidence
    assert grade.version == grader.current()
    assert grade.cost_usd > 0


def test_drafting_gives_a_usable_draft(library):
    with limit_is_a_skip():
        made = drafting.draft_tests(library, "overdue-letters", 1)

    [case] = made["cases"]
    assert (case["status"], case["source"]) == ("draft", "drafted")
    doc = case["doc"]
    assert cases.validate(doc, {}) == []
    assert doc["prompt"].strip() and doc["expected"].strip()
    assert any((criterion.get("rule") or {}).get("type") == "skill_used" for criterion in doc["criteria"])
    assert [row["id"] for row in cases.list_cases(library, "overdue-letters")] == [case["id"]]
    assert made["cost_usd"] is None or made["cost_usd"] > 0  # None: a repair request got no usable answer


def test_an_unknown_model_gives_a_clear_error_and_no_result(library, tmp_path):
    doc = {
        "id": "ten-days", "title": "Ten days late", "prompt": "Write the reminder for Tidal Charts, 10 days overdue.",
        "expected": "A letter with a fee of 1 euro.",
        "criteria": [{"id": "used", "text": "The skill was used", "kind": "rule",
                      "rule": {"type": "skill_used", "any_of": ["overdue-letters"]}}],
        "run": {"timeout_s": 120},
    }  # fmt: skip
    case = approved(library, cases.save(library, "overdue-letters", doc, source="hand"))
    ids = queue_one_try(library, case, UNKNOWN)

    stopped = work_off_queue(library, (tmp_path / "runs").resolve(), minutes=3)
    if isinstance(stopped, LimitReached):
        pytest.skip(str(stopped))
    assert stopped is None, str(stopped)

    [run] = library.all("SELECT * FROM runs")  # one: it isn't tried again
    assert run["status"] == "infra_error"
    assert run["error"].startswith("Claude refused a model"), run["error"]
    assert UNKNOWN in run["error"]
    found = results.test_result(library, ids["version_id"], ids["case_id"], UNKNOWN)
    assert (found["result"], found["counted"], found["not_counted"]) == ("not_run", 0, 1)
    assert found["reason"] == run["error"]
    assert library.all("SELECT * FROM grades") == []
