"""The test format: validation, import from disk, versions, approval and input files."""

import copy
import hashlib
import importlib
import importlib.util

import pytest
import yaml

from evalcore import folders
from evalcore.store import Store

CONFIG = {
    "id": "gl",
    "title": "Reconcile the general ledger",
    "stages": [
        {"id": "pull", "title": "Pull balances", "match": {"tools": ["mcp__internal-gl__*"]}},
        {"id": "trace", "title": "Trace causes", "match": {"skills": ["break-trace"]}},
    ],
    "tools": {
        "internal-gl": {
            "get_balances": {
                "description": "Read ledger balances",
                "input": {"type": "object", "properties": {"account": {"type": "string"}}},
                "answer": {"table": "balances", "where": {"account": "account"}},
            },
            "post_journal": {
                "description": "Post a journal entry",
                "input": {"type": "object", "properties": {}},
                "writes": True,
            },
        },
        "subledger": {
            "get_transactions": {
                "description": "Read transactions",
                "input": {"type": "object", "properties": {}},
                "answer": {"table": "transactions"},
            },
        },
    },
}

DOC = {
    "id": "five-breaks",
    "title": "Five planted breaks",
    "prompt": "Reconcile November.\nWrite out/report.csv.\n",
    "start": {"how": "named", "name": "gl:gl-recon"},
    "files": [{"path": "packet/01.txt", "from": "folder:assets/01.txt"}],
    "tools": {
        "internal-gl": {
            "tables": {"balances": [{"account": "1000", "amount": 100}]},
            "answers": {"post_journal": {"status": "queued"}},
        },
        "subledger": {"errors": {"get_transactions": "The feed is down"}},
    },
    "expected": "Five breaks, each with its cause.\n",
    "criteria": [
        {
            "id": "used",
            "text": "Uses the skill",
            "kind": "rule",
            "stage": None,
            "rule": {"type": "skill_used", "any_of": ["gl-recon"]},
        },
        {
            "id": "causes",
            "text": "Explains each cause",
            "kind": "ai",
            "stage": "trace",
            "instructions": "Pass if every break has a cause.",
            "because": "SKILL.md: 'Trace every break to its cause.'",
        },
    ],
    "run": {"tries": 3, "timeout_s": 900},
}

# DESIGN.md "Rules": type -> (required fields, optional fields, fields of which at least one is needed)
STEP = {"tool": "Bash", "args": {"command": "dbt show"}}
RULES = {
    "skill_used": ({}, {}, {"any_of": ["gl-recon"], "all_of": ["gl-recon", "break-trace"]}),
    "tool_called": ({"tool": "mcp__*"}, {"args": {"account": "^1"}, "min": 1, "max": 3}, {}),
    "tool_not_called": ({"tool": "mcp__*"}, {"args": {"account": "^1"}}, {}),
    "args_cover": ({"tool": "mcp__*", "arg": "name", "values": ["Ada"]}, {}, {}),
    "step_order": ({"first": STEP, "then": STEP}, {"position": "before_first"}, {}),
    "file_exists": ({"path": "out/*.csv"}, {}, {}),
    "file_changed": ({"path": "out/*.csv"}, {}, {}),
    "file_unchanged": ({"path": "out/*.csv"}, {}, {}),
    "json_field": (
        {"path": "out/r.json", "field": "risk"},
        {},
        {"equals": "high", "one_of": ["high", "low"], "not_equals": "clear", "matches": "^h"},
    ),
    "text": ({"in": "final"}, {}, {"all": ["a"], "any": ["b"], "none": ["c"], "regex": "a+"}),
    "numbers": ({"in": "outputs", "values": [1.5]}, {"tolerance": 0.01, "signed": True}, {}),
    "table_rows": (
        {
            "path": "out/r.csv",
            "key": "id",
            "expected": [{"id": "A", "delta": 1}],
            "columns": ["delta"],
        },
        {"tolerance": 0.01, "exact": True, "contains": ["delta"]},
        {},
    ),
    "table_sorted": ({"path": "out/r.csv", "column": "delta", "by": "abs", "order": "desc"}, {}, {}),
    "command": ({"run": "dbt build", "expect_exit": 0}, {}, {}),
    "sql": (
        {"database": "shop.duckdb", "query": "select 1", "expect": [[1]]},
        {"tolerance": 0.01},
        {},
    ),
    "limits": ({}, {}, {"max_cost_usd": 1.5, "max_turns": 30}),
}


@pytest.fixture
def cases():
    if importlib.util.find_spec("evalcore.cases") is None:
        pytest.fail("evalcore.cases is not built yet", pytrace=False)
    return importlib.import_module("evalcore.cases")


@pytest.fixture
def folder(store, tmp_path):
    return register(store, tmp_path / "gl")


def register(store, path):
    (path / "assets").mkdir(parents=True)
    (path / "SKILL.md").write_text("---\nname: gl-recon\ndescription: Reconciles.\n---\n")
    (path / "assets" / "01.txt").write_text("from the folder")
    return folders.register(store, path, folder_id=path.name, config=CONFIG)["id"]


def make_doc(**changes):
    return {**copy.deepcopy(DOC), **changes}


def with_criterion(**criterion):
    doc = make_doc()
    doc["criteria"].append({"id": "probe", "text": "Probe", **criterion})
    return doc


def with_rule(rule):
    return with_criterion(kind="rule", rule=rule)


def make_rule(name, **changes):
    """A valid rule of this type, with some fields changed."""
    required, _, one_of = RULES[name]
    return {"type": name, **copy.deepcopy(required), **dict(list(one_of.items())[:1]), **changes}


def assert_problem(problems, *words):
    """One problem mentions every word, so the reader knows what to fix and where."""
    assert isinstance(problems, list)
    assert any(all(word.lower() in problem.lower() for word in words) for problem in problems), (
        f"no problem mentions {words}: {problems}"
    )


# --- validate


def test_a_complete_test_is_valid(cases):
    assert cases.validate(make_doc(), CONFIG) == []


def test_optional_parts_can_be_left_out(cases):
    doc = {key: DOC[key] for key in ("id", "title", "prompt", "expected")}
    doc["criteria"] = [DOC["criteria"][0]]
    assert cases.validate(doc, {}) == []


