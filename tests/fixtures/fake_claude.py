#!/usr/bin/env python3
"""A stand-in for the `claude` command: no tokens, no network. Standard library, Python 3.9+.

FAKE_CLAUDE_LOG     one JSON line is appended per call: argv, env, cwd, cwd_files, pid, pgid, model,
                    prompt (argument plus stdin, as the real one combines them), system, stdin.
FAKE_CLAUDE_SCRIPT  a JSON list of rules. The first rule that matches and isn't used up answers.
                    No script: every call succeeds with "ok". No matching rule: exit 97.

Rule keys, all optional:
  when          {model, prompt_contains, system_contains}; every one given must hold
  times         the rule is used up after this many calls (counted in <script>.uses.json)
  stream        a recorded JSONL file to replay; a relative path starts at the script's folder
  result        the final text
  structured    the structured_output object; only given when the caller passed --json-schema
  files         {relpath: content} written in the working directory
  tool_calls    [{server, tool, arguments}] sent to the servers of --mcp-config
  sleep_s       pause after the first event
  linger_s      pause after the last event, before the process ends
  rate_limited  true: a rejected rate_limit_event and an error result; `resets_at` sets the time
  stderr        text for stderr
  exit_code     default 0, or 1 when rate_limited. Non-zero with no answer key: no result event

Arguments are parsed as the real command does: an unknown option is an error, and so is a prompt
argument that starts with a dash.
"""

import fcntl
import json
import os
import select
import subprocess
import sys
import time
import uuid

FLAGS = {
    "-p", "--print", "--verbose", "--strict-mcp-config", "--no-session-persistence",
    "--forward-subagent-text", "--include-partial-messages", "--restricted",
}
SINGLE = {
    "--model", "--output-format", "--input-format", "--setting-sources", "--settings",
    "--plugin-dir", "--system-prompt", "--system-prompt-file", "--append-system-prompt",
    "--append-system-prompt-file", "--json-schema", "--effort", "--max-budget-usd",
    "--permission-mode", "--session-id", "--fallback-model", "--agent",
}
VARIADIC = {
    "--tools", "--allowedTools", "--allowed-tools", "--disallowedTools", "--disallowed-tools",
    "--mcp-config", "--add-dir",
}
RULE_KEYS = {
    "when", "times", "stream", "result", "structured", "files", "tool_calls", "sleep_s", "linger_s",
    "rate_limited", "resets_at", "stderr", "exit_code",
}
WHEN_KEYS = {"model", "prompt_contains", "system_contains"}
MISUSED = 97


def stop(message, code=1):
    sys.stderr.write(message + "\n")
    sys.exit(code)


# --- input --------------------------------------------------------------------------------


def parse_args(argv):
    """Returns ({option: [values]}, [positionals])."""
    options, positionals = {}, []
    i = 0
    while i < len(argv):
        arg = argv[i]
        i += 1
        if arg == "--":
            positionals += argv[i:]
            break
        if not arg.startswith("-") or arg == "-":
            positionals.append(arg)
            continue
        name, equals, value = arg.partition("=")
        if arg in FLAGS:
            options[arg] = [True]
        elif name in SINGLE | VARIADIC:
            values = options.setdefault(name, [])
            if equals:
                values.append(value)
                continue
            if i >= len(argv):
                stop("error: option '%s' argument missing" % name)
            values.append(argv[i])
            i += 1
            while name in VARIADIC and i < len(argv) and not argv[i].startswith("-"):
                values.append(argv[i])
                i += 1
        else:
            stop("error: unknown option '%s'" % arg)
    return options, positionals


def read_stdin(wait_for_end):
    """All of stdin. With a prompt argument, only what is there: an open, silent pipe is left alone."""
    chunks = []
    try:
        while wait_for_end or select.select([0], [], [], 0.2)[0]:
            chunk = os.read(0, 65536)
            if not chunk:
                break
            chunks.append(chunk)
    except (OSError, ValueError):
        pass
    return b"".join(chunks).decode("utf-8")


def last(options, name, default=None):
    return options[name][-1] if name in options else default


def system_prompt(options):
    parts = []
    for name in ("--system-prompt", "--append-system-prompt"):
        if name in options:
            parts.append(last(options, name))
        if name + "-file" in options:
            path = last(options, name + "-file")
            if not os.path.exists(path):
                stop("Error: System prompt file not found: " + path)
            with open(path, encoding="utf-8") as file:
                parts.append(file.read())
    return "\n".join(parts)


def append_line(path, record):
    with open(path, "a", encoding="utf-8") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        file.write(json.dumps(record) + "\n")


