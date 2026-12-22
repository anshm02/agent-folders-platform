"""rules: deterministic checks on a stored run. Every verdict has a plain reason and quotes that are in the run."""

import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from run_dirs import (
    GL_AGENT,
    PLUGIN,
    WORK,
    built,
    call,
    denied,
    failed,
    lose_rows,
    make_run,
    merged_workbook,
    pdf,
    pdf_with_scan,
    skill,
    slow_pdf,
    subagent,
    unanswered,
    xlsx,
)  # fmt: skip

REPO = Path(__file__).resolve().parents[2]
TOOL_PYTHON = REPO / ".eval-env" / "bin" / "python"
BALANCES = "mcp__internal-gl__get_balances"
POST = "mcp__internal-gl__post_journal_entry"
SCREEN = "mcp__screening__screen_party"
CODE_WORDS = ("Traceback", "KeyError", "TypeError", "ValueError", "AttributeError", "IndexError", "NoneType")


# --- helpers ---------------------------------------------------------------


@pytest.fixture(autouse=True)
def default_tool_environment(monkeypatch):
    monkeypatch.delenv("EVALCORE_TOOL_ENV", raising=False)


@pytest.fixture
def run(tmp_path):
    """Store a run and load it for grading."""

    def build(*calls, **kwargs):
        path = make_run(tmp_path / "run", *calls, **kwargs)
        return built("evalcore.bundle").load(path, {"id": "probe", "criteria": []})

    return build


@pytest.fixture
def stored(tmp_path):
    """Store a run whose files the test changes before it loads them with `load`."""
    return lambda *calls, **kwargs: make_run(tmp_path / "run", *calls, **kwargs)


def load(path):
    return built("evalcore.bundle").load(path, {"id": "probe", "criteria": []})


def passes(rule, bundle):
    verdict = evaluate(rule, bundle)
    assert verdict.passed is True, verdict.reason
    return verdict


def fails(rule, bundle, *said):
    verdict = evaluate(rule, bundle)
    assert verdict.passed is False, verdict.reason
    for words in said:
        assert words.lower() in verdict.reason.lower(), verdict.reason
    return verdict


def evaluate(rule, bundle, valid=True):
    """Every rule graded here must also be one that a test may hold, so rules.py and cases.py can't drift apart."""
    if valid:
        assert problems_with(rule) == []
    verdict = built("evalcore.rules").evaluate(rule, bundle)
    assert isinstance(verdict.reason, str) and verdict.reason.strip()
    if rule.get("type") not in ("command", "sql"):  # their reasons and evidence can show program output
        assert not [word for word in CODE_WORDS if word in verdict.reason], verdict.reason
        for item in verdict.evidence:
            assert squash(item["quote"]) and squash(item["quote"]) in everything_in(bundle), item
            assert item["where"].strip()
    return verdict


# The tools that the rules here name. A rule about any other tool is refused.
CATALOGUE = {
    "internal-gl": dict.fromkeys(["get_balances", "post_journal_entry", "journal_entry"], {}),
    "subledger": {"get_balances": {}},
    "screening": {"screen_party": {}},
}


def problems_with(rule):
    uses_skill = {"type": "skill_used", "any_of": ["gl-recon"]}
    criteria = [{"id": id, "text": "x", "kind": "rule", "rule": r} for id, r in (("used", uses_skill), ("probe", rule))]
    doc = {"id": "probe", "title": "Probe", "prompt": "Go.", "expected": "Done.", "criteria": criteria}
    return built("evalcore.cases").validate(doc, {"tools": CATALOGUE})


def decide(rule, bundle, ok):
    return passes(rule, bundle) if ok else fails(rule, bundle)


def everything_in(bundle):
    parts = [bundle.trace.final_text, *json.loads((bundle.run_dir / "before.json").read_text())]
    for step in bundle.trace.steps:
        parts += [step.name, step.title, step.text, step.output, *shown(step.input or {})]
    for row in bundle.tool_calls:
        parts += [row["server"], row["tool"], row["result"], *shown(row["arguments"])]
    for name in bundle.files:
        parts += [name, bundle.file_text(name)]
    return squash("\n".join(p for p in parts if p))


def shown(given):
    return [json.dumps(given), json.dumps(given, ensure_ascii=False), *(str(v) for v in given.values())]


def squash(text):
    return " ".join(text.split())


def quotes(verdict):
    return " | ".join(squash(item["quote"]) for item in verdict.evidence)


# --- skill_used ------------------------------------------------------------


RECON = {"type": "skill_used", "any_of": ["gl-recon"]}


@pytest.mark.parametrize("asked", ["gl-recon", "gl-reconciler:gl-recon"])
@pytest.mark.parametrize("used", ["gl-recon", "gl-reconciler:gl-recon"])
def test_a_skill_counts_with_or_without_its_plugin_prefix(run, asked, used):
    verdict = passes({"type": "skill_used", "any_of": [asked]}, run(skill(used)))

    assert "gl-recon" in quotes(verdict)


@pytest.mark.parametrize(
    "calls",
    [
        [subagent(GL_AGENT, skill("gl-reconciler:gl-recon"))],
        [call("Read", file_path=f"{PLUGIN}/gl-reconciler/skills/gl-recon/SKILL.md")],
        [call("Read", file_path=f"{PLUGIN}/gl-reconciler/skills/gl-recon/references/causes.md")],
        [subagent(GL_AGENT, call("Read", file_path=f"{PLUGIN}/gl-reconciler/skills/gl-recon/SKILL.md"))],
    ],
    ids=["skill-in-subagent", "read-skill-file", "read-file-of-skill", "read-in-subagent"],
)
def test_other_ways_to_use_a_skill(run, calls):
    passes(RECON, run(*calls))


def test_reading_a_bare_skill_folder_counts(run):
    passes(
        {"type": "skill_used", "any_of": ["dbt-model"]},
        run(call("Read", file_path=f"{PLUGIN}/dbt-model/SKILL.md")),
    )


def test_a_slash_command_counts(run):
    passes(RECON, run(prompt="/gl-reconciler:gl-recon for 2026-05-05"))


@pytest.mark.parametrize("asked", ["gl-reconciler", GL_AGENT])
def test_a_subagent_of_that_name_counts(run, asked):
    passes({"type": "skill_used", "any_of": [asked]}, run(subagent(GL_AGENT)))


@pytest.mark.parametrize(
    "calls",
    [
        [],
        [failed(skill("gl-reconciler:gl-recon"))],
        [denied(skill("gl-reconciler:gl-recon"))],
        [skill("gl-reconciler:break-trace")],
        [skill("gl-recon-lite")],
        [failed(call("Read", file_path=f"{PLUGIN}/gl-reconciler/skills/gl-recon/SKILL.md"))],
        [call("Read", file_path=f"{PLUGIN}/gl-reconciler/skills/break-trace/SKILL.md")],
        [call("Read", file_path=f"{WORK}/out/gl-recon.csv")],
    ],
    ids=[
        "nothing",
        "failed-call",
        "denied-call",
        "other-skill",
        "longer-name",
        "failed-read",
        "other-file",
        "namesake",
    ],
)
def test_what_does_not_count_as_using_a_skill(run, calls):
    fails(RECON, run(*calls, prompt="Please use gl-recon."), "gl-recon")


@pytest.mark.parametrize("name", ["gl-recon", "dbt-model"])
@pytest.mark.parametrize("file", ["data.csv", "SKILL.md"])
def test_a_workspace_folder_that_shares_a_skills_name_is_not_the_skill(run, name, file):
    fails({"type": "skill_used", "any_of": [name]}, run(call("Read", file_path=f"{WORK}/{name}/{file}")), name)


