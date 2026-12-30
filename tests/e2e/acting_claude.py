"""The fake `claude` of the end-to-end tests: it plays the agent, the AI grader and the drafting. No tokens, no network.

`tests/fixtures/fake_claude.py` reads the arguments, talks to the fake tool servers and writes the stream. This file
adds an agent that really works in its folder, step by step, as a run's page shows it. FAKE_CAST names a JSON file:

  agents   a list of parts. The first whose `when` fits plays: {prompt_contains, model}. A part has `takes`, one for each
           time it is played; the last one repeats. Or it has `works_as`: "prior-auth" (acting_prior_auth.py) or
           "invoices" (acting_invoices.py, which also explains that folder and writes its tests).
           A take: {steps: [[tool, input], ...], files: {path: base64}, final, cost, sleep_s, limit_until}.
           A Write step takes the text from `files`; files without a step of their own are there at the end.
  judges   {criterion id: {looks_for, found, missing}}. The AI grader passes a criterion only if the run's answer or
           files hold these words, and quotes the line. So a verdict depends on the run and never on the test's name.
  tests    what drafting answers when it is asked for tests
  checks   the same for the checks of one run

Every call is noted in calls.jsonl beside the cast. A call that nobody has a part for ends with exit code 97.
"""

import base64
import fcntl
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

sys.dont_write_bytecode = True  # nothing is written outside the temporary folder
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))

import acting_invoices  # noqa: E402
import fake_claude as fake  # noqa: E402

COST = 0.21


class Output(fake.Output):
    cost = 0.01

    def event(self, **event):
        if event["type"] == "result" and not event["is_error"]:
            event["total_cost_usd"] = self.cost
        super().event(**event)


