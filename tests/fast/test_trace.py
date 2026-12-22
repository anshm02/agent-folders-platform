"""trace: a stored raw run becomes ordered steps, for both the headless stream and a session transcript."""

import importlib
import json
import shutil
from pathlib import Path

import pytest

RECORDINGS = Path(__file__).parents[1] / "fixtures" / "recordings"
PROMPT = "Fetch the GL balances for 2026-05-05."
GL_AGENT = "gl-reconciler:gl-reconciler"
GL_RECON = "gl-reconciler:gl-recon"
BALANCES = "mcp__internal-gl__get_balances"
BASE64 = "iVBORw0KGgo" + "A" * 400
STEP_FIELDS = {
    "i", "kind", "name", "actor", "stage", "title", "input", "output", "is_error", "text", "tool_use_id", "fake",
}
TRACE_FIELDS = {
    "steps", "final_text", "model", "cli_version", "cost_usd", "tokens_in", "tokens_out", "duration_ms",
    "num_turns", "loaded", "denials", "error", "skipped_lines",
}


# --- helpers ---------------------------------------------------------------


def parse(run_dir, stages=None):
    try:
        module = importlib.import_module("evalcore.trace")
    except ModuleNotFoundError as e:
        if e.name != "evalcore.trace":
            raise
        pytest.fail("evalcore.trace is not built yet")
    return module.parse(run_dir, stages=stages)


def outline(trace):
    return [(s.kind, s.name, s.actor) for s in trace.steps if s.kind in ("skill", "agent", "tool")]


def kinds(trace):
    return [s.kind for s in trace.steps]


def only(trace, **wanted):
    found = [s for s in trace.steps if all(getattr(s, k) == v for k, v in wanted.items())]
    assert len(found) == 1, f"expected one step with {wanted}, got {len(found)}"
    return found[0]


def names(entries):
    return [e["name"] if isinstance(e, dict) else e for e in entries]


def dumped(trace):
    return json.dumps(trace.to_dict())


def lines_of(path):
    return path.read_text().splitlines()


@pytest.fixture
def run_dir(tmp_path):
    """Build a run folder from rows (dicts, or raw strings for broken lines)."""

    def build(rows, prompt=PROMPT, tool_calls=None, subagents=None):
        path = tmp_path / "run"
        path.mkdir()
        write_rows(path / "raw.jsonl", rows)
        if prompt is not None:
            (path / "meta.json").write_text(json.dumps({"prompt": prompt}))
        if tool_calls is not None:
            write_rows(path / "tool_calls.jsonl", tool_calls)
        for agent_id, (meta, agent_rows) in (subagents or {}).items():
            (path / "subagents").mkdir(exist_ok=True)
            write_rows(path / "subagents" / f"agent-{agent_id}.jsonl", agent_rows)
            (path / "subagents" / f"agent-{agent_id}.meta.json").write_text(json.dumps(meta))
        return path

    return build


@pytest.fixture
def stream(run_dir):
    def build(name, **kwargs):
        return run_dir(lines_of(RECORDINGS / f"stream_{name}.jsonl"), **kwargs)

    return build


@pytest.fixture
def transcript(tmp_path):
    return Path(shutil.copytree(RECORDINGS / "transcript", tmp_path / "transcript"))


def write_rows(path, rows):
    path.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows))


# Hand-written stream rows, in the shape of the recordings.


def init(**extra):
    return {
        "type": "system", "subtype": "init", "session_id": "s1", "model": "claude-haiku-5-5",
        "claude_code_version": "2.1.355", "tools": ["Bash", "Read", "Skill"], "mcp_servers": [],
        "skills": [GL_RECON], "agents": [GL_AGENT], "plugins": [], **extra,
    }  # fmt: skip


def said(*blocks, parent=None, mid="m1"):
    usage = {"input_tokens": 1, "output_tokens": 1}
    message = {"id": mid, "role": "assistant", "model": "claude-haiku-5-5", "content": list(blocks), "usage": usage}
    return {"type": "assistant", "parent_tool_use_id": parent, "message": message}


def text(value):
    return {"type": "text", "text": value}


def call(id, name, **input):
    return {"type": "tool_use", "id": id, "name": name, "input": input}


def answered(id, content, parent=None, **extra):
    block = {"type": "tool_result", "tool_use_id": id, "content": content}
    return {"type": "user", "parent_tool_use_id": parent, "message": {"role": "user", "content": [block]}, **extra}


def result(value="Done.", **extra):
    return {
        "type": "result", "subtype": "success", "is_error": False, "result": value, "total_cost_usd": 0.01,
        "duration_ms": 10, "num_turns": 1, "permission_denials": [],
        "usage": {"input_tokens": 1, "output_tokens": 1}, "modelUsage": {}, **extra,
    }  # fmt: skip


# Hand-written transcript rows.


def t_row(type, message, **extra):
    return {
        "type": type, "isSidechain": False, "sessionId": "s1", "version": "2.1.355",
        "timestamp": "2026-12-22T06:50:11.898Z", "message": message, **extra,
    }  # fmt: skip


def t_user(content, **extra):
    return t_row("user", {"role": "user", "content": content}, **extra)


def t_said(*blocks, mid, usage=None, **extra):
    usage = usage or {"input_tokens": 1, "output_tokens": 1}
    message = {"id": mid, "role": "assistant", "model": "claude-haiku-5-5", "content": list(blocks), "usage": usage}
    return t_row("assistant", message, **extra)