@pytest.mark.parametrize("field", ["id", "title", "prompt", "expected", "criteria"])
@pytest.mark.parametrize("how", ["missing", "empty"])
def test_required_fields(cases, field, how):
    doc = make_doc()
    if how == "missing":
        del doc[field]
    else:
        doc[field] = type(doc[field])()
    assert_problem(cases.validate(doc, CONFIG), field)


@pytest.mark.parametrize("slug", ["Five Breaks", "../five", "five/breaks"])
def test_the_id_is_a_slug(cases, slug):
    assert_problem(cases.validate(make_doc(id=slug), CONFIG), "id", slug)


def test_every_problem_is_reported_at_once(cases):
    problems = cases.validate(make_doc(title="", prompt="", run={"tries": 99}), CONFIG)
    for word in ("title", "prompt", "tries"):
        assert_problem(problems, word)


def test_criterion_ids_are_unique(cases):
    doc = make_doc()
    doc["criteria"].append({**doc["criteria"][1], "text": "Another"})
    assert_problem(cases.validate(doc, CONFIG), "causes")


def test_criterion_kind_is_rule_or_ai(cases):
    doc = with_criterion(kind="vibes", instructions="Pass if it feels right.")
    assert_problem(cases.validate(doc, CONFIG), "probe", "vibes")


@pytest.mark.parametrize("extra", [{}, {"instructions": ""}])
def test_ai_criteria_need_instructions(cases, extra):
    assert_problem(cases.validate(with_criterion(kind="ai", **extra), CONFIG), "probe", "instructions")


def test_rule_criteria_need_a_rule(cases):
    assert_problem(cases.validate(with_criterion(kind="rule"), CONFIG), "probe", "rule")


def test_at_least_one_skill_used_rule(cases):
    doc = make_doc(criteria=[DOC["criteria"][1]])
    assert_problem(cases.validate(doc, CONFIG), "skill_used")


def test_the_stage_exists_in_the_folder(cases):
    doc = with_criterion(kind="ai", instructions="Pass if so.", stage="teleport")
    assert_problem(cases.validate(doc, CONFIG), "probe", "teleport")
    # The same test is wrong for a folder that has no stages.
    assert_problem(cases.validate(make_doc(tools={}), {}), "causes", "trace")


def test_start_is_named_or_natural(cases):
    assert cases.validate(make_doc(start={"how": "natural"}), CONFIG) == []
    assert_problem(cases.validate(make_doc(start={"how": "telepathy"}), CONFIG), "telepathy")


@pytest.mark.parametrize("start", [{"how": "named"}, {"how": "named", "name": ""}])
def test_a_named_start_needs_a_name(cases, start):
    assert_problem(cases.validate(make_doc(start=start), CONFIG), "start", "name")


@pytest.mark.parametrize("bad", ["/etc/passwd", "../outside.txt", "inputs/../../outside.txt"])
@pytest.mark.parametrize("where", ["path", "from", "from folder"])
def test_file_paths_stay_inside(cases, bad, where):
    entry = {
        "path": {"path": bad, "from": "files/a.txt"},
        "from": {"path": "a.txt", "from": bad},
        "from folder": {"path": "a.txt", "from": f"folder:{bad}"},
    }[where]
    assert_problem(cases.validate(make_doc(files=[entry]), CONFIG), bad)


def test_the_three_ways_to_name_a_file_are_valid(cases):
    entries = [
        {"path": "inputs/a.txt", "from": "files/a.txt"},
        {"path": "inputs/b.txt", "from": "folder:assets/01.txt"},
        {"path": "inputs/c.txt", "sha256": "0" * 64, "name": "c.txt"},
    ]
    assert cases.validate(make_doc(files=entries), CONFIG) == []


@pytest.mark.parametrize("second", ["inputs/a.txt", "./inputs/a.txt", "inputs//a.txt", "inputs/./a.txt"])
def test_two_files_cannot_have_one_destination(cases, second):
    entries = [{"path": "inputs/a.txt", "from": "files/a.txt"}, {"path": second, "from": "files/b.txt"}]
    assert_problem(cases.validate(make_doc(files=entries), CONFIG), "files", "inputs/a.txt")


def test_destinations_that_differ_only_in_case_clash(cases):
    """They are one file on a Mac's disk."""
    entries = [{"path": "inputs/a.txt", "from": "files/a.txt"}, {"path": "Inputs/A.txt", "from": "files/b.txt"}]
    assert_problem(cases.validate(make_doc(files=entries), CONFIG), "files", "Inputs/A.txt")


@pytest.mark.parametrize(
    "changes",
    [
        {"colour": "red"},
        {"run": {"tries": 3, "colour": "red"}},
        {"start": {"how": "natural", "colour": "red"}},
        {"files": [{"path": "a.txt", "from": "files/a.txt", "colour": "red"}]},
        {"criteria": [{**DOC["criteria"][0], "colour": "red"}]},
    ],
    ids=lambda changes: next(iter(changes)),
)
def test_unknown_fields_are_problems(cases, changes):
    """A misspelt field would otherwise be ignored in silence."""
    assert_problem(cases.validate(make_doc(**changes), CONFIG), "colour")


@pytest.mark.parametrize("field", ["status", "approved_by", "approved_at"])
def test_approval_is_not_part_of_the_doc(cases, field):
    assert_problem(cases.validate(make_doc(**{field: "approved"}), CONFIG), field)


@pytest.mark.parametrize(
    ("tools", "unknown"),
    [
        ({"payroll": {}}, "payroll"),
        ({"internal-gl": {"tables": {"salaries": []}}}, "salaries"),
        ({"internal-gl": {"tables": {"transactions": []}}}, "transactions"),  # the other server's
        ({"internal-gl": {"answers": {"get_salaries": {}}}}, "get_salaries"),
        ({"internal-gl": {"errors": {"get_transactions": "Down"}}}, "get_transactions"),
    ],
)
def test_tool_data_matches_the_folders_catalogue(cases, tools, unknown):
    assert_problem(cases.validate(make_doc(tools=tools), CONFIG), unknown)


@pytest.mark.parametrize("run", [{"tries": 1}, {"tries": 10}, {"timeout_s": 30}, {"timeout_s": 3600}])
def test_run_limits_include_their_ends(cases, run):
    assert cases.validate(make_doc(run=run), CONFIG) == []