class Agent:
    """Uses tools as Claude Code does, and notes each call and its answer in the stream."""

    def __init__(self, options, output):
        self.output, self.turns = output, 1
        self.plugin = Path(fake.last(options, "--plugin-dir"))
        specs = fake.mcp_specs(options)
        self.servers = {name: fake.McpClient(name, spec) for name, spec in specs.items()}
        output.event(
            type="system", subtype="init", cwd=os.getcwd(), model=output.model, claude_code_version="2.1.355",
            tools=["Bash", "Read", "Write", "Skill"]
            + [f"mcp__{name}__{tool}" for name, server in self.servers.items() for tool in server.tools],
            mcp_servers=[{"name": name, "status": "connected"} for name in specs], plugins=fake.plugins(options),
            skills=[], agents=[], permissionMode="dontAsk", apiKeySource="none",
        )  # fmt: skip

    def use(self, tool, given):
        """Returns the tool's answer as text."""
        self.turns += 1
        use_id = "toolu_" + uuid.uuid4().hex[:24]
        self.output.message("assistant", {"type": "tool_use", "id": use_id, "name": tool, "input": given})
        text, is_error = self._answer(tool, given)
        self.output.message(
            "user", {"type": "tool_result", "tool_use_id": use_id, "content": text, "is_error": is_error}
        )
        if tool == "Skill":
            folder = self._skill(given["skill"])
            body = f"Base directory for this skill: {folder}\n\n{(folder / 'SKILL.md').read_text('utf-8')}"
            self.output.message("user", {"type": "text", "text": body})
        return text

    def _answer(self, tool, given):
        if tool.startswith("mcp__"):
            _, server, name = tool.split("__", 2)
            answer = self.servers[server].request("tools/call", {"name": name, "arguments": given})
            return "\n".join(part["text"] for part in answer["content"]), bool(answer.get("isError"))
        if tool == "Read":
            path = Path(given["file_path"])
            return ("A PDF file" if path.suffix == ".pdf" else path.read_text("utf-8")), False
        if tool == "Write":
            path = Path(given["file_path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(given["content"], "utf-8")
            return f"File created successfully at: {path}", False
        if tool == "Skill":
            return f"Launching skill: {given['skill']}", False
        if tool == "Bash":
            return "Done", False
        fake.stop(f"acting claude: it can't use {tool}", fake.MISUSED)

    def _skill(self, name):
        """The folder is a plugin with skills, or a single skill."""
        inside = self.plugin / "skills" / name.split(":")[-1]
        return inside if inside.is_dir() else self.plugin

    def leave(self):
        for server in self.servers.values():
            server.close()

    def answer(self, text):
        self.output.message("assistant", {"type": "text", "text": text})
        fake.emit_result(self.output, text, False, turns=self.turns)


def part_for(cast, prompt, model):
    for number, part in enumerate(cast["agents"]):
        when = part.get("when", {})
        if when.get("prompt_contains", "") in prompt and when.get("model", model) == model:
            return number, part
    fake.stop(f"acting claude: no part for {model} and {prompt[:200]!r}", fake.MISUSED)


def next_take(cast_path, number, takes):
    """Counted for all processes together."""
    with open(f"{cast_path}.played.json", "a+", encoding="utf-8") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        file.seek(0)
        played = json.loads(file.read() or "{}")
        count = played.get(str(number), 0)
        file.seek(0)
        file.truncate()
        file.write(json.dumps({**played, str(number): count + 1}))
    return takes[min(count, len(takes) - 1)]


def play_agent(cast, cast_path, options, prompt, output):
    number, part = part_for(cast, prompt, output.model)
    if part.get("works_as") == "prior-auth":
        import acting_prior_auth

        output.cost = COST
        agent = Agent(options, output)
        final = acting_prior_auth.review(agent)
        agent.leave()
        agent.answer(final)
        return 0
    if part.get("works_as") == "invoices":
        time.sleep(part.get("sleep_s", 0))
        agent = Agent(options, output)
        final = acting_invoices.review(agent, prompt)
        agent.leave()
        agent.answer(final)
        return 0
    take = next_take(cast_path, number, part["takes"])
    if take.get("limit_until"):
        return hit_the_limit(output, take["limit_until"])
    output.cost = take.get("cost", COST)
    agent = Agent(options, output)
    files = {name: base64.b64decode(body) for name, body in take.get("files", {}).items()}
    for tool, given in take["steps"]:
        if tool == "Write":
            given = {**given, "content": files.pop(given["file_path"]).decode()}
        agent.use(tool, given)
    time.sleep(take.get("sleep_s", 0))
    for name, body in files.items():
        Path(name).parent.mkdir(parents=True, exist_ok=True)
        Path(name).write_bytes(body)
    agent.leave()
    agent.answer(take["final"])
    return 0


def hit_the_limit(output, until):
    text = "You've hit your session limit"
    output.event(type="rate_limit_event", rate_limit_info={
        "status": "rejected", "resetsAt": until, "rateLimitType": "five_hour",
    })  # fmt: skip
    output.message("assistant", {"type": "text", "text": text}, error="rate_limit")
    fake.emit_result(output, text, is_error=True)
    return 1


# --- the AI grader ------------------------------------------------------------------------


def outcome_of(prompt):
    """The final answer and the files of the run, as the grader sees them."""
    return prompt[prompt.index("<final_answer") : prompt.rindex("</run>")]


def lines_of(text):
    lines = (re.sub(r"</?(final_answer|file)\b[^>]*>", "", line).strip() for line in text.splitlines())
    return [line for line in lines if len(line) > 8]


def judge(cast, prompt):
    criterion = re.findall(r'<criterion id="([^"]+)">', prompt)[-1]
    rule, lines = cast["judges"].get(criterion) or acting_invoices.judge(prompt, criterion), lines_of(outcome_of(prompt))
    if not rule:
        fake.stop(f"acting claude: nobody knows how to judge {criterion!r}", fake.MISUSED)
    proof = [line for line in lines if rule["looks_for"] in line]
    return {
        "criterion_id": criterion, "findings": f"Looked for {rule['looks_for']!r} in the answer and the files.",
        "verdict": "passed" if proof else "failed", "reason": rule["found"] if proof else rule["missing"],
        "quotes": (proof or lines)[:1],
    }  # fmt: skip


def explain(prompt):
    failed = prompt[prompt.rindex("<failed_checks>") :]
    [first, *_] = lines_of(failed)
    [answer, *_] = lines_of(outcome_of(prompt)) or ["Nothing"]
    return {
        "context": "Both ledgers were connected, and nobody was there to answer questions.",
        "task": f"One thing that had to hold: {first}.",
        "action": acting_invoices.explain(answer),
        "result": "So this try can't be used as it is.",
    }


def answer_question(cast, prompt, options, output):
    if '<criterion id="' in prompt:
        answer = judge(cast, prompt)
    elif "<failed_checks>" in prompt:
        answer = explain(prompt)
    elif found := acting_invoices.answer(prompt):
        answer = found
        time.sleep(cast.get("drafting_s", 0))
    elif "new tests for this folder" in prompt:
        answer = {"tests": cast["tests"]}
        time.sleep(cast.get("drafting_s", 0))
    elif "Write the criteria for this request" in prompt:
        answer = {"criteria": cast["checks"]}
        time.sleep(cast.get("drafting_s", 0))
    else:
        fake.stop(f"acting claude: what is this question? {prompt[-300:]!r}", fake.MISUSED)
    output.event(
        type="system", subtype="init", cwd=os.getcwd(), model=output.model, claude_code_version="2.1.355", tools=[],
        mcp_servers=[], plugins=[], skills=[], agents=[], permissionMode="dontAsk", apiKeySource="none",
    )  # fmt: skip
    text = json.dumps(answer)
    output.message("assistant", {"type": "text", "text": text})
    fake.emit_result(output, text, False, structured=answer if "--json-schema" in options else None)
    return 0


def main():
    options, positionals = fake.parse_args(sys.argv[1:])
    argument = " ".join(positionals)
    prompt = "\n".join(part for part in (argument, fake.read_stdin(wait_for_end=not argument)) if part)
    cast_path = os.environ["FAKE_CAST"]
    cast = json.loads(Path(cast_path).read_text("utf-8"))
    is_agent = "--plugin-dir" in options
    output = Output(str(uuid.uuid4()), fake.last(options, "--model"), 0)
    note = {"pid": os.getpid(), "is_agent": is_agent, "model": output.model, "prompt": prompt, "cwd": os.getcwd()}
    fake.append_line(str(Path(cast_path).with_name("calls.jsonl")), note)
    if is_agent:
        return play_agent(cast, cast_path, options, prompt, output)
    return answer_question(cast, prompt, options, output)


if __name__ == "__main__":
    sys.exit(main())