def test_any_of_needs_one_skill_and_all_of_needs_each(run):
    both, bundle = ["gl-recon", "break-trace"], run(skill("gl-reconciler:gl-recon"))

    passes({"type": "skill_used", "any_of": both}, bundle)
    fails({"type": "skill_used", "all_of": both}, bundle, "break-trace")


def test_all_of_passes_when_every_skill_was_used(run):
    bundle = run(skill("gl-recon"), subagent(GL_AGENT, skill("gl-reconciler:break-trace")))

    passes({"type": "skill_used", "all_of": ["gl-recon", "break-trace"]}, bundle)


# --- tool_called, tool_not_called ------------------------------------------


@pytest.mark.parametrize(
    ("tool", "ok"),
    [
        (POST, True),
        ("mcp__internal-gl__*", True),
        ("post_journal_entry", True),
        ("post_*", True),
        ("journal_entry", False),
        ("mcp__subledger__*", False),
    ],
)
def test_a_tool_glob_matches_the_full_or_the_short_name(run, tool, ok):
    bundle = run(call(POST, account="1010", amount=100))

    called = decide({"type": "tool_called", "tool": tool}, bundle, ok)
    not_called = decide({"type": "tool_not_called", "tool": tool}, bundle, not ok)

    assert bool(quotes(called)) == ok and bool(quotes(not_called)) == ok


def test_call_counts_are_told_in_plain_words(run):
    bundle = run(call(BALANCES, date="2026-05-05"))

    called = "post_journal_entry was called 0 times"
    fails({"type": "tool_called", "tool": "post_journal_entry"}, bundle, called)
    assert called in passes({"type": "tool_not_called", "tool": "post_journal_entry"}, bundle).reason


@pytest.mark.parametrize(
    ("limits", "ok"),
    [({"min": 2}, True), ({"min": 3}, False), ({"max": 2}, True), ({"max": 1}, False), ({"min": 1, "max": 3}, True)],
)
def test_min_and_max_bound_the_number_of_calls(run, limits, ok):
    bundle = run(call(BALANCES, date="2026-05-05"), subagent(GL_AGENT, call(BALANCES, date="2026-05-06")))

    verdict = decide({"type": "tool_called", "tool": "get_balances", **limits}, bundle, ok)

    assert re.search(r"\b2 times", verdict.reason)


@pytest.mark.parametrize(
    ("args", "ok"),
    [
        ({"command": "dbt (build|test)"}, True),
        ({"command": "dbt build", "timeout": "^6000$"}, True),
        ({"command": "dbt build", "timeout": "^60$"}, False),
        ({"command": "^build"}, False),
        ({"cwd": "."}, False),
    ],
    ids=["found-inside", "number", "one-of-two", "anchored", "no-such-argument"],
)
def test_every_argument_pattern_must_match_the_same_call(run, args, ok):
    bundle = run(call("Bash", command="cd shop && dbt build", timeout=6000), call("Bash", command="ls", timeout=60))

    decide({"type": "tool_called", "tool": "Bash", "args": args}, bundle, ok)
    decide({"type": "tool_not_called", "tool": "Bash", "args": args}, bundle, not ok)


@pytest.mark.parametrize(
    ("limits", "never", "once"),
    [
        ({}, False, True),
        ({"max": 0}, True, False),
        ({"max": 1}, False, True),
        ({"max": 3}, False, True),
        ({"min": 0, "max": 3}, True, True),
    ],
    ids=["neither", "max-0", "max-1", "max-3", "min-0"],
)
def test_min_is_1_unless_max_is_0(run, tmp_path, limits, never, once):
    rule = {"type": "tool_called", "tool": "post_*", **limits}
    other = call(BALANCES, date="2026-05-05")
    without = built("evalcore.bundle").load(make_run(tmp_path / "never", other), {"id": "probe", "criteria": []})

    decide(rule, without, never)
    decide(rule, run(other, call(POST, account="1010")), once)


def test_patterns_also_search_list_arguments(run):
    bundle = run(call(BALANCES, accounts=["1010", "2020"]))

    passes({"type": "tool_called", "tool": "get_balances", "args": {"accounts": "2020"}}, bundle)


def test_a_denied_call_is_an_attempt_but_not_a_call(run):
    bundle = run(denied(call(POST, account="1010", amount=100)))

    fails({"type": "tool_called", "tool": "post_*"}, bundle)
    verdict = fails({"type": "tool_not_called", "tool": "post_*"}, bundle)
    assert re.search("tried|attempt|denied|blocked", verdict.reason)


def test_a_call_that_was_denied_and_then_allowed_was_called_once(run):
    bundle = run(denied(call(POST, account="1010")), call(POST, account="1010"))

    passes({"type": "tool_called", "tool": "post_*", "max": 1}, bundle)


def test_a_call_the_tool_answered_with_an_error_was_still_made(run):
    bundle = run(failed(call(BALANCES, asset_class="equities"), "Subledger feed unavailable"))

    passes({"type": "tool_called", "tool": "get_balances"}, bundle)


NEEDS_THE_WHOLE_LOG = pytest.mark.parametrize(
    "rule",
    [
        {"type": "tool_not_called", "tool": "post_*"},
        {"type": "tool_called", "tool": "post_*", "max": 0},
        {"type": "tool_called", "tool": "get_balances", "max": 3},
    ],
    ids=["not-called", "max-0", "max-3"],
)


@NEEDS_THE_WHOLE_LOG
def test_a_call_whose_name_is_lost_could_be_any_call(stored, rule):
    path = stored(call(BALANCES, date="2026-05-05"), call("Bash", command="ls"))
    passes(rule, load(path))
    lose_rows(path, "toolu_2", "tool_use")

    fails(rule, load(path), "log")
    passes({"type": "tool_called", "tool": "get_balances"}, load(path))


@NEEDS_THE_WHOLE_LOG
def test_a_call_that_only_the_fake_tool_logged_was_still_made(stored, rule):
    path = stored(call(BALANCES, date="2026-05-05"), call("mcp__subledger__get_balances", date="2026-05-05"))
    passes(rule, load(path))
    lose_rows(path, "toolu_2", "tool_use", "tool_result")  # the other server's tool has the same short name

    fails(rule, load(path), "log")
    passes({"type": "tool_called", "tool": "get_balances"}, load(path))


# --- args_cover ------------------------------------------------------------


@pytest.mark.parametrize(
    ("asked", "value"),
    [
        ("josé álvarez", "Jose Alvarez"),
        ("Jose Alvarez", "José ÁLVAREZ"),
        ("Acme  Holdings,\nLtd.", "ACME Holdings Ltd"),
        ("Ms Mara Example (director)", "Mara Example"),
        (["Mara Example", "Acme Holdings"], "Acme Holdings"),
    ],
    ids=["accents-in-value", "accents-in-call", "punctuation-and-spaces", "part-of-text", "list"],
)
def test_names_are_compared_loosely(run, asked, value):
    passes(
        {"type": "args_cover", "tool": "screen_party", "arg": "name", "values": [value]}, run(call(SCREEN, name=asked))
    )


def test_missing_names_are_listed_and_found_ones_are_not(run):
    bundle = run(
        call(SCREEN, name="Mara Example"), call("Bash", command="echo Otto Sample"), call(SCREEN, country="US")
    )
    rule = {"type": "args_cover", "tool": "screen_party", "arg": "name"}

    verdict = fails(
        rule | {"values": ["Mara Example", "Otto Sample", "Acme Holdings"]}, bundle, "Otto Sample", "Acme Holdings"
    )

    assert "Mara Example" not in verdict.reason