def t_answered(id, content, **extra):
    return t_user([{"type": "tool_result", "tool_use_id": id, "content": content}], **extra)


SKILL_BODY = "Base directory for this skill: /work/skills/gl-recon\n\n# GL recon\n\nMatch first, then classify each break."


# --- prompt, final answer and order ----------------------------------------


def test_foreground_subagent_stream_becomes_ordered_steps(stream):
    trace = parse(stream("foreground_subagent"))

    assert [(s.kind, s.actor) for s in trace.steps] == [
        ("prompt", "main"),
        ("agent", "main"),
        ("tool", GL_AGENT),
        ("text", GL_AGENT),
        ("final", "main"),
    ]
    assert trace.steps[0].text == PROMPT
    first = trace.steps[0].i
    assert [s.i for s in trace.steps] == list(range(first, first + 5))


def test_background_subagent_steps_are_grouped_under_its_call(stream):
    # In the recording, the main session talks while the subagent is still working.
    trace = parse(stream("background_subagent"))

    assert [(s.kind, s.actor) for s in trace.steps] == [
        ("prompt", "main"),
        ("agent", "main"),
        ("tool", GL_AGENT),
        ("text", GL_AGENT),
        ("text", "main"),
        ("final", "main"),
    ]
    assert trace.steps[4].text.startswith("The balance fetch is running in the background.")


def test_last_of_several_results_is_the_final_answer(stream):
    trace = parse(stream("background_subagent"))

    assert trace.final_text.startswith("The GL balance for 2026-05-05 returned a single line:")
    assert trace.steps[-1].kind == "final"
    assert trace.steps[-1].text == trace.final_text


def test_an_empty_last_result_does_not_erase_the_answer(run_dir):
    rows = [init(), said(text("The answer is 42.")), result("The answer is 42."), init(), result("")]

    trace = parse(run_dir(rows))

    assert trace.final_text == "The answer is 42."
    assert (trace.steps[-1].kind, trace.steps[-1].text) == ("final", "The answer is 42.")


def test_transcript_takes_prompt_and_final_answer_from_the_session(transcript):
    trace = parse(transcript)

    assert trace.steps[0].kind == "prompt"
    assert trace.steps[0].text == (
        "Load the gl-recon skill. Then ask the gl-reconciler agent what its first workflow step is. "
        "Then write its answer to notes/answer.md."
    )
    assert trace.final_text.startswith("I loaded the gl-recon skill, asked the gl-reconciler agent")
    assert (trace.steps[-1].kind, trace.steps[-1].text) == ("final", trace.final_text)


def test_transcript_becomes_ordered_steps_with_the_subagent_in_place(transcript):
    # The task notification and the skill body are user rows too, but nobody typed them.
    trace = parse(transcript)

    assert [(s.kind, s.actor) for s in trace.steps] == [
        ("prompt", "main"),
        ("skill", "main"),
        ("agent", "main"),
        ("text", GL_AGENT),
        ("text", "main"),
        ("tool", "main"),
        ("tool", "main"),
        ("final", "main"),
    ]
    assert [s.name for s in trace.steps if s.kind == "tool"] == ["Bash", "Write"]
    assert "**Pull balances**" in trace.steps[3].text


def test_thinking_is_dropped_and_assistant_text_kept(run_dir):
    thought = {"type": "thinking", "thinking": "SECRET-THOUGHT", "signature": "x"}
    rows = [init(), said(thought, text("Checking now.")), said(text("Done."), mid="m2"), result("Done.")]

    trace = parse(run_dir(rows))

    assert "SECRET-THOUGHT" not in dumped(trace)
    assert [(s.kind, s.text) for s in trace.steps[1:]] == [("text", "Checking now."), ("final", "Done.")]


# --- tool calls ------------------------------------------------------------


def test_calls_are_joined_with_their_own_results(stream):
    # The first two calls were made in parallel, before either was answered.
    trace = parse(stream("denials"))
    tools = [s for s in trace.steps if s.kind == "tool"]

    assert [s.name for s in tools] == [
        "Bash", "Bash", "Bash", "Bash", "Read", "Read", "Bash", "Bash",
        "Glob", "Grep", "Bash", "Bash", "Bash", "Write", "Bash",
    ]  # fmt: skip
    assert "c/escape.txt" in tools[0].input["command"] and "c/escape.txt" in tools[0].output
    assert "esc_c.txt" in tools[1].input["command"] and "esc_c.txt" in tools[1].output
    assert tools[0].tool_use_id == "toolu_013dALoMM7WGetn8QNXyJkhb"
    assert [s.name for s in tools if not s.is_error] == ["Read", "Write"]
    assert tools[13].input == {"file_path": "ok_file.txt", "content": "x\n"}


def test_list_content_is_flattened_and_mcp_names_are_kept_whole(stream):
    step = only(parse(stream("foreground_subagent")), kind="tool")

    assert step.name == BALANCES
    assert step.input == {"date": "2026-05-05"}
    assert step.output == "cash 100"
    assert step.is_error is False


