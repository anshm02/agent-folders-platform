"""A stored raw run becomes ordered steps.

`raw.jsonl` holds either the headless stream (`claude -p --output-format stream-json`) or a session transcript
(hand runs). Both hold the same messages; they differ in how a subagent's rows are linked to the call that
started it, and in where the prompt, cost and versions are. So: read the rows, pair each with the id of its
parent call, build the steps per parent, then put each subagent's steps right after its call.
"""

import json
import re
from dataclasses import asdict, dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from evalcore import measures

MAIN = "main"
LOST_CALL = "unknown"  # the name of a call whose own line is missing from the log
AGENT_TOOLS = ("Agent", "Task")  # Task is the older name
SKILL_BODY = "Base directory for this skill:"
LOCAL_COMMAND = "<local-command-"
NOTIFICATION = "<task-notification>"
INTERRUPTED = "[Request interrupted by user"
DENIED = re.compile(r"Permission to use .+ has been denied")
ENDED_EARLY = "The run ended early: the log stops before the final answer."
FILE_INPUTS = ("file_path", "path", "notebook_path", "command")
LOADED = ("skills", "agents", "mcp_servers", "plugins", "tools")
TITLE_LENGTH = 100


@dataclass
class Step:
    kind: str  # prompt | skill | agent | tool | text | final
    i: int = 0
    name: str | None = None
    actor: str = MAIN  # or the agent type
    stage: str | None = None
    title: str = ""
    input: dict | None = None
    output: str | None = None  # None: no result was recorded
    is_error: bool = False
    text: str | None = None
    tool_use_id: str | None = None
    fake: bool = False

    def to_dict(self):
        return asdict(self)


@dataclass
class Trace:
    steps: list[Step]
    final_text: str = ""
    model: str | None = None
    cli_version: str | None = None
    cost_usd: float | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    duration_ms: int | None = None
    num_turns: int = 0
    loaded: dict = field(default_factory=dict)
    denials: list[dict] = field(default_factory=list)
    error: str | None = None
    skipped_lines: int = 0

    def to_dict(self):
        return asdict(self)


def parse(run_dir, stages=None) -> Trace:
    run_dir = Path(run_dir)
    rows, skipped = read_rows(run_dir / "raw.jsonl")
    if any("sessionId" in row for row in rows):
        return parse_transcript(run_dir, rows, skipped, stages)
    return parse_stream(run_dir, rows, skipped, stages)


# --- the two forms ---------------------------------------------------------


