"""One real run of one test of every sample folder, the whole way: queue, runner, rules, AI grader, results.

What is checked is the pipeline, never how well the agent did: a failed test is a fine outcome here. Uses the
subscription: five Haiku runs, and the grader's Sonnet calls (one per AI criterion, one per failed run).
"""

import json
from collections import Counter
from dataclasses import dataclass

import pytest
from live_kit import (
    MODEL,
    SAMPLES,
    TOOL_ENV,
    LimitReached,
    StoppedEarly,
    approved,
    queue_one_try,
    tool_calls,
    work_off_queue,
)

from evalcore import bundle, cases, folders, grader, results, trace
from evalcore.calls import same_name
from evalcore.store import Store

pytestmark = pytest.mark.live

TESTS = {
    "dbt-model": "needless-model",  # a workspace built from a template
    "gl-reconciler": "clean-day",  # fake tools
    "kyc-screener": "missing-documents",  # fake tools and input files
    "prior-auth": "invalid-code",  # three fake servers, outputs in stages
    "review-contract": "five-deviations",  # starts by naming the skill
}
# For all five runs with their grades. The tests' own time limits add up to an hour, and nobody watches this suite:
# a run that hangs must not go on spending the subscription. What has finished by then is still checked.
MINUTES = 15


@dataclass
class Batch:
    store: Store
    tries: dict[str, dict]  # by sample: batch_id, version_id, case_id, model
    stopped: StoppedEarly | None


def wanted(session) -> list[str]:
    """The samples whose tests were selected, so that `-k gl-reconciler` pays for one run only."""
    params = [getattr(item, "callspec", None) and item.callspec.params.get("sample") for item in session.items]
    return [sample for sample in TESTS if sample in params]


@pytest.fixture(scope="module")
def batch(request, tmp_path_factory):
    """All runs through one queue, two at a time."""
    root = tmp_path_factory.mktemp("samples").resolve()
    store, tries = Store(root / "data"), {}
    for sample in wanted(request.session):
        source = SAMPLES / sample
        if not (source / "folder").is_dir():
            continue
        config = folders.load_config(source)
        folders.register(store, source / "folder", folder_id=sample, title=config.get("title"), config=config)
        imported = {case["slug"]: case for case in cases.import_dir(store, sample, source / "cases", source)}
        tries[sample] = queue_one_try(store, approved(store, imported[TESTS[sample]]))
    return Batch(store, tries, work_off_queue(store, root / "runs", MINUTES))


def outcome_of(batch, sample) -> dict:
    """The graded try as the Tests page counts it. Skips if a usage limit came first."""
    if sample not in batch.tries:
        if sample == "prior-auth":
            pytest.skip("samples/prior-auth/folder isn't here: it is licensed for local use only and not in git")
        pytest.fail(f"samples/{sample}/folder is missing")
    ids = batch.tries[sample]
    found = results.test_result(batch.store, ids["version_id"], ids["case_id"], ids["model"])
    [one] = found["tries"]
    if one["result"] not in ("passed", "failed"):
        if isinstance(batch.stopped, LimitReached):
            pytest.skip(str(batch.stopped))
        pytest.fail(f"no verdict: {batch.stopped or one['reason']}")
    return {**found, "try": one}


@pytest.mark.parametrize("sample", TESTS)
def test_one_run_of_a_sample_goes_the_whole_way(batch, sample):
    if sample == "dbt-model":
        assert TOOL_ENV.exists(), "dbt is missing: run scripts/setup.sh first"
    found = outcome_of(batch, sample)
    store, one, ids = batch.store, found["try"], batch.tries[sample]
    run = store.one("SELECT * FROM runs WHERE id = ?", (one["run_id"],))
    doc = cases.get(store, ids["case_id"])["doc"]
    config = folders.get(store, sample)["config"]
    material = bundle.load(store.path("runs", run["id"]), doc, config.get("stages"))

    assert (run["status"], run["error"]) == ("done", None)
    assert one["final_text"].strip()
    assert_skills_recognised(material, doc, one["grades"])
    assert_fake_tools_logged(material, has_fakes=bool(config.get("tools")))
    assert_graded(store, run, doc, material, one)
    assert_measured(run)
    assert_counted(store, sample, found)