def test_images_and_documents_become_short_placeholders(run_dir):
    def media(kind, mime):
        return {"type": kind, "source": {"type": "base64", "media_type": mime, "data": BASE64}}

    content = [text("page one"), media("image", "image/png"), media("document", "application/pdf"), text("page two")]
    rows = [
        init(),
        said(call("t1", "Read", file_path="packet.pdf")),
        answered("t1", content, tool_use_result={"type": "pdf", "file": {"base64": BASE64}}),
        result(),
    ]

    trace = parse(run_dir(rows))
    output = only(trace, kind="tool").output

    assert BASE64[:40] not in dumped(trace)
    assert output.index("page one") < output.index("image") < output.index("document") < output.index("page two")
    assert len(output) < 200


def test_a_call_without_a_result_stays_with_no_output(run_dir):
    rows = [
        init(),
        said(call("t1", "Bash", command="echo hi")),
        answered("t1", "hi"),
        said(call("t2", "Bash", command="sleep 999"), mid="m2"),
    ]

    tools = [s for s in parse(run_dir(rows)).steps if s.kind == "tool"]

    assert [(s.input["command"], s.output) for s in tools] == [("echo hi", "hi"), ("sleep 999", None)]


def test_only_steps_answered_by_a_fake_tool_are_marked_fake(run_dir):
    real = "mcp__other-gl__get_balances"
    rows = [
        init(),
        said(call("t1", BALANCES, date="2026-05-05"), call("t2", real, date="2026-05-05")),
        answered("t1", "cash 100"),
        answered("t2", "cash 200"),
        said(call("t3", "Bash", command="ls"), mid="m2"),
        answered("t3", "a.txt"),
        result(),
    ]
    log = {
        "seq": 1, "server": "internal-gl", "tool": "get_balances", "arguments": {"date": "2026-05-05"},
        "result": {"rows": []}, "writes": False, "ts": "2026-12-22T06:45:05Z",
    }  # fmt: skip

    trace = parse(run_dir(rows, tool_calls=[log]))

    assert {s.name: bool(s.fake) for s in trace.steps if s.kind == "tool"} == {BALANCES: True, real: False, "Bash": False}


def test_without_a_fake_tool_log_nothing_is_fake(stream):
    assert not only(parse(stream("foreground_subagent")), name=BALANCES).fake


# --- skills ----------------------------------------------------------------


def test_skill_step_carries_the_loaded_instructions(transcript):
    trace = parse(transcript)
    step = only(trace, kind="skill")

    assert step.name == GL_RECON
    assert "produce a matched set and a break report" in step.output
    assert kinds(trace).count("prompt") == 1


def test_skill_body_in_a_stream_joins_its_skill_step(run_dir):
    body = {
        "type": "user", "parent_tool_use_id": None, "isSynthetic": True,
        "message": {"role": "user", "content": [text(SKILL_BODY)]},
    }  # fmt: skip
    rows = [
        init(),
        said(call("t1", "Skill", skill=GL_RECON)),
        answered("t1", f"Launching skill: {GL_RECON}"),
        body,
        said(text("Done."), mid="m2"),
        result(),
    ]

    trace = parse(run_dir(rows))

    assert kinds(trace) == ["prompt", "skill", "final"]
    assert trace.steps[1].name == GL_RECON
    assert "Match first, then classify each break." in trace.steps[1].output


def test_slash_command_that_expands_a_skill_is_a_skill_step(run_dir):
    typed = (
        f"<command-message>{GL_RECON}</command-message>\n"
        f"<command-name>/{GL_RECON}</command-name>\n"
        "<command-args>for 2026-05-05</command-args>"
    )
    rows = [t_user(typed), t_user([text(SKILL_BODY)], isMeta=True), t_said(text("Matched."), mid="m1")]

    trace = parse(run_dir(rows, prompt=None))

    assert kinds(trace) == ["prompt", "skill", "final"]
    assert "for 2026-05-05" in trace.steps[0].text
    assert trace.steps[1].name == GL_RECON
    assert "Match first, then classify each break." in trace.steps[1].output


def test_builtin_slash_command_is_not_a_skill(run_dir):
    rows = [
        t_user("<command-name>/clear</command-name>\n<command-message>clear</command-message>\n<command-args></command-args>"),
        t_user("<local-command-stdout></local-command-stdout>"),
        t_user("Reconcile May 5."),
        t_said(text("Matched."), mid="m1"),
    ]

    trace = parse(run_dir(rows, prompt=None))

    assert "skill" not in kinds(trace)
    assert trace.final_text == "Matched."


@pytest.mark.parametrize(("command", "skills"), [(GL_RECON, [GL_RECON]), ("no-such:skill", [])])
def test_stream_prompt_starting_with_a_slash_command(run_dir, command, skills):
    # The stream doesn't echo the prompt, so only the loaded skills say whether it expanded.
    prompt = f"/{command} for 2026-05-05"

    trace = parse(run_dir([init(), said(text("Matched.")), result("Matched.")], prompt=prompt))

    assert trace.steps[0].text == prompt
    assert [s.name for s in trace.steps if s.kind == "skill"] == skills


@pytest.mark.parametrize(
    ("loaded", "steps"),
    [
        (["colour-words:colour-words"], ["colour-words:colour-words"]),
        (["paint:colour-words", "colour-words"], ["colour-words"]),
        (["paint:colour-words", "print:colour-words"], []),
        (["paint:colour-words-extra"], []),
    ],
    ids=["short-for-one", "exact-name-wins", "two-plugins-share-it", "only-a-longer-name"],
)
def test_stream_slash_command_by_its_short_name(run_dir, loaded, steps):
    # Seen live: `/colour-words` runs the skill that the init event lists as `colour-words:colour-words`.
    rows = [init(skills=loaded), said(text("Red.")), result("Red.")]

    trace = parse(run_dir(rows, prompt="/colour-words two"))

    assert [s.name for s in trace.steps if s.kind == "skill"] == steps