def parse_stream(run_dir, rows, skipped, stages):
    inits = [r for r in rows if r.get("type") == "system" and r.get("subtype") == "init"]
    results = [r for r in rows if r.get("type") == "result"]
    init = inits[0] if inits else {}
    last = results[-1] if results else {}

    builder = StepBuilder()
    prompt = read_json(run_dir / "meta.json").get("prompt")
    if prompt:
        builder.add_prompt(prompt)
        command = re.match(r"/(\S+)", prompt)
        skill = command and skill_of_command(command[1], init.get("skills", []))
        if skill:
            builder.add_skill(skill)
    for row in rows:
        builder.read(row, row.get("parent_tool_use_id"), row.get("subagent_type"))

    # A run can have several results; work after the last one means that it was cut off.
    kinds = [r.get("subtype") if r.get("type") == "system" else r.get("type") for r in rows]
    ended_early = next((k for k in reversed(kinds) if k in ("init", "assistant", "result")), None) != "result"
    answers = [r["result"] for r in results if r.get("result") and not r.get("is_error")]
    if ended_early:
        error, final_text = ENDED_EARLY, builder.last_main_text()
    elif last.get("is_error"):
        error, final_text = str(last.get("result") or last.get("subtype")), ""
    else:
        error, final_text = None, answers[-1] if answers else builder.last_main_text()

    denied = {d["tool_use_id"]: d for r in results for d in r.get("permission_denials") or []}
    model_usage = list((last.get("modelUsage") or {}).values())
    if model_usage:
        inputs = ("inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
        tokens_in = sum(u[key] for u in model_usage for key in inputs)
        tokens_out = sum(u["outputTokens"] for u in model_usage)
    else:
        tokens_in, tokens_out = count_tokens(rows)

    return Trace(
        steps=finish_steps(builder, final_text, not ended_early, stages, fake_tool_names(run_dir)),
        final_text=final_text,
        model=init.get("model") or first_model(rows),
        cli_version=init.get("claude_code_version"),
        cost_usd=measures.amount(last.get("total_cost_usd")),  # cumulative
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        duration_ms=sum(r.get("duration_ms") or 0 for r in results) if results else None,
        num_turns=sum(r.get("num_turns") or 0 for r in results),
        loaded={key: init.get(key) or [] for key in LOADED},
        denials=[{"tool": d["tool_name"], "input": d.get("tool_input")} for d in denied.values()],
        error=error,
        skipped_lines=skipped,
    )


def skill_of_command(command, skills):
    """The skill a slash command runs. It may leave out the plugin's name if only one skill fits."""
    if command in skills:
        return command
    short = [skill for skill in skills if skill.split(":")[-1] == command]
    return short[0] if len(short) == 1 else None


def parse_transcript(run_dir, rows, skipped, stages):
    agent_files = {}
    for path in sorted((run_dir / "subagents").glob("agent-*.jsonl")):
        agent_files[path], agent_skipped = read_rows(path)
        skipped += agent_skipped
    all_rows = [*rows, *(row for agent_rows in agent_files.values() for row in agent_rows)]
    calls = agent_calls(all_rows)

    builder = StepBuilder(is_transcript=True)
    for row in rows:
        builder.read(row, calls.get(row.get("agentId"), "sidechain") if row.get("isSidechain") else None)
    for path, agent_rows in agent_files.items():
        meta = read_json(path.with_suffix(".meta.json"))
        parent = meta.get("toolUseId") or calls.get(path.stem.removeprefix("agent-")) or path.stem
        for row in agent_rows:
            builder.read(row, parent, meta.get("agentType"))

    error = builder.transcript_error()
    final_text = "" if error else builder.last_main_text()
    steps = finish_steps(builder, final_text, False, stages, fake_tool_names(run_dir))
    main_rows = [r for r in rows if not r.get("isSidechain")]
    costs = [r for r in rows if r.get("type") == "cost-state"]
    cost = costs[-1] if costs else {}
    tokens_in, tokens_out = count_tokens(all_rows)
    return Trace(
        steps=steps,
        final_text=final_text,
        model=first_model(main_rows),
        cli_version=next((r["version"] for r in rows if r.get("version")), None),
        cost_usd=cost.get("totalCostUSD"),
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        duration_ms=cost.get("totalDuration") or elapsed_ms(main_rows),
        num_turns=len({message_of(r).get("id") for r in main_rows if r.get("type") == "assistant"}),
        loaded={key: [] for key in LOADED},  # a transcript doesn't say
        denials=[
            {"tool": {"skill": "Skill", "agent": "Agent"}.get(s.kind, s.name), "input": s.input}
            for s in steps
            if s.is_error and DENIED.match(s.output or "")
        ],
        error=error,
        skipped_lines=skipped,
    )


def agent_calls(rows):
    """Agent id to the id of the call that started it, from the results of those calls."""
    calls = {}
    for row in rows:
        agent_id = details_of(row).get("agentId")
        for block in blocks_of(row) if agent_id else []:
            if block.get("type") == "tool_result":
                calls.setdefault(agent_id, block["tool_use_id"])
    return calls


# --- messages to steps -----------------------------------------------------


class StepBuilder:
    """Collects steps per parent call. The main session's parent is None."""

    def __init__(self, is_transcript=False):
        self.is_transcript = is_transcript  # only transcripts record what the user typed
        self.by_parent: dict[str | None, list[Step]] = {None: []}
        self.agent_types: dict[str, str] = {}
        self.calls: dict[str, Step] = {}
        self.launched: list[Step] = []  # background agents, whose result only says that they started
        self.reports: dict[str, tuple[str, bool]] = {}  # call id to a background agent's (output, is_error)
        self.loading: dict[str | None, Step] = {}  # per parent, the skill whose instructions may come next
        self.command: str | None = None  # the slash command typed just before
        self.failures: dict[int, str] = {}  # number of main steps so far to what went wrong at that point

    def read(self, row, parent, agent_type=None):
        if parent and agent_type:
            self.agent_types[parent] = agent_type
        kind = row.get("type")
        if kind == "assistant":
            self.loading.pop(parent, None)
            if parent is None:
                self.command = None
            for block in blocks_of(row):
                self.read_assistant_block(block, parent)
            if parent is None and row.get("isApiErrorMessage"):
                self.failures[len(self.by_parent[None])] = flatten(blocks_of(row))
        elif kind == "user":
            for block in blocks_of(row):
                if block.get("type") == "tool_result":
                    self.add_result(block, row, parent)
            self.read_user_text(flatten([b for b in blocks_of(row) if b.get("type") != "tool_result"]), row, parent)
        elif kind == "attachment" and (row.get("attachment") or {}).get("type") == "queued_command":
            self.read_user_text(flatten(row["attachment"].get("prompt")), row, parent)
        elif kind == "system" and row.get("subtype") == "task_notification":
            self.add_report(row.get("tool_use_id"), row.get("status"), row.get("summary"))

    def read_user_text(self, text, row, parent):
        if text.startswith(SKILL_BODY):
            self.add_skill_body(text, row, parent)
        elif text.startswith(NOTIFICATION):
            self.read_notification(text)
        elif self.is_transcript and parent is None:
            self.read_typed(text, row)

    def read_assistant_block(self, block, parent):
        if block.get("type") == "text" and block["text"].strip():
            self.add(Step("text", text=block["text"]), parent)
        elif block.get("type") == "tool_use":
            self.add_call(block, parent)

    def add(self, step, parent=None):
        self.by_parent.setdefault(parent, []).append(step)

    def add_call(self, block, parent):
        name, given = block["name"], block.get("input") or {}
        step = Step("tool", name=name, title=title_of(name, given), input=given, tool_use_id=block["id"])
        if name == "Skill":
            step.kind, step.name = "skill", given.get("skill")
            step.title = step.name or name
        elif name in AGENT_TOOLS:
            step.kind, step.name = "agent", given.get("subagent_type") or "general-purpose"
        self.calls[step.tool_use_id] = step
        self.add(step, parent)

    def add_result(self, block, row, parent):
        id = block.get("tool_use_id")
        if id not in self.calls:  # the line with the call is lost
            self.add_call({"id": id, "name": LOST_CALL}, parent)
        step = self.calls[id]
        step.output = flatten(block.get("content"))
        step.is_error = bool(block.get("is_error"))
        if step.kind == "skill":
            self.loading[parent] = step
        if details_of(row).get("status") == "async_launched":
            self.launched.append(step)

    def read_notification(self, text):
        def tag(name):
            found = re.search(f"<{name}>(.*?)</{name}>", text, re.DOTALL)
            return found and found[1]

        report = re.search(r"<result>(.*)</result>", text, re.DOTALL)
        self.add_report(tag("tool-use-id"), tag("status"), report[1] if report else tag("summary"))

    def add_report(self, id, status, output):
        self.reports[id] = (output, status != "completed")

    def add_prompt(self, text):
        self.add(Step("prompt", title="Prompt", text=text))

    def add_skill(self, name, parent=None):
        """A skill without a Skill call: a slash command loaded it, or the agent starts with it."""
        step = Step("skill", name=name, title=name)
        self.add(step, parent)
        self.loading[parent] = step

    def add_skill_body(self, text, row, parent):
        """Transcripts name the call. In a stream the body follows its call's result."""
        step = self.calls.get(row.get("sourceToolUseID")) or self.loading.get(parent)
        if not step:
            directory = Path(text.splitlines()[0].removeprefix(SKILL_BODY).strip()).name
            self.add_skill(self.command if parent is None and self.command else directory, parent)
            step = self.loading[parent]
        step.output = text
        self.loading.pop(parent, None)

    def read_typed(self, text, row):
        main = self.by_parent[None]
        if text.startswith(LOCAL_COMMAND) and self.command and main[-1].kind == "prompt":
            main.pop()  # /clear and the like: the CLI answered it, not the agent
            self.command = None
        if text.startswith(INTERRUPTED):
            self.failures[len(main)] = "Interrupted by the user."
            return
        if not text.strip() or text.startswith(LOCAL_COMMAND) or row.get("isMeta") or row.get("isCompactSummary"):
            return
        command = re.search(r"<command-name>/?(.*?)</command-name>", text)
        self.command = command[1] if command else None
        if command:
            args = re.search(r"<command-args>(.*?)</command-args>", text, re.DOTALL)
            text = f"/{command[1]} {args[1] if args else ''}".strip()
        self.loading.pop(None, None)
        self.add_prompt(text)

    def transcript_error(self):
        """A session is finished if its last main step is an answer and nothing went wrong after it."""
        main = self.by_parent[None]
        if len(main) in self.failures:
            return self.failures[len(main)]
        return None if main and main[-1].kind == "text" else ENDED_EARLY

    def last_main_text(self):
        return next((s.text for s in reversed(self.by_parent[None]) if s.kind == "text"), "")


def finish_steps(builder, final_text, has_result, stages, fakes):
    """Order, number, stage and mark the collected steps.

    The last text becomes the final step. If other work came after it, only a result event proves it was final.
    """
    main = builder.by_parent[None]
    final = []
    if main and main[-1].kind == "text" and main[-1].text.strip() == final_text.strip():
        main.pop()
        final = [Step("final", title="Final answer", text=final_text)]
    elif final_text and has_result:
        final = [Step("final", title="Final answer", text=final_text)]

    for step in builder.launched:
        step.output, step.is_error = builder.reports.get(step.tool_use_id, (None, False))

    steps = []

    def place(children, actor, stage):
        for step in children:
            step.actor = actor
            step.stage = stage = matching_stage(step, stages) or stage
            steps.append(step)
            inside = builder.by_parent.pop(step.tool_use_id, None) if step.tool_use_id else None
            if inside:
                # The subagent starts in this stage. Its own changes end with it.
                place(inside, builder.agent_types.get(step.tool_use_id) or step.name, stage)
        return stage

    stage = place(builder.by_parent.pop(None), MAIN, None)
    while builder.by_parent:  # subagents whose call is missing from the log
        parent = next(iter(builder.by_parent))
        place(builder.by_parent.pop(parent), builder.agent_types.get(parent) or "unknown agent", None)
    place(final, MAIN, stage)

    for i, step in enumerate(steps):
        step.i = i
        step.fake = step.kind == "tool" and step.name in fakes
        step.title = step.title or first_line(step.text or "")
    return steps


def matching_stage(step, stages):
    """The first stage that names this step's skill, agent, tool or files."""
    for stage in stages or []:
        match = stage.get("match") or {}
        if step.kind == "skill":
            found = matches(match.get("skills"), step.name)
        elif step.kind == "agent":
            found = matches(match.get("agents"), step.name)
        elif step.kind == "tool":
            files = [step.input[key] for key in FILE_INPUTS if isinstance(step.input.get(key), str)]
            found = matches(match.get("tools"), step.name) or any(
                fnmatchcase(file, pattern) for file in files for pattern in match.get("files") or []
            )
        else:
            found = False
        if found:
            return stage["id"]
    return None


def matches(patterns, name):
    """Globs match a name with or without its plugin prefix."""
    names = (name or "", (name or "").split(":")[-1])
    return any(fnmatchcase(n, pattern) for pattern in patterns or [] for n in names)


# --- reading ---------------------------------------------------------------


def read_rows(path):
    """The JSON objects of a file, and how many lines were not one."""
    rows, skipped = [], 0
    if not path.exists():
        return rows, skipped
    for line in path.read_text(errors="replace").split("\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if isinstance(row, dict):
            rows.append(row)
        else:
            skipped += 1
    return rows, skipped


def read_json(path):
    """An object from a file, or an empty one if the file is missing or damaged."""
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def fake_tool_names(run_dir):
    calls, _ = read_rows(run_dir / "tool_calls.jsonl")
    return {f"mcp__{c['server']}__{c['tool']}" for c in calls}


def details_of(row):
    """The structured form of a tool result. Some tools give a string or a list instead."""
    details = row.get("tool_use_result") or row.get("toolUseResult")
    return details if isinstance(details, dict) else {}


def message_of(row):
    return row.get("message") or {}


def blocks_of(row):
    content = message_of(row).get("content") or []
    return [{"type": "text", "text": content}] if isinstance(content, str) else content


def flatten(content):
    """Text of a message or tool result. Images and other blocks become a short placeholder."""
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if block.get("type") == "text":
            parts.append(block["text"])
        else:
            detail = (block.get("source") or {}).get("media_type") or block.get("tool_name")
            parts.append(f"[{block.get('type')}: {detail}]" if detail else f"[{block.get('type')}]")
    return "\n".join(parts)


def title_of(name, given):
    """What the agent said the call is for, or else its first text input."""
    about = given.get("description") or next((v for v in given.values() if isinstance(v, str) and v.strip()), name)
    return first_line(str(about))


def first_line(text):
    line = next(iter(text.strip().splitlines()), "")
    return line if len(line) <= TITLE_LENGTH else line[: TITLE_LENGTH - 3] + "..."


def count_tokens(rows):
    """Input and output tokens. Rows of one message repeat its usage, so each message counts once."""
    usage = {message_of(r).get("id"): message_of(r).get("usage") or {} for r in rows if r.get("type") == "assistant"}
    inputs = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    return (
        sum(u.get(key) or 0 for u in usage.values() for key in inputs),
        sum(u.get("output_tokens") or 0 for u in usage.values()),
    )


def first_model(rows):
    models = (message_of(r).get("model") for r in rows if r.get("type") == "assistant")
    return next((m for m in models if m and m != "<synthetic>"), None)


def elapsed_ms(rows):
    times = [at for at in (measures.moment(r.get("timestamp")) for r in rows) if at]
    return round((max(times) - min(times)).total_seconds() * 1000) if times else None