@pytest.mark.parametrize(
    ("field", "value"),
    [("tries", 0), ("tries", 11), ("tries", "many"), ("timeout_s", 29), ("timeout_s", 3601)],
)
def test_run_limits(cases, field, value):
    assert_problem(cases.validate(make_doc(run={field: value}), CONFIG), field)


@pytest.mark.parametrize(
    "changes",
    [
        {"criteria": "all good"},
        {"criteria": ["all good"]},
        {"criteria": [{"kind": "rule", "rule": "skill_used"}]},
        {"files": ["a.txt"]},
        {"tools": ["internal-gl"]},
        {"start": "named"},
        {"run": 3},
    ],
    ids=lambda changes: str(changes)[:40],
)
def test_the_wrong_shape_is_a_problem_not_a_crash(cases, changes):
    """Drafts are written by an AI and edited by hand."""
    problems = cases.validate(make_doc(**changes), CONFIG)
    assert_problem(problems, next(iter(changes)).rstrip("s"))


# --- rules


def test_rule_fields_is_the_table_of_rule_types(cases):
    assert set(cases.RULE_FIELDS) == set(RULES)
    for name, (required, optional, one_of) in RULES.items():
        fields = cases.RULE_FIELDS[name]
        assert set(required) <= set(fields["required"]), name
        assert set(optional) <= set(fields["optional"]), name
        assert set(fields["required"]) | set(fields["optional"]) == {*required, *optional, *one_of}, name


@pytest.mark.parametrize("name", RULES)
def test_rules_accept_their_own_fields(cases, name):
    required, optional, one_of = RULES[name]
    for choice in one_of or [None]:
        rule = {"type": name, **required}
        if choice:
            rule[choice] = one_of[choice]
        assert cases.validate(with_rule(rule), CONFIG) == []
        assert cases.validate(with_rule({**rule, **optional}), CONFIG) == []


@pytest.mark.parametrize(("name", "field"), [(name, field) for name in RULES for field in RULES[name][0]])
def test_rules_need_their_required_fields(cases, name, field):
    rule = make_rule(name)
    del rule[field]
    assert_problem(cases.validate(with_rule(rule), CONFIG), "probe", field)


@pytest.mark.parametrize("name", [name for name in RULES if RULES[name][2]])
def test_a_rule_that_checks_nothing_is_a_problem(cases, name):
    required, _, one_of = RULES[name]
    assert_problem(cases.validate(with_rule({"type": name, **required}), CONFIG), "probe", *one_of)


@pytest.mark.parametrize("name", RULES)
def test_rules_refuse_unknown_fields(cases, name):
    assert_problem(cases.validate(with_rule(make_rule(name, colour="red")), CONFIG), "probe", "colour")


@pytest.mark.parametrize("rule", [{"type": "smells_right"}, {"path": "a.txt"}])
def test_unknown_or_missing_rule_type(cases, rule):
    assert_problem(cases.validate(with_rule(rule), CONFIG), "probe", rule.get("type", "type"))


@pytest.mark.parametrize(
    "rule",
    [
        {"type": "text", "in": "final", "regex": "(oops"},
        {"type": "json_field", "path": "r.json", "field": "risk", "matches": "(oops"},
        {"type": "tool_called", "tool": "Bash", "args": {"command": "(oops"}},
        {"type": "tool_not_called", "tool": "Bash", "args": {"command": "(oops"}},
    ],
    ids=lambda rule: rule["type"],
)
def test_regexes_must_compile(cases, rule):
    assert_problem(cases.validate(with_rule(rule), CONFIG), "probe", "(oops")


@pytest.mark.parametrize("regex", ["a{99999999999999999999}", "a{1,99999999999999999999}"])
def test_a_regex_with_an_endless_count_is_a_mistake_like_any_other(cases, regex):
    rule = {"type": "text", "in": "final", "regex": regex}
    assert_problem(cases.validate(with_rule(rule), CONFIG), "probe", "regex")


def rules_about(tool):
    """Every place where a rule names a tool."""
    return {
        "tool_called": {"type": "tool_called", "tool": tool},
        "tool_not_called": {"type": "tool_not_called", "tool": tool},
        "args_cover": {"type": "args_cover", "tool": tool, "arg": "name", "values": ["Ada"]},
        "first": {"type": "step_order", "first": {"tool": tool}, "then": STEP},
        "then": {"type": "step_order", "first": STEP, "then": {"tool": tool, "file": "*.csv"}},
    }


UNKNOWN_TOOLS = [
    "mcp__internal-gl__post_jornal",  # misspelt
    "mcp__internal_gl__post_journal",  # the server's name is misspelt
    "mcp__internal-gl__get_transactions",  # the other server's
    "post_entry*",
    "bash",
    "Bsah",
]


@pytest.mark.parametrize("place", rules_about("Bash"))
@pytest.mark.parametrize("tool", UNKNOWN_TOOLS)
def test_a_rule_names_a_tool_that_exists(cases, place, tool):
    """`tool_not_called` with a misspelt name would pass whatever the agent did."""
    assert_problem(cases.validate(with_rule(rules_about(tool)[place]), CONFIG), "probe", tool)


@pytest.mark.parametrize("place", rules_about("Bash"))
@pytest.mark.parametrize(
    "tool",
    [
        "mcp__internal-gl__post_journal",
        "post_journal",
        "post_*",
        "mcp__*",
        "mcp__*__get_*",
        "Bash",
        "[EW]*",
        "Task",
        "*",
    ],
)
def test_a_rule_may_name_tools_in_every_way_that_rules_match_them(cases, place, tool):
    assert cases.validate(with_rule(rules_about(tool)[place]), CONFIG) == []


def test_a_folder_without_fake_tools_still_has_the_built_in_ones(cases):
    doc = {key: DOC[key] for key in ("id", "title", "prompt", "expected")}
    used = DOC["criteria"][0]

    def problems(tool):
        rule = {"type": "tool_not_called", "tool": tool}
        return cases.validate({**doc, "criteria": [used, {**used, "id": "probe", "rule": rule}]}, {})

    for tool in ("Bash", "Read", "Write", "Edit", "Glob", "Grep", "Skill", "Agent"):
        assert problems(tool) == []
    assert_problem(problems("mcp__internal-gl__post_journal"), "probe", "mcp__internal-gl__post_journal")