# --- rules --------------------------------------------------------------------------------


def matches(when, model, prompt, system):
    return (
        when.get("model", model) == model
        and when.get("prompt_contains", "") in prompt
        and when.get("system_contains", "") in system
    )


def choose_rule(script, model, prompt, system):
    if not script:
        return {"result": "ok"}
    with open(script, encoding="utf-8") as file:
        rules = json.load(file)
    for rule in rules:
        unknown = (set(rule) - RULE_KEYS) | (set(rule.get("when", {})) - WHEN_KEYS)
        if unknown:
            stop("fake claude: unknown rule keys %s" % sorted(unknown), MISUSED)
    with open(script + ".uses.json", "a+", encoding="utf-8") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        file.seek(0)
        uses = json.loads(file.read() or "{}")
        for index, rule in enumerate(rules):
            used = uses.get(str(index), 0)
            if matches(rule.get("when", {}), model, prompt, system) and used < rule.get("times", used + 1):
                uses[str(index)] = used + 1
                file.seek(0)
                file.truncate()
                file.write(json.dumps(uses))
                return rule
    stop("fake claude: no rule matches model=%s prompt=%r" % (model, prompt[:200]), MISUSED)


# --- MCP ----------------------------------------------------------------------------------


class McpClient:
    def __init__(self, name, spec):
        self.name = name
        self.next_id = 0
        self.process = subprocess.Popen(
            [spec["command"]] + spec.get("args", []),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=dict(os.environ, **spec.get("env", {})),
        )
        self.request("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "fake-claude", "version": "1"},
        })
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.tools = [tool["name"] for tool in self.request("tools/list", {})["tools"]]

    def send(self, message):
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        self.process.stdin.flush()

    def request(self, method, params):
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        while True:
            line = self.process.stdout.readline()
            if not line:
                stop("fake claude: MCP server %s closed the connection" % self.name, MISUSED)
            message = json.loads(line)
            if message.get("id") == self.next_id:
                break
        if "error" in message:
            return {"content": [{"type": "text", "text": message["error"]["message"]}], "isError": True}
        return message["result"]

    def close(self):
        self.process.stdin.close()
        self.process.wait(timeout=10)


def mcp_specs(options):
    specs = {}
    for value in options.get("--mcp-config", []):
        if value.lstrip().startswith("{"):
            config = json.loads(value)
        elif os.path.exists(value):
            with open(value, encoding="utf-8") as file:
                config = json.load(file)
        else:
            stop("Error: MCP config file not found: " + value)
        specs.update(config["mcpServers"])
    return specs


# --- output -------------------------------------------------------------------------------


class Output:
    def __init__(self, session_id, model, sleep_s):
        self.session_id = session_id
        self.model = model
        self.sleep_s = sleep_s

    def line(self, text):
        """The first line goes out at once, then the pause."""
        sys.stdout.write(text.rstrip("\n") + "\n")
        sys.stdout.flush()
        if self.sleep_s:
            pause, self.sleep_s = self.sleep_s, 0
            time.sleep(pause)

    def event(self, **event):
        event.update(session_id=self.session_id, uuid=str(uuid.uuid4()))
        self.line(json.dumps(event))

    def message(self, role, block, **extra):
        message = {"role": role, "content": [block]}
        if role == "assistant":
            message.update(id="msg_" + uuid.uuid4().hex, model=self.model, type="message")
        self.event(type=role, message=message, parent_tool_use_id=None, **extra)


def plugins(options):
    found = []
    for path in options.get("--plugin-dir", []):
        name = os.path.basename(os.path.normpath(path))
        found.append({"name": name, "path": path, "source": name + "@inline"})
    return found


def emit_result(output, text, is_error, structured=None, turns=1):
    event = {
        "type": "result", "subtype": "success", "is_error": is_error, "result": text,
        "api_error_status": 429 if is_error else None,
        "duration_ms": 1200, "duration_api_ms": 1000, "num_turns": turns, "stop_reason": "end_turn",
        "total_cost_usd": 0.0 if is_error else 0.0125, "permission_denials": [],
        "usage": {
            "input_tokens": 0 if is_error else 10, "cache_read_input_tokens": 0 if is_error else 200,
            "cache_creation_input_tokens": 0 if is_error else 3000, "output_tokens": 0 if is_error else 45,
        },
        "modelUsage": {} if is_error else {output.model: {
            "inputTokens": 10, "cacheReadInputTokens": 200, "cacheCreationInputTokens": 3000,
            "outputTokens": 45, "costUSD": 0.0125,
        }},
    }
    if structured is not None:
        event["structured_output"] = structured
    output.event(**event)