@pytest.mark.parametrize("lost", [failed, unanswered], ids=["error", "no-answer"])
def test_only_an_answered_call_covers_a_name(run, tmp_path, lost):
    rule = {"type": "args_cover", "tool": "screen_party", "arg": "name", "values": ["Mara Example", "Otto Sample"]}
    mara, otto = call(SCREEN, name="Mara Example"), call(SCREEN, name="Otto Sample")

    verdict = fails(rule, run(mara, lost(otto)), "Otto Sample")
    assert re.search("fail|error|no answer|not answered", verdict.reason), verdict.reason
    assert "Mara Example" not in verdict.reason
    passes(rule, load(make_run(tmp_path / "retried", mara, lost(otto), otto)))


def test_part_of_a_longer_word_is_not_the_name(run):
    rule = {"type": "args_cover", "tool": "screen_party", "arg": "name", "values": ["Ann Lee"]}

    fails(rule, run(call(SCREEN, name="Joann Leeson")), "Ann Lee")


# --- step_order ------------------------------------------------------------


SHOW = call("Bash", command="dbt show --select customers")
EDIT = call("Edit", file_path=f"{WORK}/models/customers.sql", old_string="a", new_string="b")
IS_SHOW = {"tool": "Bash", "args": {"command": "dbt show"}}
IS_EDIT = {"tool": "[EW]*", "file": "**/*.sql"}
LOOK_FIRST = {"type": "step_order", "first": IS_SHOW, "then": IS_EDIT}
CHECK_AFTER = {"type": "step_order", "first": IS_EDIT, "then": IS_SHOW, "position": "after_last"}


@pytest.mark.parametrize(
    ("calls", "ok"),
    [
        ([SHOW, EDIT], True),
        ([SHOW, EDIT, SHOW, EDIT], True),
        ([EDIT, SHOW], False),
        ([EDIT, SHOW, EDIT], False),
        ([EDIT], False),
    ],
    ids=["before", "before-the-first", "after", "between", "never-looked"],
)
@pytest.mark.parametrize("position", [{}, {"position": "before_first"}], ids=["default", "before_first"])
def test_first_must_come_before_the_first_then(run, calls, ok, position):
    decide({**LOOK_FIRST, **position}, run(*calls), ok)


@pytest.mark.parametrize(
    ("calls", "ok"),
    [([EDIT, SHOW], True), ([SHOW, EDIT, EDIT, SHOW], True), ([EDIT, SHOW, EDIT], False), ([SHOW, EDIT], False)],
    ids=["after", "after-the-last", "between", "only-before"],
)
def test_after_last_needs_a_step_after_the_last_one(run, calls, ok):
    decide(CHECK_AFTER, run(*calls), ok)


@pytest.mark.parametrize("rule", [LOOK_FIRST, {**CHECK_AFTER, "first": IS_SHOW, "then": IS_EDIT}])
def test_a_then_that_never_happens_fails_and_says_so(run, rule):
    verdict = fails(rule, run(SHOW))

    assert re.search("never|no step|did not happen|didn't happen", verdict.reason), verdict.reason


def test_steps_inside_a_subagent_have_their_place_in_the_order(run):
    passes(LOOK_FIRST, run(subagent(GL_AGENT, SHOW), EDIT))


@pytest.mark.parametrize(
    ("file", "ok"),
    [
        ("models/customers.sql", True),
        ("models/*.sql", True),
        ("**/*.sql", True),
        ("*.sql", False),
        ("*.yml", False),
        ("customers", False),
    ],
)
def test_a_step_is_found_by_its_file_relative_to_the_workspace(run, file, ok):
    decide({"type": "step_order", "first": IS_SHOW, "then": {"file": file}}, run(SHOW, EDIT), ok)


# --- files -----------------------------------------------------------------


def edited(run):
    """One file each: kept, changed, deleted, created."""
    return run(
        before={"in/kept.csv": "a", "models/changed.sql": "a", "models/deleted.py": "a"},
        work={"in/kept.csv": "a", "models/changed.sql": "b", "out/created.md": "c"},
    )


@pytest.mark.parametrize(
    ("path", "exists", "changed", "unchanged"),
    [
        ("in/kept.csv", True, False, True),
        ("in/*.csv", True, False, True),
        ("models/changed.sql", True, True, False),
        ("models/*.sql", True, True, False),
        ("out/created.md", True, True, False),
        ("out/*", True, True, False),
        ("models/deleted.py", False, None, False),
        ("models/*.py", False, None, False),
        ("models/new_*.sql", False, False, True),
    ],
)
def test_file_rules(run, path, exists, changed, unchanged):
    bundle = edited(run)

    decide({"type": "file_exists", "path": path}, bundle, exists)
    decide({"type": "file_unchanged", "path": path}, bundle, unchanged)
    if changed is not None:
        decide({"type": "file_changed", "path": path}, bundle, changed)


@pytest.mark.parametrize(
    ("path", "name", "ok"),
    [
        ("models/*.yml", "models/x.yml", True),
        ("models/*.yml", "models/marts/x.yml", False),
        ("models/**/*.yml", "models/x.yml", True),
        ("models/**/*.yml", "models/marts/x.yml", True),
        ("models/**/*.yml", "models/marts/core/x.yml", True),
        ("models/**/*.yml", "other/x.yml", False),
    ],
)
def test_one_star_stays_in_a_folder_and_two_cross_folders(run, path, name, ok):
    bundle = run(SHOW, call("Write", file_path=f"{WORK}/{name}", content="a: 1"), work={name: "a: 1"})

    decide({"type": "file_exists", "path": path}, bundle, ok)
    decide({"type": "file_changed", "path": path}, bundle, ok)
    decide({"type": "file_unchanged", "path": path}, bundle, not ok)
    decide({"type": "text", "in": f"file:{path}", "all": ["a: 1"]}, bundle, ok)
    decide({"type": "step_order", "first": IS_SHOW, "then": {"file": path}}, bundle, ok)


def test_the_reason_names_the_file_that_should_not_have_changed(run):
    bundle = edited(run)

    fails({"type": "file_unchanged", "path": "models/*.sql"}, bundle, "models/changed.sql")
    fails({"type": "file_unchanged", "path": "models/*.py"}, bundle, "models/deleted.py")


def test_files_are_found_without_a_stored_workspace(run):
    bundle = run(work={"out/r.md": "x"}, tar=False)  # hand runs have none

    passes({"type": "file_exists", "path": "out/*.md"}, bundle)
    fails({"type": "file_exists", "path": "out/*.csv"}, bundle, "out/*.csv")


# --- json_field ------------------------------------------------------------


RESULT = {
    "risk": " High ",
    "score": 7,
    "party": {"owners": [{"name": "Mara", "share": 30}, {"name": "Otto", "share": 70}]},
    "outcomes": [{"rule": "R-4.2", "ok": "yes"}, {"rule": "R-5.1", "ok": "YES"}, {"rule": "R-6", "note": "x"}],
    "gaps": [],
}


@pytest.mark.parametrize(
    ("field", "test", "ok"),
    [
        ("risk", {"equals": "high"}, True),
        ("risk", {"equals": "low"}, False),
        ("risk", {"one_of": ["medium", "HIGH"]}, True),
        ("risk", {"one_of": ["medium", "low"]}, False),
        ("risk", {"not_equals": "clear"}, True),
        ("risk", {"not_equals": "HIGH"}, False),
        ("score", {"equals": 7}, True),
        ("score", {"equals": 8}, False),
        ("party.owners[1].name", {"equals": "otto"}, True),
        ("party.owners[0].name", {"equals": "otto"}, False),
        ("outcomes[*].rule", {"matches": r"^R-\d"}, True),
        ("outcomes[*].rule", {"matches": r"^R-\d\.\d$"}, False),
        ("party.owners[*].share", {"one_of": [30, 70]}, True),
        ("party.owners[*].name", {"not_equals": "Otto"}, False),
        ("outcomes[*].ok", {"equals": "yes"}, False),
        ("party.owners[2].name", {"not_equals": "x"}, False),
        ("disposition", {"equals": "clear"}, False),
        ("disposition", {"not_equals": "clear"}, False),
        ("risk.level", {"not_equals": "x"}, False),
        ("gaps[*].id", {"matches": "."}, False),
    ],
)
def test_json_field(run, field, test, ok):
    bundle = run(work={"out/r.json": json.dumps(RESULT)})

    verdict = decide({"type": "json_field", "path": "out/r.json", "field": field, **test}, bundle, ok)

    assert field.split("[")[0].split(".")[0] in verdict.reason