@pytest.mark.parametrize(
    "step",
    [
        {"tool": "mcp__*"},
        {"file": "*.sql"},
        {"tool": "Edit", "file": "*.sql"},
        {"tool": "Bash", "args": {"command": "dbt (show|build)"}},
        {"file": "*.sql", "args": {"new_string": "ref\\("}},
    ],
    ids=str,
)
@pytest.mark.parametrize("place", ["first", "then"])
def test_a_step_is_named_by_tool_or_file(cases, place, step):
    rule = {"type": "step_order", "first": STEP, "then": STEP, place: step}
    assert cases.validate(with_rule(rule), CONFIG) == []


@pytest.mark.parametrize(
    ("step", "words"),
    [
        ({}, ["tool", "file"]),
        ({"args": {"command": "dbt"}}, ["tool", "file"]),
        ({"tool": "Bash", "colour": "red"}, ["colour"]),
        ({"tool": "Bash", "args": {"command": "(oops"}}, ["(oops"]),
        ({"file": "*.sql", "args": {"new_string": "(oops"}}, ["(oops"]),
        ("Bash", []),
    ],
    ids=str,
)
@pytest.mark.parametrize("place", ["first", "then"])
def test_a_wrong_step_is_a_problem(cases, place, step, words):
    rule = {"type": "step_order", "first": STEP, "then": STEP, place: step}
    assert_problem(cases.validate(with_rule(rule), CONFIG), "probe", place, *words)


@pytest.mark.parametrize(
    ("rule", "field"),
    [
        ({"type": "text", "in": "final", "regex": ""}, "regex"),
        ({"type": "json_field", "path": "r.json", "field": "risk", "matches": ""}, "matches"),
        ({"type": "tool_called", "tool": "Bash", "args": {"command": ""}}, "command"),
        ({"type": "tool_not_called", "tool": "Bash", "args": {"command": ""}}, "command"),
        (
            {"type": "step_order", "first": {"tool": "Bash", "args": {"command": ""}}, "then": {"tool": "Edit"}},
            "command",
        ),
    ],
    ids=["text", "json_field", "tool_called", "tool_not_called", "step_order"],
)
def test_an_empty_regex_is_refused_because_it_matches_everything(cases, rule, field):
    assert_problem(cases.validate(with_rule(rule), CONFIG), "probe", field)


def test_only_regex_fields_are_read_as_regexes(cases):
    """`text.all` is plain text and `path` is a glob: '(a' and '*.csv' are fine there."""
    assert cases.validate(with_rule({"type": "text", "in": "final", "all": ["(a"]}), CONFIG) == []
    assert cases.validate(with_rule({"type": "file_exists", "path": "*.csv"}), CONFIG) == []


LISTS = [
    ("skill_used", "any_of"),
    ("skill_used", "all_of"),
    ("text", "all"),
    ("text", "any"),
    ("text", "none"),
    ("args_cover", "values"),
    ("numbers", "values"),
    ("table_rows", "columns"),
    ("json_field", "one_of"),
]
WORDS = [
    ("tool_called", "tool"),
    ("tool_not_called", "tool"),
    ("args_cover", "tool"),
    ("args_cover", "arg"),
    ("file_exists", "path"),
    ("file_changed", "path"),
    ("file_unchanged", "path"),
    ("json_field", "path"),
    ("json_field", "field"),
    ("text", "in"),
    ("numbers", "in"),
    ("table_rows", "path"),
    ("table_rows", "key"),
    ("table_sorted", "path"),
    ("table_sorted", "column"),
    ("command", "run"),
    ("sql", "database"),
    ("sql", "query"),
]
AMOUNTS = [
    ("numbers", "tolerance"),
    ("table_rows", "tolerance"),
    ("sql", "tolerance"),
    ("limits", "max_cost_usd"),
    ("limits", "max_turns"),
    ("tool_called", "min"),
    ("tool_called", "max"),
]


def assert_bad_value(cases, name, field, value):
    problems = cases.validate(with_rule(make_rule(name, **{field: value})), CONFIG)
    assert_problem(problems, "probe", field)


@pytest.mark.parametrize("value", [[], "gl-recon", None], ids=repr)
@pytest.mark.parametrize(("name", "field"), LISTS)
def test_lists_in_rules_are_lists_with_something_in_them(cases, name, field, value):
    """An empty list checks nothing, and a string would be read letter by letter."""
    assert_bad_value(cases, name, field, value)


@pytest.mark.parametrize(
    ("name", "field", "value"),
    [
        ("skill_used", "any_of", [5]),
        ("text", "all", [""]),
        ("numbers", "values", ["1.5"]),
        ("numbers", "values", [True]),
        ("table_rows", "columns", [5]),
        ("table_rows", "expected", "A"),
        ("table_rows", "expected", ["A"]),
        ("sql", "expect", "1"),
    ],
)
def test_lists_in_rules_hold_the_right_things(cases, name, field, value):
    assert_bad_value(cases, name, field, value)


@pytest.mark.parametrize("value", ["", " ", 5], ids=repr)
@pytest.mark.parametrize(("name", "field"), WORDS)
def test_names_and_paths_in_rules_are_text(cases, name, field, value):
    assert_bad_value(cases, name, field, value)


@pytest.mark.parametrize("value", ["", 5, None], ids=repr)
@pytest.mark.parametrize("field", ["tool", "file"])
@pytest.mark.parametrize("place", ["first", "then"])
def test_names_in_steps_are_text(cases, place, field, value):
    rule = make_rule("step_order", **{place: {field: value}})
    assert_problem(cases.validate(with_rule(rule), CONFIG), "probe", place, field)


@pytest.mark.parametrize("bad", ["/etc/passwd", "../*.csv", "out/../../x.csv"])
@pytest.mark.parametrize(
    ("name", "field", "prefix"),
    [(name, field, "") for name, field in WORDS if field in ("path", "database")]
    + [("text", "in", "file:"), ("numbers", "in", "file:")],
)
def test_rules_stay_in_the_run_folder(cases, name, field, prefix, bad):
    problems = cases.validate(with_rule(make_rule(name, **{field: prefix + bad})), CONFIG)
    assert_problem(problems, "probe", field, bad)


@pytest.mark.parametrize("name", ["text", "numbers"])
def test_where_a_rule_looks(cases, name):
    for good in ("final", "outputs", "file:out/*.md"):
        assert cases.validate(with_rule(make_rule(name, **{"in": good})), CONFIG) == []
    for bad in ("stdout", "out/a.md", "file:"):
        assert_bad_value(cases, name, "in", bad)