def assert_skills_recognised(material, doc, grades):
    """Read from the raw log here, without the parser's help."""
    rows = [json.loads(line) for line in (material.run_dir / "raw.jsonl").read_text().splitlines()]
    calls = [c for c in tool_calls(rows) if c["name"] == "Skill" and c["is_main"] and c["is_error"] is False]
    steps = {step.tool_use_id: step for step in material.trace.steps if step.kind == "skill"}
    loaded = set()
    for call in calls:
        assert call["id"] in steps, f"the call of {call['input']} is not a skill step"
        step = steps[call["id"]]
        assert step.name == call["input"]["skill"]
        if step.name not in loaded:  # a second call may only say that it is loaded already
            assert step.output.startswith(trace.SKILL_BODY), "the skill's instructions were not found in the log"
        loaded.add(step.name)

    used = [call["input"]["skill"] for call in calls]
    if doc["start"]["how"] == "named":  # the log doesn't show it as a call
        used.append(doc["start"]["name"])
        assert doc["start"]["name"] in [step.name for step in material.trace.steps if step.kind == "skill"]
    [rule] = [c for c in doc["criteria"] if (c.get("rule") or {}).get("type") == "skill_used"]
    if any(same_name(name, skill) for name in rule["rule"]["any_of"] for skill in used):
        [grade] = [grade for grade in grades if grade["criterion_id"] == rule["id"]]
        assert grade["graded_as"] == "passed", grade["reason"]


def assert_fake_tools_logged(material, has_fakes):
    steps = [step for step in material.trace.steps if (step.name or "").startswith("mcp__")]
    logged = Counter(f"mcp__{call['server']}__{call['tool']}" for call in material.tool_calls)
    if not has_fakes:
        assert not steps and not logged
        return
    assert logged, "the agent called no fake tool, so nothing is proven; run it again"
    assert all("result" in call for call in material.tool_calls)
    assert not logged - Counter(step.name for step in steps), "a logged call is missing from the steps"
    answered = Counter(step.name for step in steps if not step.is_error)
    assert not answered - logged, "a call that got an answer is missing from the log of the fake tools"
    assert [step.name for step in steps if step.name in logged and not step.fake] == []


def assert_graded(store, run, doc, material, one):
    rows = store.all("SELECT * FROM grades WHERE run_id = ? AND is_current = 1", (run["id"],))
    wanted_grades = sorted((criterion["id"], criterion["kind"]) for criterion in doc["criteria"])
    assert sorted((row["criterion_id"], row["kind"]) for row in rows) == wanted_grades
    for grade in one["grades"]:
        assert grade["verdict"] in ("passed", "failed")
        assert grade["reason"].strip(), f"{grade['criterion_id']} has no reason"
        if grade["kind"] == "rule":
            continue
        assert grade["cost_usd"] > 0
        assert (grade["grader_version"], bool(grade["grader_model"])) == (grader.current(), True)
        quotes = [item["quote"] for item in grade["evidence"]]
        again = [item["verified"] for item in grader.check_quotes(quotes, material)]
        assert [item["verified"] for item in grade["evidence"]] == again
        assert all(bool(item["where"]) == item["verified"] for item in grade["evidence"])
        if grade["verdict"] == "passed":
            assert any(again), f"{grade['criterion_id']} passed without a verified quote"

    all_passed = all(grade["verdict"] == "passed" for grade in one["grades"])
    assert one["result"] == ("passed" if all_passed else "failed")
    if all_passed:
        assert one["summary"] is None
    else:
        assert one["summary_error"] is None
        assert all(one["summary"][part].strip() for part in ("context", "task", "action", "result"))


def assert_measured(run):
    unknown = [name for name in ("cost_usd", "tokens_in", "tokens_out", "duration_ms") if not (run[name] or 0) > 0]
    assert unknown == []
    assert run["started_at"] and run["cli_version"]


def assert_counted(store, sample, found):
    assert (found["result"], found["counted"], found["not_counted"]) == (found["try"]["result"], 1, 0)
    [summary] = results.batch_summary(store, folders.current_version(store, sample)["id"])
    assert (summary["model"], summary["total"], summary[found["result"]]) == (MODEL, 1, 1)