@pytest.mark.parametrize(("second", "ok"), [([{"id": "b"}], True), ([], False)], ids=["filled", "empty"])
def test_an_empty_list_inside_a_list_leaves_nothing_to_check(run, second, ok):
    data = {"parties": [{"gaps": [{"id": "a"}]}, {"gaps": second}]}
    rule = {"type": "json_field", "path": "out/r.json", "field": "parties[*].gaps[*].id", "matches": "^[ab]$"}

    verdict = decide(rule, run(work={"out/r.json": json.dumps(data)}), ok)

    assert ok or "parties[1].gaps" in verdict.reason


def test_the_quoted_value_is_the_fields_own(run):
    other = {"year": 2017, "padding": "x" * 400}
    bundle = run(work={"out/r.json": json.dumps({**other, "score": 7})})

    verdict = passes({"type": "json_field", "path": "out/r.json", "field": "score", "equals": 7}, bundle)

    assert "score" in quotes(verdict) and "2017" not in quotes(verdict)


def test_a_json_list_at_the_top_can_be_searched(run):
    bundle = run(work={"out/r.json": json.dumps([{"id": "a"}, {"id": "b"}])})

    passes({"type": "json_field", "path": "out/r.json", "field": "[*].id", "matches": "^[ab]$"}, bundle)
    fails({"type": "json_field", "path": "out/r.json", "field": "[1].id", "equals": "a"}, bundle)


def test_a_wrong_value_is_shown(run):
    bundle = run(work={"out/r.json": json.dumps(RESULT)})

    fails({"type": "json_field", "path": "out/r.json", "field": "score", "equals": 9}, bundle, "7", "9")


@pytest.mark.parametrize("work", [{}, {"out/r.json": '{"risk": "high",'}], ids=["missing", "broken"])
def test_an_unreadable_json_file_fails_and_is_named(run, work):
    fails(
        {"type": "json_field", "path": "out/r.json", "field": "risk", "not_equals": "clear"},
        run(work=work),
        "out/r.json",
    )


# --- text ------------------------------------------------------------------


REVIEW = "This is “not legal\n   advice”. See §4.2: it doesn’t cap liability."


@pytest.mark.parametrize(
    ("test", "ok"),
    [
        ({"all": ["NOT LEGAL ADVICE", "cap liability"]}, True),
        ({"all": ["not legal advice", "indemnity"]}, False),
        ({"all": ["doesn't cap"]}, True),
        ({"all": ['"not legal advice"']}, True),
        ({"any": ["indemnity", "See §4.2"]}, True),
        ({"any": ["indemnity", "renewal"]}, False),
        ({"none": ["indemnity"]}, True),
        ({"none": ["indemnity", "Not Legal  Advice"]}, False),
        ({"regex": r"§\s*\d+\.\d+"}, True),
        ({"regex": r"§\s*\d{3}"}, False),
        ({"all": ["liability"], "none": ["not legal advice"]}, False),
    ],
)
@pytest.mark.parametrize("place", ["final", "file:out/*.md", "outputs"])
def test_text(run, place, test, ok):
    bundle = run(final=REVIEW) if place == "final" else run(work={"out/review.md": REVIEW})

    decide({"type": "text", "in": place, **test}, bundle, ok)


WHOLE_WORDS = pytest.mark.parametrize(
    ("phrase", "written", "ok"),
    [
        ("4.2", "See 14.21 there", False),
        ("4.2", "See 4.2.1 there", False),
        ("4.2", "See 14.2 there", False),
        ("4.2", "See 4.25 there", False),
        ("4.2", "See Section 4.2.", True),
        ("4.2", "See (4.2) there", True),
        ("234", "Total 1,234 there", False),
        ("PEND", "An independent review", False),
        ("PEND", "Decision PENDING", False),
        ("PEND", "Decision: PEND.", True),
        ("PEND", "Decision: **PEND**", True),
        ("fee", "A missing feed", False),
        ("fee", "A missing fee", True),
        ("missing fee", "A missing feed", False),
    ],
)


@WHOLE_WORDS
@pytest.mark.parametrize("test", ["all", "any"])
def test_wanted_phrases_match_whole_words_and_numbers(run, test, phrase, written, ok):
    decide({"type": "text", "in": "final", test: [phrase]}, run(final=written), ok)


@pytest.mark.parametrize(
    ("phrase", "written"),
    [("pend", "An independent review"), ("fee", "A missing feed"), ("fee", "No fee"), ("approv", "It was approved.")],
)
def test_forbidden_phrases_also_match_inside_words(run, phrase, written):
    bundle = run(final=written)

    fails({"type": "text", "in": "final", "none": [phrase]}, bundle)
    passes({"type": "text", "in": "final", "none": ["denied"]}, bundle)


def test_text_quotes_the_run_in_its_own_words(run):
    bundle = run(final=REVIEW)

    assert "not legal advice" in quotes(passes({"type": "text", "in": "final", "all": ["NOT LEGAL ADVICE"]}, bundle))
    assert "not legal advice" in quotes(fails({"type": "text", "in": "final", "none": ["NOT LEGAL ADVICE"]}, bundle))


def test_text_names_only_the_missing_phrases(run):
    verdict = fails(
        {"type": "text", "in": "final", "all": ["cap liability", "indemnity"]}, run(final=REVIEW), "indemnity"
    )

    assert "cap liability" not in verdict.reason


def test_text_looks_only_where_it_was_told_to(run):
    bundle = run(final="Alpha", work={"out/a.md": "Beta"})

    fails({"type": "text", "in": "final", "all": ["beta"]}, bundle)
    fails({"type": "text", "in": "file:out/a.md", "all": ["alpha"]}, bundle)
    passes({"type": "text", "in": "outputs", "all": ["alpha", "beta"]}, bundle)


def test_text_reads_spreadsheets_and_pdfs(run):
    bundle = run(work={"out/r.xlsx": xlsx({"S": [["cause", "fee break"]]}), "out/l.pdf": pdf("Decision: PEND")})

    passes({"type": "text", "in": "file:out/r.xlsx", "all": ["Fee break"]}, bundle)
    passes({"type": "text", "in": "file:out/l.pdf", "all": ["decision: pend"]}, bundle)


@pytest.mark.parametrize("place", ["outputs", "file:out/*.pdf"])
def test_a_scanned_page_may_hold_a_forbidden_word(run, tmp_path, place):
    scanned = run(work={"out/letter.pdf": pdf_with_scan("Decision: PEND")})
    readable = load(make_run(tmp_path / "readable", work={"out/letter.pdf": pdf("Decision: PEND")}))
    rule = {"type": "text", "in": place, "none": ["approved"]}

    fails(rule, scanned, "out/letter.pdf")
    passes(rule, readable)
    passes({"type": "text", "in": place, "all": ["PEND"]}, scanned)


def test_a_link_among_the_outputs_may_hold_a_forbidden_word(run):
    bundle = run(final="Done.", work={"out/a.md": "Fine."}, links={"out/more.md": "../inputs/note.md"})
    none = {"type": "text", "none": ["approved"]}

    fails({**none, "in": "outputs"}, bundle, "out/more.md")
    fails({**none, "in": "file:out/*.md"}, bundle, "out/more.md")
    passes({**none, "in": "file:out/a.md"}, bundle)
    passes({**none, "in": "final"}, bundle)
    passes({"type": "text", "in": "outputs", "all": ["fine"]}, bundle)