@pytest.mark.parametrize("value", [-1, True, "3"], ids=repr)
@pytest.mark.parametrize(("name", "field"), AMOUNTS)
def test_amounts_in_rules_are_numbers_from_zero(cases, name, field, value):
    assert_bad_value(cases, name, field, value)


def test_a_tolerance_can_be_zero(cases):
    assert cases.validate(with_rule(make_rule("numbers", tolerance=0)), CONFIG) == []


def test_min_and_max_calls_make_sense_together(cases):
    def problems(**counts):
        return cases.validate(with_rule(make_rule("tool_called", **counts)), CONFIG)

    assert problems(min=2, max=2) == []
    assert problems(min=0, max=2) == []
    assert_problem(problems(min=3, max=2), "probe", "min", "max")
    assert_problem(problems(min=0), "probe", "min")  # can never fail


@pytest.mark.parametrize(("name", "field"), [(name, field) for name in RULES for field in RULES[name][0]])
def test_required_rule_values_are_not_null(cases, name, field):
    assert_bad_value(cases, name, field, None)


@pytest.mark.parametrize(
    ("name", "field", "good"),
    [
        ("table_sorted", "by", ["abs", "value"]),
        ("table_sorted", "order", ["asc", "desc"]),
        ("step_order", "position", ["before_first", "after_last"]),
        ("numbers", "signed", [True, False]),
        ("table_rows", "exact", [True, False]),
    ],
)
def test_fields_with_a_fixed_choice(cases, name, field, good):
    for value in good:
        assert cases.validate(with_rule(make_rule(name, **{field: value})), CONFIG) == []
    for value in ("sideways", 1):
        assert_bad_value(cases, name, field, value)


@pytest.mark.parametrize("missing", ["id", "delta"])
def test_expected_rows_have_the_key_and_every_column(cases, missing):
    rows = [{"id": "A", "delta": 1}, {"id": "B", "delta": 2}]
    del rows[1][missing]
    problems = cases.validate(with_rule(make_rule("table_rows", expected=rows)), CONFIG)
    assert_problem(problems, "probe", "expected", missing)


def test_contains_names_some_of_the_columns(cases):
    rule = make_rule("table_rows", expected=[{"id": "A", "delta": 1, "cause": "fee"}], columns=["delta", "cause"])
    assert cases.validate(with_rule({**rule, "contains": ["cause"]}), CONFIG) == []
    assert_problem(cases.validate(with_rule({**rule, "contains": ["owner"]}), CONFIG), "contains", "owner")
    assert_problem(cases.validate(with_rule({**rule, "contains": "cause"}), CONFIG), "contains")


def test_a_json_field_can_be_expected_to_be_null(cases):
    rule = {"type": "json_field", "path": "out/r.json", "field": "approver", "equals": None}
    assert cases.validate(with_rule(rule), CONFIG) == []


@pytest.mark.parametrize(("name", "field"), [("table_rows", "expected"), ("sql", "expect")])
def test_expecting_no_rows_is_valid(cases, name, field):
    assert cases.validate(with_rule(make_rule(name, **{field: []})), CONFIG) == []


# --- import_dir


@pytest.fixture
def sample(tmp_path):
    """samples/<id>/ with one case that has a file next to its case.yaml."""
    root = tmp_path / "sample"
    write_case(root, "five-breaks", files={"statement.txt": b"Fee \xe2\x82\xac20"})
    return root


def write_case(root, slug, *, files=None, **changes):
    entries = [{"path": f"inputs/{name}", "from": f"files/{name}"} for name in files or {}]
    directory = root / "cases" / slug
    (directory / "files").mkdir(parents=True, exist_ok=True)
    for name, data in (files or {}).items():
        (directory / "files" / name).write_bytes(data)
    doc = make_doc(id=slug, files=[*entries, *DOC["files"]], **changes)
    (directory / "case.yaml").write_text(yaml.safe_dump(doc, allow_unicode=True), "utf-8")


def import_all(cases, store, folder, sample):
    return cases.import_dir(store, folder, sample / "cases", sample)


def by_slug(cases, store, folder):
    return {row["slug"]: cases.get(store, row["id"]) for row in cases.list_cases(store, folder)}


def stored_files(store):
    return sorted(path.name for path in store.path("case_files").glob("*"))


def test_import_stores_files_by_content(cases, store, folder, sample):
    [row] = import_all(cases, store, folder, sample)
    case = cases.get(store, row["id"])
    digest = hashlib.sha256(b"Fee \xe2\x82\xac20").hexdigest()

    assert (row["slug"], case["slug"], case["folder_id"], case["version"]) == (
        "five-breaks",
        "five-breaks",
        folder,
        1,
    )
    assert case["doc"] == make_doc(
        files=[
            {"path": "inputs/statement.txt", "sha256": digest, "name": "statement.txt"},
            {"path": "packet/01.txt", "from": "folder:assets/01.txt"},
        ]
    )
    assert store.path("case_files", digest).read_bytes() == b"Fee \xe2\x82\xac20"


def test_import_makes_drafts_whatever_the_yaml_says(cases, store, folder, sample):
    """Approval is always an explicit act."""
    write_case(sample, "five-breaks", status="approved", approved_by="mallory", approved_at="2026-12-01")
    [row] = import_all(cases, store, folder, sample)
    case = cases.get(store, row["id"])
    assert (case["source"], case["status"]) == ("hand", "draft")
    assert (case["approved_by"], case["approved_at"]) == (None, None)
    assert not {"status", "approved_by", "approved_at"} & set(case["doc"])


def test_import_keeps_the_workspace_name(cases, store, folder, sample):
    write_case(sample, "five-breaks", workspace="shop")
    import_all(cases, store, folder, sample)
    assert by_slug(cases, store, folder)["five-breaks"]["doc"]["workspace"] == "shop"


def test_import_reads_each_subfolder_with_a_case_yaml(cases, store, folder, sample):
    write_case(sample, "clean-day")
    (sample / "cases" / "notes").mkdir()
    (sample / "cases" / "README.md").write_text("Not a case")
    rows = import_all(cases, store, folder, sample)
    assert sorted(row["slug"] for row in rows) == ["clean-day", "five-breaks"]
    assert sorted(by_slug(cases, store, folder)) == ["clean-day", "five-breaks"]