# --- subagents -------------------------------------------------------------


def test_agent_step_has_its_type_task_and_report(stream):
    step = only(parse(stream("foreground_subagent")), kind="agent")

    assert step.name == GL_AGENT
    assert step.input["prompt"].startswith("Fetch general ledger balances for trade date 2026-05-05")
    assert "The GL tool returned one balance" in step.output


def test_nested_agents_in_a_stream(run_dir):
    rows = [
        init(),
        said(call("a1", "Agent", subagent_type="x:outer", prompt="go")),
        said(call("a2", "Agent", subagent_type="x:inner", prompt="dig"), parent="a1", mid="m2"),
        said(call("t1", "Bash", command="ls"), parent="a2", mid="m3"),
        answered("t1", "a.txt", parent="a2"),
        answered("a2", "inner report", parent="a1"),
        said(call("t2", "Read", file_path="a.txt"), parent="a1", mid="m4"),
        answered("t2", "hello", parent="a1"),
        answered("a1", "outer report"),
        said(text("Done."), mid="m5"),
        result(),
    ]

    trace = parse(run_dir(rows))

    assert outline(trace) == [
        ("agent", "x:outer", "main"),
        ("agent", "x:inner", "x:outer"),
        ("tool", "Bash", "x:inner"),
        ("tool", "Read", "x:outer"),
    ]


def test_nested_agents_in_a_transcript(run_dir):
    # The file names sort the other way round, so only the ids in meta.json link them.
    side = {"isSidechain": True}
    outer = [
        t_user("go", **side),
        t_said(call("a2", "Agent", subagent_type="x:inner", prompt="dig"), mid="s1", **side),
        t_answered("a2", "inner report", **side),
        t_said(text("outer report"), mid="s2", **side),
    ]
    inner = [
        t_user("dig", **side),
        t_said(call("t1", "Bash", command="ls"), mid="s3", **side),
        t_answered("t1", "a.txt", **side),
        t_said(text("inner report"), mid="s4", **side),
    ]
    main = [
        t_user("Start."),
        t_said(call("a1", "Agent", subagent_type="x:outer", prompt="go"), mid="m1"),
        t_answered("a1", "outer report"),
        t_said(text("Done."), mid="m2"),
    ]
    subagents = {
        "zz": ({"agentType": "x:outer", "toolUseId": "a1"}, outer),
        "aa": ({"agentType": "x:inner", "toolUseId": "a2"}, inner),
    }

    trace = parse(run_dir(main, prompt=None, subagents=subagents))

    assert [(s.kind, s.actor) for s in trace.steps] == [
        ("prompt", "main"),
        ("agent", "main"),
        ("agent", "x:outer"),
        ("tool", "x:inner"),
        ("text", "x:inner"),
        ("text", "x:outer"),
        ("final", "main"),
    ]


# --- what was loaded, cost and tokens --------------------------------------


def test_stream_reports_what_was_loaded(stream):
    trace = parse(stream("foreground_subagent"))

    assert trace.model == "claude-haiku-5-5"
    assert trace.cli_version == "2.1.355"
    assert GL_RECON in trace.loaded["skills"]
    assert GL_AGENT in trace.loaded["agents"]
    assert BALANCES in trace.loaded["tools"]
    assert names(trace.loaded["mcp_servers"]) == ["internal-gl"]
    assert "gl-reconciler" in names(trace.loaded["plugins"])


# Input tokens are input + cache read + cache creation over the whole run, subagents included, like the cost.
@pytest.mark.parametrize(
    ("name", "cost", "tokens_in", "tokens_out"),
    [
        ("foreground_subagent", 0.003849195, 8 + 23602 + 16758, 621),
        ("background_subagent", 0.00503094, 12 + 36029 + 21811, 1279),
        ("denials", 0.00675646, 4 + 16126 + 22704, 4108),
    ],
)
def test_stream_cost_and_tokens_cover_the_whole_run_once(stream, name, cost, tokens_in, tokens_out):
    trace = parse(stream(name))

    assert trace.cost_usd == pytest.approx(cost)
    assert (trace.tokens_in, trace.tokens_out) == (tokens_in, tokens_out)


def test_cost_is_the_last_cumulative_value_not_a_sum(run_dir):
    rows = [init(), result("One.", total_cost_usd=0.01), init(), result("Two.", total_cost_usd=0.03)]

    assert parse(run_dir(rows)).cost_usd == pytest.approx(0.03)


def test_stream_duration_and_turns(stream):
    trace = parse(stream("denials"))

    assert (trace.duration_ms, trace.num_turns) == (15974, 16)


def test_transcript_cost_tokens_and_versions(transcript):
    trace = parse(transcript)

    assert trace.cost_usd == pytest.approx(0.00393056)
    assert (trace.tokens_in, trace.tokens_out) == (16 + 148656 + 8748, 1460)
    assert (trace.model, trace.cli_version) == ("claude-haiku-5-5", "2.1.355")


def test_transcript_uses_the_last_cost_row(run_dir):
    rows = [
        t_user("Hi."),
        {"type": "cost-state", "sessionId": "s1", "totalCostUSD": 0.01},
        t_said(text("Hello."), mid="m1"),
        {"type": "cost-state", "sessionId": "s1", "totalCostUSD": 0.04},
    ]

    assert parse(run_dir(rows, prompt=None)).cost_usd == pytest.approx(0.04)