def play(rule, options, output, script):
    specs = mcp_specs(options)
    clients = {}
    for call in rule.get("tool_calls", []):
        name = call["server"]
        if name not in specs:
            stop("fake claude: no MCP server %r in --mcp-config" % name, MISUSED)
        if name not in clients:
            clients[name] = McpClient(name, specs[name])

    if "stream" not in rule:
        output.event(
            type="system", subtype="init", cwd=os.getcwd(), model=output.model, claude_code_version="2.1.355",
            tools=[tool for value in options.get("--tools", []) for tool in value.replace(",", " ").split()]
            + ["mcp__%s__%s" % (name, tool) for name, client in clients.items() for tool in client.tools],
            mcp_servers=[{"name": name, "status": "connected"} for name in specs],
            plugins=plugins(options), skills=[], agents=[], permissionMode="dontAsk", apiKeySource="none",
        )

    for call in rule.get("tool_calls", []):
        use_id = "toolu_" + uuid.uuid4().hex[:24]
        arguments = call.get("arguments", {})
        answer = clients[call["server"]].request("tools/call", {"name": call["tool"], "arguments": arguments})
        if "stream" not in rule:
            name = "mcp__%s__%s" % (call["server"], call["tool"])
            output.message("assistant", {"type": "tool_use", "id": use_id, "name": name, "input": arguments})
            output.message("user", {
                "type": "tool_result", "tool_use_id": use_id, "content": answer["content"],
                "is_error": bool(answer.get("isError")),
            })
    for client in clients.values():
        client.close()

    for relpath, content in rule.get("files", {}).items():
        os.makedirs(os.path.dirname(relpath) or ".", exist_ok=True)
        with open(relpath, "w", encoding="utf-8") as file:
            file.write(content)

    if "stream" in rule:
        with open(os.path.join(os.path.dirname(script), rule["stream"]), encoding="utf-8") as file:
            for line in file:
                output.line(line)
        return

    turns = 1 + len(rule.get("tool_calls", []))
    if rule.get("rate_limited"):
        output.event(type="rate_limit_event", rate_limit_info={
            "status": "rejected", "resetsAt": rule.get("resets_at", int(time.time()) + 3600),
            "rateLimitType": "five_hour",
        })
        text = "You've hit your session limit"
        output.message("assistant", {"type": "text", "text": text}, error="rate_limit")
        emit_result(output, text, is_error=True, turns=turns)
        return
    if rule.get("exit_code") and not {"result", "structured"} & set(rule):
        return
    structured = rule.get("structured")
    text = rule.get("result", "ok" if structured is None else json.dumps(structured))
    output.message("assistant", {"type": "text", "text": text})
    emit_result(output, text, False, structured if "--json-schema" in options else None, turns)


def main():
    argv = sys.argv[1:]
    if argv == ["--version"]:
        print("2.1.355 (Claude Code)")
        return 0
    options, positionals = parse_args(argv)
    if not {"-p", "--print"} & set(options):
        stop("fake claude: only -p is supported", MISUSED)
    if last(options, "--output-format") != "stream-json":
        stop("fake claude: only --output-format stream-json is supported", MISUSED)
    if "--verbose" not in options:
        stop("Error: When using --print, --output-format=stream-json requires --verbose")

    argument = " ".join(positionals)
    stdin = read_stdin(wait_for_end=not argument)
    prompt = "\n".join(part for part in (argument, stdin) if part)
    if not prompt:
        stop("Error: Input must be provided either through stdin or as a prompt argument when using --print")
    model = last(options, "--model", "claude-default")
    system = system_prompt(options)

    if os.environ.get("FAKE_CLAUDE_LOG"):
        append_line(os.environ["FAKE_CLAUDE_LOG"], {
            "argv": argv, "env": dict(os.environ), "cwd": os.getcwd(), "cwd_files": sorted(os.listdir(".")),
            "pid": os.getpid(), "pgid": os.getpgid(0), "model": model, "prompt": prompt, "system": system,
            "stdin": stdin,
        })
    script = os.environ.get("FAKE_CLAUDE_SCRIPT", "")
    rule = choose_rule(script, model, prompt, system)
    if "stderr" in rule:
        sys.stderr.write(rule["stderr"])
        sys.stderr.flush()
    play(rule, options, Output(str(uuid.uuid4()), model, rule.get("sleep_s", 0)), script)
    time.sleep(rule.get("linger_s", 0))
    return rule.get("exit_code", 1 if rule.get("rate_limited") else 0)


if __name__ == "__main__":
    sys.exit(main())