def test_importing_again_unchanged_makes_no_version(cases, store, folder, sample):
    first = import_all(cases, store, folder, sample)
    again = import_all(cases, store, folder, sample)
    assert [row["id"] for row in again] == [row["id"] for row in first]
    assert by_slug(cases, store, folder)["five-breaks"]["version"] == 1


def test_importing_again_unchanged_keeps_the_approval(cases, store, folder, sample):
    [row] = import_all(cases, store, folder, sample)
    cases.approve(store, row["id"], "ansh", 1)
    before = cases.get(store, row["id"])
    import_all(cases, store, folder, sample)
    assert before["status"] == "approved"
    assert cases.get(store, row["id"]) == before


@pytest.mark.parametrize("changed", ["yaml", "file"])
@pytest.mark.parametrize("approved", [True, False])
def test_importing_a_change_makes_a_version_to_approve(cases, store, folder, sample, changed, approved):
    """Nobody has looked at the new text yet, so an earlier approval doesn't cover it."""
    write_case(sample, "clean-day")
    import_all(cases, store, folder, sample)
    if approved:
        cases.approve(store, by_slug(cases, store, folder)["five-breaks"]["id"], "ansh", 1)
    before = by_slug(cases, store, folder)["five-breaks"]

    if changed == "yaml":
        write_case(sample, "five-breaks", files={"statement.txt": b"Fee \xe2\x82\xac20"}, title="New")
    else:
        write_case(sample, "five-breaks", files={"statement.txt": b"Fee 30"})
    import_all(cases, store, folder, sample)

    after = by_slug(cases, store, folder)
    assert after["five-breaks"]["id"] == before["id"]
    assert after["five-breaks"]["version"] == 2
    assert (before["status"] == "approved") is approved
    assert after["five-breaks"]["status"] == "draft"
    assert (after["five-breaks"]["approved_by"], after["five-breaks"]["approved_at"]) == (None, None)
    assert after["clean-day"]["version"] == 1
    # The first version still has its own text and file.
    old = cases.get(store, before["id"], 1)["doc"]
    assert old == before["doc"]
    assert store.path("case_files", old["files"][0]["sha256"]).read_bytes() == b"Fee \xe2\x82\xac20"


def test_importing_a_change_leaves_a_retired_test_retired(cases, store, folder, sample):
    [row] = import_all(cases, store, folder, sample)
    cases.approve(store, row["id"], "ansh", 1)
    add_run(store, folder, row["id"])
    cases.delete(store, row["id"])
    assert cases.get(store, row["id"])["status"] == "retired"

    write_case(sample, "five-breaks", title="New")
    import_all(cases, store, folder, sample)
    case = cases.get(store, row["id"])
    assert (case["version"], case["status"], case["doc"]["title"]) == (2, "retired", "New")


def test_one_invalid_case_stops_the_whole_import(cases, store, folder, sample):
    write_case(sample, "case-a", files={"new.txt": b"new"}, run={"tries": 99})
    write_case(sample, "case-z", title="")
    with pytest.raises(cases.CaseError) as error:
        import_all(cases, store, folder, sample)
    for word in ("case-a", "tries", "case-z", "title"):
        assert word in str(error.value)
    assert "five-breaks" not in str(error.value)
    assert cases.list_cases(store, folder) == []
    assert stored_files(store) == []


def test_a_failed_import_leaves_existing_cases_alone(cases, store, folder, sample):
    import_all(cases, store, folder, sample)
    before, files = by_slug(cases, store, folder), stored_files(store)
    write_case(sample, "five-breaks", files={"statement.txt": b"changed"})
    write_case(sample, "z-bad", title="")
    with pytest.raises(cases.CaseError):
        import_all(cases, store, folder, sample)
    assert by_slug(cases, store, folder) == before
    assert stored_files(store) == files


def test_import_names_a_missing_input_file(cases, store, folder, sample):
    (sample / "cases" / "five-breaks" / "files" / "statement.txt").unlink()
    with pytest.raises(cases.CaseError) as error:
        import_all(cases, store, folder, sample)
    assert "five-breaks" in str(error.value)
    assert "statement.txt" in str(error.value)
    assert cases.list_cases(store, folder) == []


def test_import_names_a_case_with_broken_yaml(cases, store, folder, sample):
    write_case(sample, "broken")
    (sample / "cases" / "broken" / "case.yaml").write_text("id: broken\ntitle: [oops\n")
    with pytest.raises(cases.CaseError, match="broken"):
        import_all(cases, store, folder, sample)
    assert cases.list_cases(store, folder) == []


def test_import_keeps_unquoted_dates_as_text(cases, store, folder, sample):
    """YAML reads 2026-11-30 as a date, which JSON can't store and a fake tool can't match."""
    path = sample / "cases" / "five-breaks" / "case.yaml"
    path.write_text(path.read_text("utf-8").replace("amount: 100", "amount: 2026-11-30"), "utf-8")
    [row] = import_all(cases, store, folder, sample)
    tables = cases.get(store, row["id"])["doc"]["tools"]["internal-gl"]["tables"]
    assert tables["balances"][0]["amount"] == "2026-11-30"