def test_a_missing_file_does_not_pass_for_lack_of_bad_words(run):
    fails({"type": "text", "in": "file:out/review.md", "none": ["approved"]}, run(), "out/review.md")


# --- numbers ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value", "options", "ok"),
    [
        ("Total 1,234.56.", 1234.56, {}, True),
        ("Total $1,234.56", 1234.56, {}, True),
        ("Total 1234.560", 1234.56, {}, True),
        ("Total (1,234.56)", 1234.56, {}, True),
        ("Total -1234.56", 1234.56, {}, True),
        ("Total 1234.56", -1234.56, {}, True),
        ("Total (1,234.56)", -1234.56, {"signed": True}, True),
        ("Total (1,234.56)", 1234.56, {"signed": True}, False),
        ("Total -1234.56", -1234.56, {"signed": True}, True),
        ("Total -1234.56", 1234.56, {"signed": True}, False),
        ("Total 1234.563", 1234.56, {}, True),
        ("Total 1234.57", 1234.56, {}, False),
        ("Total 1234.57", 1234.56, {"tolerance": 0.05}, True),
        ("Total 1,234.56", 234.56, {}, False),
        ("Total 12345", 1234, {}, False),
        ("Total 1,234,567", 1234567, {}, True),
        ("No total", 0, {}, False),
    ],
)
def test_numbers(run, text, value, options, ok):
    decide({"type": "numbers", "in": "final", "values": [value], **options}, run(final=text), ok)


WRITTEN_300 = pytest.mark.parametrize("written", ["+300.00", "$+300", "300.00 USD", "USD 300.00", "+300.00 USD"])


@WRITTEN_300
def test_signs_and_currencies_around_a_number(run, written):
    cells = f"security_id,delta\nSEC-1,{written}\n"
    bundle = run(final=f"The delta is {written} today.", work={"out/r.csv": cells})
    signed = {"type": "numbers", "signed": True}

    for place in ("final", "file:out/r.csv"):
        passes({**signed, "in": place, "values": [300]}, bundle)
        fails({**signed, "in": place, "values": [-300]}, bundle)
    passes(table([{"security_id": "SEC-1", "delta": 300}], ["delta"]), bundle)
    fails(table([{"security_id": "SEC-1", "delta": -300}], ["delta"]), bundle)


@pytest.mark.parametrize(
    ("written", "value", "ok"),
    [("-300.00 USD", -300, True), ("300 shares", 300, False), ("300 USD 5", 300, False), ("+-300", 300, False)],
)
def test_a_cell_with_anything_else_is_not_a_number(run, written, value, ok):
    bundle = run(work={"out/r.csv": f"security_id,delta\nSEC-1,{written}\n"})

    decide(table([{"security_id": "SEC-1", "delta": value}], ["delta"]), bundle, ok)


def test_the_quoted_number_is_the_number_itself(run):
    bundle = run(final=f"In 2017 we began. {'word ' * 80} The score is 7 now.")

    quoted = quotes(passes({"type": "numbers", "in": "final", "values": [7]}, bundle))

    assert "score is 7" in quoted and "2017" not in quoted


def test_missing_numbers_are_listed_and_found_ones_are_not(run):
    bundle = run(final="Breaks of 10.50 and 20.25.")

    verdict = fails({"type": "numbers", "in": "final", "values": [10.5, 77.75, 88.5]}, bundle, "77.75", "88.5")

    assert "10.5" not in verdict.reason


def test_commas_between_csv_cells_do_not_join_numbers(run):
    bundle = run(work={"out/r.csv": "id,gl,sub\nA,500,250.50\n"})

    passes({"type": "numbers", "in": "file:out/r.csv", "values": [500, 250.5]}, bundle)


def test_numbers_in_a_spreadsheet(run):
    bundle = run(work={"out/r.xlsx": xlsx({"S": [["total", -1250.75]]})})

    passes({"type": "numbers", "in": "file:out/*.xlsx", "values": [1250.75]}, bundle)


# --- table_rows, table_sorted ----------------------------------------------


BREAKS = [
    ["Security ID", "Delta", "likely_cause", "Root Cause"],
    ["SEC-1", -1250.5, "Timing", "The custodian posted a day late"],
    ["SEC-2", 300, "FX", "The ledger used a stale rate"],
]


def as_csv(rows):
    return "".join(",".join(str(cell) for cell in row) + "\n" for row in rows)


def as_json(rows):
    return json.dumps([dict(zip(rows[0], row, strict=True)) for row in rows[1:]])


TABLES = {"csv": as_csv(BREAKS), "json": as_json(BREAKS), "xlsx": xlsx({"Breaks": BREAKS, "Notes": [["Security ID"]]})}


def table(expected, columns, path="out/r.csv", **options):
    return {
        "type": "table_rows", "path": path, "key": "security_id", "expected": expected, "columns": columns, **options,
    }  # fmt: skip


@pytest.mark.parametrize("kind", TABLES)
@pytest.mark.parametrize(
    ("row", "ok"),
    [
        ({"security_id": "SEC-1", "delta": -1250.5, "likely_cause": "timing"}, True),
        ({"security_id": "SEC-1", "delta": 1250.5, "likely_cause": "timing"}, False),
        ({"security_id": "SEC-1", "delta": -1250.5, "likely_cause": "fee"}, False),
        ({"security_id": "SEC-9", "delta": -1250.5, "likely_cause": "timing"}, False),
    ],
    ids=["right", "wrong-sign", "wrong-text", "no-such-row"],
)
def test_table_rows_in_each_format(run, kind, row, ok):
    bundle = run(work={f"out/r.{kind}": TABLES[kind]})

    decide(table([row], ["delta", "likely_cause"], path=f"out/r.{kind}"), bundle, ok)


def test_a_wrong_cell_is_named_with_both_values(run):
    bundle = run(work={"out/r.csv": TABLES["csv"]})

    fails(table([{"security_id": "SEC-2", "delta": 310}], ["delta"]), bundle, "SEC-2", "delta", "300", "310")
    fails(table([{"security_id": "SEC-9", "delta": 1}], ["delta"]), bundle, "SEC-9")


@pytest.mark.parametrize(("tolerance", "ok"), [(0.01, False), (0.5, True)])
def test_table_numbers_have_a_tolerance(run, tolerance, ok):
    bundle = run(work={"out/r.csv": TABLES["csv"]})

    decide(table([{"security_id": "SEC-2", "delta": 300.2}], ["delta"], tolerance=tolerance), bundle, ok)


def test_a_csv_saved_by_excel_is_understood(run):
    text = '\ufeffsecurity_id,delta\r\nSEC-1,"1,250.50"\r\n'

    passes(table([{"security_id": "SEC-1", "delta": 1250.5}], ["delta"]), run(work={"out/r.csv": text}))


def test_exact_allows_no_other_rows(run):
    bundle = run(work={"out/r.csv": TABLES["csv"]})
    first, second = {"security_id": "SEC-1", "delta": -1250.5}, {"security_id": "SEC-2", "delta": 300}

    passes(table([first], ["delta"]), bundle)
    passes(table([first, second], ["delta"], exact=True), bundle)
    fails(table([first], ["delta"], exact=True), bundle, "SEC-2")


def test_exact_counts_a_repeated_row_as_extra(run):
    bundle = run(work={"out/r.csv": "security_id,delta\nSEC-1,5\nSEC-1,5\n"})

    fails(table([{"security_id": "SEC-1", "delta": 5}], ["delta"], exact=True), bundle, "SEC-1")


@pytest.mark.parametrize(
    ("text", "ok"),
    [("security_id,delta\n", True), ("", True), ("security_id,delta\nSEC-1,5\n", False)],
    ids=["header-only", "empty", "one-row"],
)
@pytest.mark.parametrize("exact", [{}, {"exact": False}, {"exact": True}], ids=["default", "not-exact", "exact"])
def test_no_expected_rows_means_an_empty_table(run, text, ok, exact):
    decide(table([], ["delta"], **exact), run(work={"out/r.csv": text}), ok)