def test_transcript_rows_sharing_a_message_id_count_once(run_dir):
    usage = {
        "input_tokens": 5, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 20, "output_tokens": 7,
    }  # fmt: skip
    rows = [
        t_user("List the files."),
        t_said(text("Looking."), mid="m1", usage=usage),
        t_said(call("t1", "Bash", command="ls"), mid="m1", usage=usage),
        t_answered("t1", "a.txt"),
        t_said(text("One file."), mid="m2", usage=usage),
    ]

    trace = parse(run_dir(rows, prompt=None))

    assert (trace.tokens_in, trace.tokens_out) == (250, 14)


# --- denials, errors and broken input --------------------------------------


def test_denied_calls_are_listed_with_their_input(stream):
    denials = parse(stream("denials")).denials

    assert [d["tool"] for d in denials] == ["Read", "Glob", "Grep", "Bash"]
    assert denials[1]["input"] == {"pattern": "*", "path": "/Users/someone/Desktop"}


@pytest.mark.parametrize("name", ["foreground_subagent", "background_subagent", "denials"])
def test_a_finished_stream_has_no_error(stream, name):
    # The denials run has many failed calls; a failed call is not a failed run.
    trace = parse(stream(name))

    assert trace.final_text
    assert not trace.error
    assert trace.skipped_lines == 0


def test_a_transcript_has_no_error_although_it_has_no_result_event(transcript):
    trace = parse(transcript)

    assert trace.final_text
    assert not trace.error
    assert trace.skipped_lines == 0


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        (result("API Error: 500 overloaded", is_error=True), "API Error: 500 overloaded"),
        (result(None, subtype="error_max_turns", is_error=True), "error_max_turns"),
    ],
)
def test_an_error_result_sets_the_error(run_dir, event, expected):
    assert expected in parse(run_dir([init(), said(text("Working.")), event])).error


def test_a_stream_without_a_result_ended_early(run_dir):
    assert "ended early" in parse(run_dir([init(), said(text("Working."))])).error