@pytest.mark.parametrize(
    ("old", "new", "key"),
    [
        ("title: Five", "title: First\ntitle: Five", "title"),
        ("amount: 100", "amount: 100\n        amount: 200", "amount"),
    ],
)
def test_import_refuses_duplicate_yaml_keys(cases, store, folder, sample, old, new, key):
    """YAML would keep the last one and drop the other in silence."""
    path = sample / "cases" / "five-breaks" / "case.yaml"
    text = path.read_text("utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), "utf-8")
    # Apart from the repeated key, nothing is wrong with the case.
    assert cases.validate(yaml.safe_load(path.read_text("utf-8")), CONFIG) == []
    with pytest.raises(cases.CaseError) as error:
        import_all(cases, store, folder, sample)
    assert "five-breaks" in str(error.value)
    assert key in str(error.value)
    assert cases.list_cases(store, folder) == []


def test_import_reads_yaml_merges(cases, store, folder, sample):
    """A row that merges another and overrides a field doesn't repeat a key."""
    path = sample / "cases" / "five-breaks" / "case.yaml"
    doc = make_doc(files=[])
    del doc["tools"]
    path.write_text(
        yaml.safe_dump(doc)
        + "tools:\n  internal-gl:\n    tables:\n      balances:\n"
        + "      - &cash {account: '1000', amount: 100}\n"
        + "      - {<<: *cash, amount: 5}\n"
    )
    [row] = import_all(cases, store, folder, sample)
    assert cases.get(store, row["id"])["doc"]["tools"]["internal-gl"]["tables"]["balances"] == [
        {"account": "1000", "amount": 100},
        {"account": "1000", "amount": 5},
    ]


# --- save, get, list, approve, delete


def save(cases, store, folder, doc=None, **options):
    return cases.save(store, folder, doc or make_doc(), **{"source": "ai", **options})["id"]


def add_run(store, folder, case_id):
    store.execute(
        "INSERT INTO runs (id, folder_id, case_id, case_version, kind, status) "
        "VALUES ('run-1', ?, ?, 1, 'test', 'done')",
        (folder, case_id),
    )


def test_a_saved_case_is_a_draft_at_version_1(cases, store, folder):
    case_id = save(cases, store, folder, source="run", source_ref="run-7")
    case = cases.get(store, case_id)
    assert {key: case[key] for key in ("id", "folder_id", "slug", "status", "source", "version")} == {
        "id": case_id,
        "folder_id": folder,
        "slug": "five-breaks",
        "status": "draft",
        "source": "run",
        "version": 1,
    }
    assert case["doc"] == DOC
    assert (case["approved_by"], case["approved_at"]) == (None, None)
    assert store.one("SELECT source_ref FROM cases WHERE id = ?", (case_id,)) == {"source_ref": "run-7"}


def test_save_cannot_approve(cases, store, folder):
    with pytest.raises(TypeError, match="status"):
        save(cases, store, folder, status="approved")
    assert cases.list_cases(store, folder) == []


def test_saving_an_invalid_doc_stores_nothing(cases, store, folder):
    with pytest.raises(cases.CaseError) as error:
        save(cases, store, folder, make_doc(prompt="", run={"tries": 99}))
    assert "prompt" in str(error.value)
    assert "tries" in str(error.value)
    assert cases.list_cases(store, folder) == []


def test_an_invalid_edit_leaves_the_case_alone(cases, store, folder):
    case_id = save(cases, store, folder)
    before = cases.get(store, case_id)
    with pytest.raises(cases.CaseError, match="prompt"):
        save(cases, store, folder, make_doc(prompt=""), case_id=case_id)
    assert cases.get(store, case_id) == before


def test_a_new_case_cannot_take_an_existing_slug(cases, store, folder):
    case_id = save(cases, store, folder)
    before = cases.get(store, case_id)
    with pytest.raises(cases.CaseError, match="five-breaks"):
        save(cases, store, folder, make_doc(title="Another"))
    assert cases.get(store, case_id) == before
    assert len(cases.list_cases(store, folder)) == 1


def test_get_of_an_unknown_case_is_none(cases, store, folder):
    assert cases.get(store, save(cases, store, folder) + 1) is None


def test_editing_an_approved_case_keeps_it_approved(cases, store, folder):
    case_id = save(cases, store, folder)
    cases.approve(store, case_id, "ansh", 1)
    assert save(cases, store, folder, make_doc(title="Second"), case_id=case_id) == case_id

    case = cases.get(store, case_id)
    assert (case["version"], case["status"], case["approved_by"]) == (2, "approved", "ansh")
    assert case["doc"]["title"] == "Second"
    old = cases.get(store, case_id, 1)
    assert (old["version"], old["doc"]) == (1, DOC)


def test_saving_the_same_doc_makes_no_version(cases, store, folder):
    case_id = save(cases, store, folder)
    reordered = dict(reversed(make_doc().items()))
    assert save(cases, store, folder, reordered, case_id=case_id) == case_id
    assert cases.get(store, case_id)["version"] == 1


def test_going_back_to_an_older_doc_is_a_new_version(cases, store, folder):
    case_id = save(cases, store, folder)
    save(cases, store, folder, make_doc(title="Second"), case_id=case_id)
    save(cases, store, folder, make_doc(), case_id=case_id)
    case = cases.get(store, case_id)
    assert (case["version"], case["doc"]) == (3, DOC)


def test_approve_records_who_and_when(cases, store, folder):
    case_id = save(cases, store, folder)
    cases.approve(store, case_id, "ansh", 1)
    case = cases.get(store, case_id)
    assert (case["status"], case["approved_by"], case["version"]) == ("approved", "ansh", 1)
    assert case["approved_at"]


@pytest.mark.parametrize("version", [1, 3])
def test_only_the_current_version_can_be_approved(cases, store, folder, version):
    """The page may show an older version than the one now stored."""
    case_id = save(cases, store, folder)
    save(cases, store, folder, make_doc(title="Second"), case_id=case_id)
    with pytest.raises(cases.CaseError):
        cases.approve(store, case_id, "ansh", version)
    assert cases.get(store, case_id)["status"] == "draft"
    cases.approve(store, case_id, "ansh", 2)
    assert cases.get(store, case_id)["status"] == "approved"


def test_an_edit_in_another_process_makes_the_approval_stale(cases, store, folder):
    case_id = save(cases, store, folder)
    seen = cases.get(store, case_id)["version"]
    save(cases, Store(store.dir), folder, make_doc(title="Second"), case_id=case_id)
    with pytest.raises(cases.CaseError):
        cases.approve(store, case_id, "ansh", seen)
    case = cases.get(store, case_id)
    assert (case["version"], case["status"], case["approved_by"], case["approved_at"]) == (
        2,
        "draft",
        None,
        None,
    )


def test_save_refuses_a_file_that_was_never_stored(cases, store, folder):
    entry = {"path": "a.txt", "sha256": "0" * 64, "name": "scan.pdf"}
    with pytest.raises(cases.CaseError, match="scan.pdf"):
        save(cases, store, folder, make_doc(files=[entry]))
    assert cases.list_cases(store, folder) == []


def test_approve_refuses_a_file_that_is_gone(cases, store, folder):
    stored = cases.add_file(store, "scan.pdf", b"scan")
    case_id = save(cases, store, folder, make_doc(files=[{"path": "a.txt", **stored}]))
    store.path("case_files", stored["sha256"]).unlink()
    with pytest.raises(cases.CaseError, match="scan.pdf"):
        cases.approve(store, case_id, "ansh", 1)
    assert cases.get(store, case_id)["status"] == "draft"


def test_approving_a_case_that_no_longer_fits_its_folder(cases, store, folder):
    """A draft that was valid when saved can become invalid when the folder's setup changes."""
    case_id = save(cases, store, folder)
    path = folders.get(store, folder)["path"]
    folders.register(store, path, config={**CONFIG, "stages": []})
    with pytest.raises(cases.CaseError, match="trace"):
        cases.approve(store, case_id, "ansh", 1)
    case = cases.get(store, case_id)
    assert (case["status"], case["approved_by"], case["approved_at"]) == ("draft", None, None)


def test_list_is_per_folder_and_filters_by_status(cases, store, folder, tmp_path):
    other = register(store, tmp_path / "other")
    draft = save(cases, store, folder, make_doc(id="draft-one"))
    approved = save(cases, store, folder, make_doc(id="approved-one"))
    cases.approve(store, approved, "ansh", 1)
    elsewhere = save(cases, store, other, make_doc(id="draft-one"))  # the same slug is fine here

    def ids(folder_id, status=None):
        return sorted(row["id"] for row in cases.list_cases(store, folder_id, status))

    assert ids(folder) == sorted([draft, approved])
    assert ids(folder, "draft") == [draft]
    assert ids(folder, "approved") == [approved]
    assert ids(other) == [elsewhere]


def test_deleting_a_draft_removes_it(cases, store, folder):
    case_id = save(cases, store, folder)
    save(cases, store, folder, make_doc(title="Second"), case_id=case_id)
    keep = save(cases, store, folder, make_doc(id="keep"))
    cases.delete(store, case_id)
    assert [row["id"] for row in cases.list_cases(store, folder)] == [keep]
    # Its slug is free again, with no history left over.
    assert cases.get(store, save(cases, store, folder))["version"] == 1


def test_deleting_an_approved_case_without_runs_removes_it(cases, store, folder):
    case_id = save(cases, store, folder)
    cases.approve(store, case_id, "ansh", 1)
    cases.delete(store, case_id)
    assert cases.get(store, case_id) is None
    assert cases.list_cases(store, folder) == []


def test_deleting_an_approved_case_with_runs_retires_it(cases, store, folder):
    case_id = save(cases, store, folder)
    cases.approve(store, case_id, "ansh", 1)
    add_run(store, folder, case_id)
    cases.delete(store, case_id)

    assert cases.list_cases(store, folder, "approved") == []
    assert [row["id"] for row in cases.list_cases(store, folder, "retired")] == [case_id]
    assert store.one("SELECT case_id FROM runs WHERE id = 'run-1'") == {"case_id": case_id}
    assert cases.get(store, case_id, 1)["doc"] == DOC


def test_deleting_a_draft_never_loses_its_runs(cases, store, folder):
    case_id = save(cases, store, folder)
    add_run(store, folder, case_id)
    cases.delete(store, case_id)
    assert cases.list_cases(store, folder, "draft") == []
    assert store.one("SELECT id FROM runs WHERE id = 'run-1'") == {"id": "run-1"}


# --- input files and export


def test_add_file_stores_content_once(cases, store):
    data = b"\x00\xffscan"
    digest = hashlib.sha256(data).hexdigest()
    assert cases.add_file(store, "scan.pdf", data) == {"sha256": digest, "name": "scan.pdf"}
    assert cases.add_file(store, "copy.pdf", data) == {"sha256": digest, "name": "copy.pdf"}
    assert stored_files(store) == [digest]
    assert store.path("case_files", digest).read_bytes() == data


def test_resolve_files_finds_stored_and_folder_files(cases, store, tmp_path):
    version = tmp_path / "version"
    (version / "assets").mkdir(parents=True)
    (version / "assets" / "01.txt").write_text("from this version")
    stored = cases.add_file(store, "a.txt", b"stored")
    doc = make_doc(files=[{"path": "inputs/a.txt", **stored}, *DOC["files"]])

    resolved = cases.resolve_files(store, doc, version)
    assert {rel: path.read_bytes() for rel, path in resolved.items()} == {
        "inputs/a.txt": b"stored",
        "packet/01.txt": b"from this version",
    }


def damage(store, stored):
    path = store.path("case_files", stored["sha256"])
    path.chmod(0o644)
    path.write_bytes(b"damaged")
    return path


def test_resolve_files_refuses_a_damaged_file(cases, store, tmp_path):
    stored = cases.add_file(store, "scan.pdf", b"scan")
    doc = make_doc(files=[{"path": "inputs/a.pdf", **stored}])
    damage(store, stored)
    with pytest.raises(cases.CaseError, match="scan.pdf"):
        cases.resolve_files(store, doc, tmp_path)


def test_adding_a_file_again_repairs_it(cases, store, tmp_path):
    stored = cases.add_file(store, "scan.pdf", b"scan")
    path = damage(store, stored)
    assert cases.add_file(store, "scan.pdf", b"scan") == stored
    assert path.read_bytes() == b"scan"
    doc = make_doc(files=[{"path": "inputs/a.pdf", **stored}])
    assert cases.resolve_files(store, doc, tmp_path)["inputs/a.pdf"].read_bytes() == b"scan"


def test_resolve_files_without_files(cases, store, tmp_path):
    doc = make_doc()
    del doc["files"]
    assert cases.resolve_files(store, doc, tmp_path) == {}


def test_resolve_files_names_a_missing_folder_file(cases, store, tmp_path):
    with pytest.raises(cases.CaseError, match="assets/01.txt"):
        cases.resolve_files(store, make_doc(), tmp_path)


def test_exported_yaml_loads_back_equal(cases):
    doc = make_doc(
        title="Überweisung: 20 € # not a comment",
        prompt="First line\n\n  indented\ttab\ntrailing space \nno newline at the end",
        workspace="shop",
    )
    # Text that YAML would otherwise read as another type.
    doc["tools"]["internal-gl"]["tables"]["balances"] = [
        {"account": "0010", "flag": "no", "date": "2026-11-30", "empty": "", "none": None, "amount": -0.004}
    ]
    text = cases.export_yaml(doc)
    assert isinstance(text, str)
    assert yaml.safe_load(text) == doc