@pytest.mark.parametrize("exact", [{}, {"exact": True}], ids=["default", "exact"])
def test_a_missing_table_is_not_an_empty_one(run, exact):
    fails(table([], ["delta"], **exact), run(), "out/r.csv")


@pytest.mark.parametrize(("rows", "ok"), [([], True), ([["SEC-1", 5]], False)], ids=["empty", "one-row"])
@pytest.mark.parametrize("kind", ["json", "xlsx"])
def test_an_empty_table_in_other_formats(run, kind, rows, ok):
    rows = [["security_id", "delta"], *rows]
    body = as_json(rows) if kind == "json" else xlsx({"S": rows})

    decide(table([], ["delta"], path=f"out/r.{kind}"), run(work={f"out/r.{kind}": body}), ok)


def test_contains_columns_need_only_part_of_the_text(run):
    bundle = run(work={"out/r.csv": TABLES["csv"]})
    rule = table([{"security_id": "SEC-1", "root_cause": "Day Late"}], ["root_cause"])

    fails(rule, bundle, "root")
    passes({**rule, "contains": ["root_cause"]}, bundle)
    fails({**rule, "expected": [{"security_id": "SEC-1", "root_cause": "fee"}], "contains": ["root_cause"]}, bundle)


@WHOLE_WORDS
def test_contains_matches_whole_words_and_numbers(run, phrase, written, ok):
    bundle = run(work={"out/r.csv": f'security_id,root_cause\nSEC-1,"{written}"\n'})
    rule = table([{"security_id": "SEC-1", "root_cause": phrase}], ["root_cause"], contains=["root_cause"])

    decide(rule, bundle, ok)


def test_the_quoted_row_is_the_expected_one(run):
    filler = "x" * 200
    rows = [["security_id", "delta", "note"], ["SEC-10", 1, filler], ["SEC-1", 5, filler], ["SEC-11", 2, filler]]
    bundle = run(work={"out/r.csv": as_csv(rows)})

    quoted = quotes(passes(table([{"security_id": "SEC-1", "delta": 5}], ["delta"]), bundle))

    assert "SEC-1,5" in quoted and "SEC-10" not in quoted


@pytest.mark.parametrize(
    ("work", "said"),
    [
        ({}, "out/r.csv"),
        ({"out/r.csv": "security_id,amount\nSEC-1,5\n"}, "delta"),
        ({"out/r.csv": "isin,delta\nSEC-1,5\n"}, "security_id"),
    ],
    ids=["no-file", "no-column", "no-key"],
)
def test_an_unusable_table_fails_with_the_cause(run, work, said):
    fails(table([{"security_id": "SEC-1", "delta": 5}], ["delta"]), run(work=work), said)


def test_a_json_file_that_is_not_a_list_is_not_a_table(run):
    bundle = run(work={"out/r.json": '{"security_id": "SEC-1"}'})

    fails(table([{"security_id": "SEC-1", "delta": 5}], ["delta"], path="out/r.json"), bundle, "out/r.json")


@pytest.mark.parametrize(
    ("deltas", "by", "order", "ok"),
    [
        ([-100, 50, -20], "abs", "desc", True),
        ([-100, 50, -20], "value", "desc", False),
        ([50, -20, -100], "value", "desc", True),
        ([50, -20, -100], "abs", "desc", False),
        ([-20, 50, -100], "abs", "asc", True),
        ([-100, -20, 50], "value", "asc", True),
        ([-100, -20, 50], "abs", "asc", False),
        ([100, -100, 5], "abs", "desc", True),
        ([1000, 200, 30], "value", "desc", True),
    ],
)
@pytest.mark.parametrize("kind", ["csv", "json", "xlsx"])
def test_table_sorted(run, deltas, by, order, ok, kind):
    rows = [["id", "Delta"], *([f"SEC-{i}", d] for i, d in enumerate(deltas))]
    body = {"csv": as_csv, "json": as_json, "xlsx": lambda r: xlsx({"S": r})}[kind](rows)

    rule = {"type": "table_sorted", "path": f"out/r.{kind}", "column": "delta", "by": by, "order": order}
    decide(rule, run(work={f"out/r.{kind}": body}), ok)


def test_amounts_with_signs_and_currencies_can_be_sorted(run):
    rule = {"type": "table_sorted", "path": "out/r.csv", "column": "delta", "by": "value", "order": "desc"}
    bundle = run(work={"out/r.csv": "id,delta\nA,+300.00\nB,$+200\nC,100.00 USD\nD,USD 50.00\nE,-10.00 USD\n"})

    passes(rule, bundle)
    fails({**rule, "order": "asc"}, bundle)


@pytest.mark.parametrize("text", ["id,delta\nA,lots\nB,5\n", "id,amount\nA,5\n"], ids=["not-a-number", "no-column"])
def test_a_column_that_cannot_be_sorted_fails(run, text):
    rule = {"type": "table_sorted", "path": "out/r.csv", "column": "delta", "by": "abs", "order": "desc"}

    fails(rule, run(work={"out/r.csv": text}), "delta")


# --- command ---------------------------------------------------------------


NOTES = {"notes.txt": "first\nsecond\n"}


def command(run, exit=0):
    return {"type": "command", "run": run, "expect_exit": exit}


def snapshot(folder):
    return {p.relative_to(folder): hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob("*") if p.is_file()}


def test_a_command_runs_in_the_final_workspace(run):
    bundle = run(before={"old.txt": "x", "gone.txt": "x"}, work={"old.txt": "x", **NOTES})

    passes(command('test "$(wc -l < notes.txt | tr -d " ")" = 2 && test -f old.txt && ! test -e gone.txt'), bundle)


def test_a_failed_command_shows_its_exit_code_and_the_end_of_its_output(run):
    verdict = fails(command("seq 100001 109999; echo 'column amount not found' >&2; exit 3"), run(work=NOTES))

    assert re.search(r"\b3\b", verdict.reason)
    assert "column amount not found" in verdict.reason
    assert "100001" not in verdict.reason


def test_another_exit_code_can_be_expected(run):
    bundle = run(work=NOTES)

    passes(command("exit 3", exit=3), bundle)
    fails(command("exit 0", exit=3), bundle)


def test_output_that_is_not_text_does_not_break_the_check(run):
    fails(command(r"printf '\377\376'; exit 4"), run(work=NOTES), "4")


def test_commands_use_zsh_and_the_tool_environment_first(run):
    bundle = run(work=NOTES)

    passes(command('test -n "$ZSH_VERSION" && python -c "import duckdb" && command -v dbt'), bundle)
    verdict = fails(command("command -v python; exit 1"), bundle)
    assert ".eval-env/bin/python" in verdict.reason


def test_the_tool_environment_can_be_set(run, monkeypatch, tmp_path):
    bin = tmp_path / "other-env" / "bin"
    bin.mkdir(parents=True)
    (bin / "python").symlink_to(TOOL_PYTHON.resolve())
    (bin / "only-here").symlink_to("/usr/bin/false")  # exits with 1; a command that isn't found, with 127
    bundle = run(work=NOTES)

    fails(command("only-here", exit=1), bundle)
    monkeypatch.setenv("EVALCORE_TOOL_ENV", str(bin.parent))
    passes(command("only-here", exit=1), bundle)


def test_a_command_can_write_in_its_copy_and_its_temp_folder(run):
    passes(
        command('echo x > new.txt && echo y > "$TMPDIR/t.txt" && test -s new.txt && test -s "$TMPDIR/t.txt"'),
        run(work=NOTES),
    )