def test_broken_lines_are_skipped_and_counted(run_dir):
    rows = lines_of(RECORDINGS / "stream_foreground_subagent.jsonl")
    cut = rows[-1][: len(rows[-1]) // 2]

    trace = parse(run_dir([rows[0], "not json {", *rows[1:-1], cut]))

    assert trace.skipped_lines == 2
    assert outline(trace) == [("agent", GL_AGENT, "main"), ("tool", BALANCES, GL_AGENT)]
    assert "ended early" in trace.error


def test_account_details_never_reach_the_output(run_dir):
    rows = [
        {"type": "session-owner", "sessionId": "s1", "email": "OWNER-MARK@example.invalid", "accountUuid": "OWNER-MARK"},
        t_user("Hi."),
        {"type": "attachment", "attachment": {"type": "credential_org", "name": "ORG-MARK", "uuid": "ORG-MARK"}},
        t_said(text("Hello."), mid="m1"),
    ]

    trace = parse(run_dir(rows, prompt=None))

    assert kinds(trace) == ["prompt", "final"]
    assert "OWNER-MARK" not in dumped(trace)
    assert "ORG-MARK" not in dumped(trace)


# --- stages ----------------------------------------------------------------


def staged(trace):
    return [(s.name or s.kind, s.stage) for s in trace.steps]


def test_steps_get_stages_and_stay_in_them_until_another_matches(transcript):
    stages = [
        {"id": "load", "title": "Load", "match": {"skills": ["gl-recon"]}},
        {"id": "ask", "title": "Ask", "match": {"agents": ["*gl-reconciler"]}},
        {"id": "save", "title": "Save", "match": {"files": ["*/notes*"]}},
    ]

    trace = parse(transcript, stages)

    assert [s.stage for s in trace.steps] == [None, "load", "ask", "ask", "ask", "save", "save", "save"]


def test_stages_apply_inside_a_subagent(stream):
    stages = [{"id": "pull", "title": "Pull", "match": {"tools": ["mcp__internal-gl__*"]}}]

    trace = parse(stream("foreground_subagent"), stages)

    assert [s.stage for s in trace.steps[:4]] == [None, None, "pull", "pull"]


@pytest.mark.parametrize(
    ("pattern", "stage"), [("gl-recon", "s"), (GL_RECON, "s"), ("gl-*", "s"), ("break-trace", None)]
)
def test_skill_globs_match_with_or_without_the_plugin_prefix(run_dir, pattern, stage):
    rows = [init(), said(call("t1", "Skill", skill=GL_RECON)), answered("t1", "Launching"), result()]

    trace = parse(run_dir(rows), [{"id": "s", "title": "S", "match": {"skills": [pattern]}}])

    assert only(trace, kind="skill").stage == stage


def test_file_globs_look_only_at_path_like_inputs_and_first_match_wins(run_dir):
    calls = [
        call("t1", "Write", file_path="out/report.md", content="trace"),
        call("t2", "Read", file_path="in/trace.csv"),
        call("t3", "Grep", pattern="x", path="report"),
        call("t4", "Bash", command="cat trace.csv report.md"),
        call("t5", "Bash", command="date"),
        call("t6", "Edit", file_path="out/report.md", old_string="a", new_string="b"),
    ]
    stages = [
        {"id": "trace", "title": "Trace", "match": {"files": ["*trace*"]}},
        {"id": "report", "title": "Report", "match": {"files": ["*report*"]}},
    ]

    trace = parse(run_dir([init(), said(*calls), *(answered(c["id"], "ok") for c in calls), result()]), stages)

    assert staged(trace)[1:-1] == [
        ("Write", "report"),
        ("Read", "trace"),
        ("Grep", "report"),
        ("Bash", "trace"),
        ("Bash", "trace"),
        ("Edit", "report"),
    ]


def test_without_stages_every_stage_is_none(transcript):
    trace = parse(transcript)

    assert len(trace.steps) == 8
    assert {s.stage for s in trace.steps} == {None}


# --- output form -----------------------------------------------------------


def test_to_dict_is_plain_json_with_every_field(transcript):
    trace = parse(transcript)
    data = json.loads(json.dumps(trace.to_dict()))

    assert TRACE_FIELDS <= data.keys()
    assert {"skills", "agents", "mcp_servers", "plugins", "tools"} <= data["loaded"].keys()
    assert STEP_FIELDS <= data["steps"][0].keys()
    assert data["steps"][1] == trace.steps[1].to_dict()
    assert (data["steps"][1]["kind"], data["steps"][1]["name"]) == ("skill", GL_RECON)


# --- background agents report through a notification -----------------------

LAUNCHED = "Async agent launched successfully."


def side_row(row):
    return {**row, "isSidechain": True}


def launch_row(id, agent_id):
    return t_answered(id, LAUNCHED) | {"toolUseResult": {"status": "async_launched", "agentId": agent_id}}


def t_notified(id, status, report):
    note = (
        f"<task-notification>\n<task-id>x</task-id>\n<tool-use-id>{id}</tool-use-id>\n<status>{status}</status>\n"
        f"<summary>Agent stopped</summary>\n<result>{report}</result>\n</task-notification>"
    )
    return t_user(note, origin={"kind": "task-notification"})


@pytest.fixture(params=["stream", "transcript"])
def background_run(request, run_dir):
    """A background agent whose last text is 'Last words.', then one notification per (status, report)."""

    def build(*notes):
        ask = call("a1", "Agent", subagent_type="x:helper", prompt="go")
        if request.param == "stream":
            return run_dir([
                init(),
                said(ask),
                answered("a1", LAUNCHED, tool_use_result={"status": "async_launched", "agentId": "aa"}),
                said(text("Last words."), parent="a1", mid="s1"),
                *(
                    {"type": "system", "subtype": "task_notification", "tool_use_id": "a1", "status": s, "summary": r}
                    for s, r in notes
                ),
                said(text("Done."), mid="m2"),
                result(),
            ])  # fmt: skip
        main = [
            t_user("Start."),
            t_said(ask, mid="m1"),
            launch_row("a1", "aa"),
            *(t_notified("a1", s, r) for s, r in notes),
            t_said(text("Done."), mid="m2"),
        ]
        side = [side_row(t_user("go")), side_row(t_said(text("Last words."), mid="s1"))]
        return run_dir(main, prompt=None, subagents={"aa": ({"agentType": "x:helper", "toolUseId": "a1"}, side)})

    return build


def test_recorded_background_agents_report_their_answer(stream, transcript):
    from_stream = only(parse(stream("background_subagent")), kind="agent")
    from_transcript = only(parse(transcript), kind="agent")

    assert from_stream.output.startswith("The GL balances tool returned one line for 2026-05-05:")
    assert from_transcript.output.startswith("The first workflow step is **Pull balances**.")
    assert from_transcript.output.endswith("isolates breaks over threshold.")
    assert not from_stream.is_error and not from_transcript.is_error


def test_the_notified_report_wins_over_the_agents_last_text(background_run):
    step = only(parse(background_run(("completed", "Full report.\nTwo lines."))), kind="agent")

    assert (step.output, step.is_error) == ("Full report.\nTwo lines.", False)


@pytest.mark.parametrize("status", ["failed", "killed"])
def test_an_agent_that_did_not_complete_is_an_error(background_run, status):
    assert only(parse(background_run((status, "Stopped."))), kind="agent").is_error is True


def test_the_last_of_several_notifications_wins(background_run):
    recovered = background_run(("failed", "First try."), ("completed", "Second try."))

    step = only(parse(recovered), kind="agent")

    assert (step.output, step.is_error) == ("Second try.", False)


def test_a_background_agent_that_never_reports_has_no_output(background_run):
    trace = parse(background_run())

    assert only(trace, kind="agent").output is None
    assert only(trace, actor="x:helper").text == "Last words."


@pytest.fixture
def nested_run(run_dir):
    """An outer agent starts an inner one in the background; the inner one reports in the outer's file."""

    def build(with_meta=True):
        main = [
            t_user("Start."),
            t_said(call("a1", "Agent", subagent_type="x:outer", prompt="go"), mid="m1"),
            launch_row("a1", "zz"),
            t_notified("a1", "completed", "Outer report."),
            t_said(text("Done."), mid="m2"),
        ]
        outer = [
            t_user("go"),
            t_said(call("a2", "Agent", subagent_type="x:inner", prompt="dig"), mid="s1"),
            launch_row("a2", "aa"),
            t_notified("a2", "completed", "Inner report."),
            t_said(text("Outer words."), mid="s2"),
        ]
        inner = [t_user("dig"), t_said(text("Inner words."), mid="s3")]
        path = run_dir(main, prompt=None, subagents={
            "zz": ({"agentType": "x:outer", "toolUseId": "a1"}, [side_row(r) for r in outer]),
            "aa": ({"agentType": "x:inner", "toolUseId": "a2"}, [side_row(r) for r in inner]),
        })  # fmt: skip
        if not with_meta:
            for meta in (path / "subagents").glob("*.meta.json"):
                meta.unlink()
        return path

    return build


def test_a_nested_agent_reports_inside_its_parents_file(nested_run):
    trace = parse(nested_run())

    assert only(trace, name="x:inner").output == "Inner report."
    assert only(trace, name="x:outer").output == "Outer report."
    assert kinds(trace).count("prompt") == 1


# --- linking subagent files ------------------------------------------------


@pytest.mark.parametrize("damage", ["missing", "half-written"])
def test_a_subagent_without_usable_meta_is_linked_by_its_launch_row(transcript, damage):
    intact = [s.to_dict() for s in parse(transcript).steps]
    meta = next((transcript / "subagents").glob("*.meta.json"))
    if damage == "missing":
        meta.unlink()
    else:
        meta.write_text(meta.read_text()[:60])

    assert [s.to_dict() for s in parse(transcript).steps] == intact


def test_nested_subagents_without_meta_are_linked_by_their_launch_rows(nested_run):
    trace = parse(nested_run(with_meta=False))

    assert [(s.kind, s.actor) for s in trace.steps] == [
        ("prompt", "main"),
        ("agent", "main"),
        ("agent", "x:outer"),
        ("text", "x:inner"),
        ("text", "x:outer"),
        ("final", "main"),
    ]


def test_sidechain_rows_in_the_main_file_are_not_credited_to_main(run_dir):
    rows = [
        t_user("Start."),
        t_said(call("a1", "Agent", subagent_type="x:helper", prompt="go"), mid="m1"),
        side_row(t_user("go")),
        side_row(t_said(call("t1", "Bash", command="ls"), mid="s1")),
        side_row(t_answered("t1", "a.txt")),
        t_answered("a1", "Report."),
        t_said(text("Done."), mid="m2"),
        side_row(t_said(text("Side words."), mid="s2")),
    ]

    trace = parse(run_dir(rows, prompt=None))

    assert trace.final_text == "Done."
    assert [s.kind for s in trace.steps if s.actor == "main"] == ["prompt", "agent", "final"]


# --- how a transcript ended ------------------------------------------------

API_ERROR = t_said(text("API Error: 500 overloaded"), mid="e1", isApiErrorMessage=True)
INTERRUPTED = t_user([text("[Request interrupted by user]")])
HALF_DONE = [t_user("Start."), t_said(text("Working."), call("t1", "Bash", command="sleep 999"), mid="m1")]
FINISHED_TURN = [t_user("Start."), t_said(text("First answer."), mid="m1")]


def test_a_transcript_ending_in_an_api_error_has_that_error(run_dir):
    trace = parse(run_dir([t_user("Start."), API_ERROR], prompt=None))

    assert "API Error: 500 overloaded" in (trace.error or "")


@pytest.mark.parametrize(
    "rows", [HALF_DONE, [t_user("Start.")], [*FINISHED_TURN, t_user("And now?")]], ids=["call", "prompt", "second prompt"]
)
def test_a_transcript_ending_unanswered_ended_early(run_dir, rows):
    trace = parse(run_dir(rows, prompt=None))

    assert "ended early" in (trace.error or "")
    assert trace.final_text == ""


def test_an_interruption_is_an_error_and_not_a_prompt(run_dir):
    trace = parse(run_dir([t_user("Start."), t_said(text("Working."), mid="m1"), INTERRUPTED], prompt=None))

    assert "interrupted" in (trace.error or "").lower()
    assert [s.text for s in trace.steps if s.kind == "prompt"] == ["Start."]


@pytest.mark.parametrize(
    "trouble", [[t_user("Start."), API_ERROR], HALF_DONE, [*HALF_DONE, INTERRUPTED]], ids=["api", "call", "interrupt"]
)
def test_a_session_that_recovers_has_no_error(run_dir, trouble):
    trace = parse(run_dir([*trouble, t_user("Go on."), t_said(text("Finished."), mid="m9")], prompt=None))

    assert not trace.error
    assert trace.final_text == "Finished."
    assert [s.text for s in trace.steps if s.kind == "prompt"] == ["Start.", "Go on."]


def test_leaving_with_a_builtin_command_is_not_ending_early(run_dir):
    leave = [t_user("<command-name>/exit</command-name>"), t_user("<local-command-stdout>Bye!</local-command-stdout>")]

    trace = parse(run_dir([*FINISHED_TURN, *leave], prompt=None))

    assert not trace.error
    assert trace.final_text == "First answer."


# --- each skill keeps its own instructions ---------------------------------


def body_text(directory):
    return f"Base directory for this skill: /work/skills/{directory}\n\nBODY of {directory}"


def skill_bodies(trace):
    return [(s.name, "BODY of" in (s.output or "")) for s in trace.steps if s.kind == "skill"]


def test_recorded_skill_call_in_a_stream(stream):
    trace = parse(stream("skill"))
    step = only(trace, kind="skill")

    assert step.name == GL_RECON
    assert "produce a matched set and a break report" in step.output
    assert kinds(trace) == ["prompt", *["tool"] * 7, "skill", "tool", "final"]


# The second skill's folder may be named differently, or be the same skill loaded again.
@pytest.mark.parametrize(("second", "directory"), [("x:two", "two"), ("x:two", "renamed"), ("x:one", "one")])
@pytest.mark.parametrize("form", ["stream", "transcript"])
def test_a_skill_without_a_body_does_not_take_the_next_ones(run_dir, form, second, directory):
    one, two = call("t1", "Skill", skill="x:one"), call("t2", "Skill", skill=second)
    body = [text(body_text(directory))]
    if form == "stream":
        synthetic = {
            "type": "user", "parent_tool_use_id": None, "isSynthetic": True, "message": {"role": "user", "content": body},
        }  # fmt: skip
        rows = [init(), said(one), answered("t1", "Launching"), said(two, mid="m2"), answered("t2", "Launching")]
        path = run_dir([*rows, synthetic, said(text("Done."), mid="m3"), result()])
    else:
        rows = [t_user("Start."), t_said(one, mid="m1"), t_answered("t1", "Launching"), t_said(two, mid="m2")]
        meta_body = t_user(body, isMeta=True, sourceToolUseID="t2")
        path = run_dir([*rows, t_answered("t2", "Launching"), meta_body, t_said(text("Done."), mid="m3")], prompt=None)

    assert skill_bodies(parse(path)) == [("x:one", False), (second, True)]


def test_a_skill_without_a_body_does_not_take_a_slash_commands(run_dir):
    rows = [
        t_user("Start."),
        t_said(call("t1", "Skill", skill="x:one"), mid="m1"),
        t_answered("t1", "Launching"),
        t_said(text("Loaded."), mid="m2"),
        t_user("<command-name>/x:two</command-name>"),
        t_user([text(body_text("two"))], isMeta=True),
        t_said(text("Done."), mid="m3"),
    ]

    assert skill_bodies(parse(run_dir(rows, prompt=None))) == [("x:one", False), ("x:two", True)]


def test_a_slash_command_never_names_a_subagents_skill(run_dir):
    # The subagent has the skill preloaded, so its file has the body but no Skill call.
    main = [
        t_user("<command-name>/x:plan</command-name>"),
        t_said(call("a1", "Agent", subagent_type="x:helper", prompt="go"), mid="m1"),
        t_answered("a1", "Report."),
        t_said(text("Done."), mid="m2"),
    ]
    side = [
        side_row(t_user("go")),
        side_row(t_user([text(body_text("gl-recon"))], isMeta=True)),
        side_row(t_said(text("Report."), mid="s1")),
    ]
    subagents = {"aa": ({"agentType": "x:helper", "toolUseId": "a1"}, side)}

    trace = parse(run_dir(main, prompt=None, subagents=subagents))

    assert only(trace, kind="skill", actor="x:helper").name.split(":")[-1] == "gl-recon"


# --- rows that are easy to lose --------------------------------------------


@pytest.mark.parametrize("form", ["stream", "transcript"])
def test_a_result_without_its_call_is_kept_as_unknown(run_dir, form):
    if form == "stream":
        path = run_dir([init(), answered("lost", "cash 100"), said(text("Done.")), result()])
    else:
        rows = [t_user("Start."), t_answered("lost", "cash 100"), t_said(text("Done."), mid="m1")]
        path = run_dir(rows, prompt=None)

    step = only(parse(path), kind="tool")

    assert (step.name, step.output, step.tool_use_id) == ("unknown", "cash 100", "lost")


def test_a_message_typed_while_the_agent_works_is_a_prompt(run_dir):
    # Inferred shape: no recording has a queued_command attachment yet.
    def attachment(type, prompt):
        return {"type": "attachment", "sessionId": "s1", "attachment": {"type": type, "prompt": prompt}}

    rows = [
        t_user("Start."),
        t_said(call("t1", "Bash", command="ls"), mid="m1"),
        t_answered("t1", "a.txt"),
        attachment("queued_command", "Check cash too."),
        attachment("something_else", "IGNORE-ME"),
        t_said(text("Done."), mid="m2"),
    ]

    trace = parse(run_dir(rows, prompt=None))

    assert [(s.kind, s.text) for s in trace.steps if s.kind != "tool"] == [
        ("prompt", "Start."),
        ("prompt", "Check cash too."),
        ("final", "Done."),
    ]
    assert kinds(trace) == ["prompt", "tool", "prompt", "final"]
    assert "IGNORE-ME" not in dumped(trace)


def test_denied_calls_in_a_transcript_are_listed(run_dir):
    refusal = "Permission to use Read has been denied because Claude Code is running in don't ask mode."

    def replied(id, content, is_error):
        block = {"type": "tool_result", "tool_use_id": id, "content": content, "is_error": is_error}
        return t_user([block])

    rows = [
        t_user("Start."),
        t_said(call("t1", "Read", file_path="/secret.txt"), mid="m1"),
        replied("t1", refusal, True),
        t_said(call("t2", "Bash", command="false"), mid="m2"),
        replied("t2", "Exit code 1", True),
        t_said(call("t3", "Bash", command="cat notes.txt"), mid="m3"),
        replied("t3", refusal, False),
        t_said(text("Done."), mid="m4"),
    ]

    trace = parse(run_dir(rows, prompt=None))

    assert trace.denials == [{"tool": "Read", "input": {"file_path": "/secret.txt"}}]