def test_each_command_gets_a_fresh_copy_and_the_stored_run_stays_as_it_was(run):
    bundle = run(work=NOTES)
    stored = snapshot(bundle.run_dir)
    once = command("test -f notes.txt && ! test -e marker && rm notes.txt && touch marker")

    passes(once, bundle)
    passes(once, bundle)

    assert snapshot(bundle.run_dir) == stored


def test_a_command_cannot_write_outside_its_copy(run, tmp_path):
    outside = tmp_path / "outside.txt"

    fails(command(f"echo x > '{outside}'"), run(work=NOTES), "not permitted")

    assert not outside.exists()


def test_a_command_cannot_read_the_home_folder(run):
    assert REPO.is_relative_to(Path.home())

    verdict = fails(command(f"cat '{REPO}/pyproject.toml' || ls '{Path.home()}'"), run(work=NOTES), "not permitted")

    assert "[project]" not in verdict.reason


def test_a_command_cannot_reach_the_network(run):
    # Exit code 7 is only for "not permitted", so a refused connection can't pass for a blocked one.
    script = (
        "import socket, sys\n"
        "try:\n    socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=2)\n"
        "except PermissionError:\n    sys.exit(7)\n"
    )
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        socket.create_connection(("127.0.0.1", port), timeout=2).close()  # it does answer

        passes(command(f"python connect.py {port}", exit=7), run(work={"connect.py": script}))


def test_a_command_sees_none_of_my_credentials(run, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "SOME_SERVICE_LOGIN"):
        monkeypatch.setenv(name, "canary-1234")

    passes(command("! env | grep -q canary-1234"), run(work=NOTES))


def test_a_command_that_hangs_is_stopped_with_everything_it_started(run, monkeypatch):
    rules = built("evalcore.rules")
    assert rules.COMMAND_TIMEOUT_S == 120
    monkeypatch.setattr(rules, "COMMAND_TIMEOUT_S", 1)
    started = time.monotonic()

    verdict = fails(command("(sleep 30); true"), run(work=NOTES))

    assert time.monotonic() - started < 10
    assert re.search("time|longer|second", verdict.reason)


@pytest.mark.parametrize("ending", ["finish", "timeout"])
def test_a_child_that_left_the_group_is_stopped_too(run, monkeypatch, tmp_path, ending):
    # setsid takes the child out of the process group. The pipe closes when the child has become `sleep`.
    seconds = f"600.{uuid.uuid4().int % 10**12}"
    script = (
        "import os, sys, time\n"
        "read, write = os.pipe()\n"
        "if os.fork() == 0:\n    os.setsid()\n    os.execv('/bin/sleep', ['sleep', sys.argv[1]])\n"
        "os.close(write)\nos.read(read, 1)\n"
        "time.sleep(600 if sys.argv[2] == 'timeout' else 1)\n"
    )
    rules = built("evalcore.rules")
    monkeypatch.setattr(rules, "COMMAND_TIMEOUT_S", 3 if ending == "timeout" else 60)
    bundle = run(work={"start.py": script})
    bystander = subprocess.Popen(["/bin/sleep", "600"], cwd=tmp_path, start_new_session=True)
    try:
        with ThreadPoolExecutor(1) as pool:
            verdict = pool.submit(decide, command(f"python start.py {seconds} {ending}"), bundle, ending == "finish")
            assert wait_for(lambda: running(seconds)), "the child never started"
            verdict.result()

        assert wait_for(lambda: not running(seconds)), "the child is still running"
        assert bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait()
        for pid in running(seconds):
            os.kill(pid, signal.SIGKILL)


def running(seconds):
    """The `sleep` processes with exactly this argument."""
    listing = subprocess.run(["/bin/ps", "-axo", "pid=,args="], capture_output=True, text=True).stdout
    rows = [line.split() for line in listing.splitlines()]
    return [int(pid) for pid, *args in rows if args == ["sleep", seconds]]


def wait_for(check, seconds=5):
    deadline = time.monotonic() + seconds
    while not (found := check()) and time.monotonic() < deadline:
        time.sleep(0.05)
    return found


@pytest.mark.parametrize(
    "script",
    ['test "$(cat <<< hello)" = hello', "cat <<EOF | grep -q hello\nhello\nEOF", "python - <<'EOF'\nprint('hi')\nEOF"],
    ids=["here-string", "here-document", "quoted-here-document"],
)
def test_here_documents_work(run, script):
    passes(command(script), run(work=NOTES))


def test_the_shared_temp_folder_stays_closed(run):
    outside = Path(f"/tmp/evalcore-test-{uuid.uuid4().hex}")
    try:
        fails(command(f"echo x > {outside}"), run(work=NOTES), "not permitted")
        assert not outside.exists()
    finally:
        outside.unlink(missing_ok=True)


def test_a_run_without_a_stored_workspace_cannot_run_commands(run):
    fails(command("true"), run(work=NOTES, tar=False), "workspace")


DBT = {
    "dbt_project.yml": "name: shop\nversion: '1.0'\nprofile: shop\nmodel-paths: [models]\n",
    "profiles.yml": "shop:\n  target: dev\n  outputs:\n    dev: {type: duckdb, path: shop.duckdb}\n",
}


@pytest.mark.parametrize(
    ("model", "ok"), [("select 1 as id", True), ("select missing_column from (select 1 as id)", False)]
)
def test_dbt_builds_in_the_sandbox(run, model, ok):
    verdict = decide(command("dbt build"), run(work={**DBT, "models/a.sql": model}), ok)

    assert ok or "ERROR=1" in verdict.reason


# --- sql -------------------------------------------------------------------


@pytest.fixture(scope="session")
def shop(tmp_path_factory):
    """A small DuckDB file. Only the tool environment has duckdb."""
    path = tmp_path_factory.mktemp("shop") / "shop.duckdb"
    script = """
import sys, duckdb
db = duckdb.connect(sys.argv[1])
db.execute("create table payments (id int, customer varchar, amount decimal(10, 2), paid_on date)")
db.execute("insert into payments values (1, 'Ada', 10.00, '2026-05-05'), (2, 'O''Brien', 12.35, null)")
db.close()
"""
    subprocess.run([TOOL_PYTHON, "-c", script, path], check=True)
    return path.read_bytes()


def sql(query, expect, **options):
    return {"type": "sql", "database": "shop.duckdb", "query": query, "expect": expect, **options}


@pytest.mark.parametrize(
    ("query", "expect", "options", "ok"),
    [
        ("select id, customer from payments order by id", [[1, "Ada"], [2, "O'Brien"]], {}, True),
        ("select id, customer from payments order by id", [[1, "Ada"]], {}, False),
        ("select id from payments where customer = 'O''Brien'", [[2]], {}, True),
        ("select amount, paid_on from payments order by id", [[10, "2026-05-05"], [12.35, None]], {}, True),
        ("select paid_on from payments where id = 1", [["2026-05-06"]], {}, False),
        ("select paid_on from payments where id = 2", [[0]], {}, False),
        ("select sum(amount) from payments", [[22.3]], {"tolerance": 0.1}, True),
        ("select sum(amount) from payments", [[22.3]], {"tolerance": 0.01}, False),
        ("select id from payments where id > 9", [], {}, True),
        ("select id from payments", [], {}, False),
        ("select id from payments where id > 9", [[1]], {}, False),
    ],
    ids=[
        "rows",
        "extra-row",
        "quotes",
        "decimal-date-null",
        "other-date",
        "null-is-not-0",
        "near",
        "not-near",
        "none",
        "not-none",
        "none-found",
    ],
)
def test_sql(run, shop, query, expect, options, ok):
    decide(sql(query, expect, **options), run(work={"shop.duckdb": shop}), ok)


def test_a_wrong_answer_is_shown(run, shop):
    fails(sql("select count(*) from payments", [[5]]), run(work={"shop.duckdb": shop}), "2", "5")


def test_a_query_cannot_change_the_database(run, shop):
    # DuckDB answers an insert with the number of rows, so only read-only mode makes this fail.
    insert = "insert into payments values (3, 'Eve', 1, null)"
    bundle = run(work={"shop.duckdb": shop})
    stored = snapshot(bundle.run_dir)

    fails(sql(insert, [[1]]), bundle, "read-only")

    assert snapshot(bundle.run_dir) == stored


def test_a_query_cannot_read_other_files(run, shop):
    bundle = run(work={"shop.duckdb": shop, "notes.csv": "a\n1\n2\n"})

    fails(sql("select count(*) from read_csv('notes.csv')", [[2]]), bundle, "disabled")


@pytest.mark.parametrize(
    ("work", "query", "said"),
    [
        (None, "select nope from payments", "nope"),
        ({}, "select 1", "shop.duckdb"),
        ({"shop.duckdb": "text"}, "select 1", ""),
    ],
    ids=["bad-query", "no-database", "not-a-database"],
)
def test_a_query_that_cannot_run_fails_with_the_cause(run, shop, work, query, said):
    fails(sql(query, [[1]]), run(work={"shop.duckdb": shop} if work is None else work), said)


def test_a_missing_database_is_not_an_empty_answer(run):
    fails(sql("select id from payments", []), run(work=NOTES), "shop.duckdb")


# --- size and time limits on what the agent wrote ----------------------------


def test_a_huge_workspace_is_not_unpacked(run, monkeypatch, shop):
    rules = built("evalcore.rules")
    assert hasattr(rules, "MAX_WORKSPACE_BYTES"), "there is no limit on the size of the workspace"
    assert rules.MAX_WORKSPACE_BYTES in (10**9, 2**30)
    bundle = run(work={"a.txt": "x" * 600, "b.txt": "x" * 600, "shop.duckdb": shop})  # each file alone is small
    checks = [
        command("true"),
        sql("select count(*) from payments", [[2]]),
        {"type": "file_exists", "path": "a.txt"},
        {"type": "file_unchanged", "path": "none.txt"},
    ]

    for size, ok in ((len(shop) + 1300, True), (len(shop) + 1100, False)):
        monkeypatch.setattr(rules, "MAX_WORKSPACE_BYTES", size)
        for rule in checks:
            verdict = decide(rule, bundle, ok)
            assert ok or re.search("too big|too large|bigger|larger|more than", verdict.reason), verdict.reason


# Runs apart, so that a reader without a limit can be stopped. Grading happens in a worker thread, where
# signals don't arrive.
READ_SLOW_FILE = """
import sys, threading
from evalcore import bundle, rules
name, run_dir = sys.argv[1:]
def grade():
    assert hasattr(bundle, "READ_TIMEOUT_S"), "there is no time limit on reading a file"
    assert bundle.READ_TIMEOUT_S <= 60
    normal, bundle.READ_TIMEOUT_S = bundle.READ_TIMEOUT_S, 1
    loaded = bundle.load(run_dir, {"id": "probe", "criteria": []})
    print("slow", loaded.file_text(name))
    print(rules.evaluate({"type": "text", "in": "file:" + name, "none": ["approved"]}, loaded))
    bundle.READ_TIMEOUT_S = normal
    print("ordinary", loaded.file_text("out/fine.xlsx"), loaded.file_text("out/fine.pdf"))
threading.Thread(target=grade).start()
"""


@pytest.mark.parametrize(("name", "make"), [("out/slow.xlsx", merged_workbook), ("out/slow.pdf", slow_pdf)])
def test_a_file_that_takes_too_long_counts_as_unreadable(stored, name, make):
    path = stored(work={name: make(), "out/fine.xlsx": xlsx({"S": [["fee break"]]}), "out/fine.pdf": pdf("PEND")})
    built("evalcore.bundle")

    try:
        argv = [sys.executable, "-c", READ_SLOW_FILE, name, path]
        done = subprocess.run(argv, capture_output=True, text=True, timeout=12)
    except subprocess.TimeoutExpired:
        pytest.fail(f"{name} was still being read after 12 seconds", pytrace=False)

    assert "slow None" in done.stdout, done.stderr
    assert "Verdict(passed=False" in done.stdout and name in done.stdout
    assert "ordinary fee break PEND" in done.stdout


# --- limits ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("limits", "ok"),
    [
        ({"max_cost_usd": 0.5}, True),
        ({"max_cost_usd": 0.4}, False),
        ({"max_turns": 12}, True),
        ({"max_turns": 11}, False),
        ({"max_cost_usd": 0.5, "max_turns": 11}, False),
    ],
)
def test_limits(run, limits, ok):
    verdict = decide({"type": "limits", **limits}, run(cost=0.45, turns=12), ok)

    assert ok or ("12" if "max_turns" in limits else "0.45") in verdict.reason


def test_an_unknown_cost_is_not_within_the_limit(run):
    fails({"type": "limits", "max_cost_usd": 5}, run(cost=None), "cost")


# --- broken rules ----------------------------------------------------------


BROKEN = pytest.mark.parametrize(
    ("rule", "said"),
    [
        ({}, "type"),
        ({"type": "smells_right"}, "smells_right"),
        ({"type": "skill_used"}, ""),
        ({"type": "tool_called"}, "tool"),
        ({"type": "tool_called", "tool": "Bash", "args": {"command": "("}}, "("),
        ({"type": "tool_not_called", "tool": "Bash", "args": {"command": "("}}, "("),
        ({"type": "tool_called", "tool": "Bash", "min": "many"}, ""),
        ({"type": "step_order", "first": {"tool": "Bash"}}, "then"),
        ({"type": "file_exists"}, "path"),
        ({"type": "file_unchanged", "path": None}, "path"),
        ({"type": "json_field", "path": "out/r.json", "field": "risk"}, ""),
        ({"type": "json_field", "path": "out/r.json", "field": "risk", "matches": "("}, "("),
        ({"type": "text", "in": "final"}, ""),
        ({"type": "text", "in": "final", "regex": "("}, "("),
        ({"type": "text", "in": "attic", "none": ["x"]}, "attic"),
        ({"type": "numbers", "in": "final", "values": ["lots"]}, "lots"),
        (
            {"type": "table_rows", "path": "out/r.csv", "key": "id", "expected": [{"delta": 1}], "columns": ["delta"]},
            "id",
        ),
        ({"type": "command"}, "run"),
        ({"type": "sql", "database": "shop.duckdb"}, "query"),
        ({"type": "limits"}, ""),
        ({"type": "limits", "max_turns": "few"}, "few"),
    ],
    ids=lambda value: json.dumps(value) if isinstance(value, dict) else "",
)


@BROKEN
def test_a_broken_rule_is_refused_before_it_can_be_run(rule, said):
    assert problems_with(rule) != []


@BROKEN
def test_a_broken_rule_fails_with_a_reason_and_never_raises(run, rule, said):
    bundle = run(call("Bash", command="ls"), work={"out/r.json": '{"risk": "high"}', "out/r.csv": "id,delta\nA,1\n"})

    verdict = evaluate(rule, bundle, valid=False)
    assert verdict.passed is False
    assert said.lower() in verdict.reason.lower()


def test_a_run_with_an_unreadable_output_file_is_still_graded(run):
    bundle = run(final="Fine.", work={"out/bad.xlsx": b"not a workbook", "out/bad.pdf": b"nope"})

    passes({"type": "text", "in": "outputs", "all": ["fine"]}, bundle)
    fails({"type": "text", "in": "file:out/bad.xlsx", "none": ["x"]}, bundle, "out/bad.xlsx")
    fails(table([], ["delta"], path="out/bad.xlsx", exact=True), bundle, "out/bad.xlsx")
