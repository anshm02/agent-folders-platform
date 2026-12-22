"""A fake MCP server over stdio: one JSON message per line.

It answers only from its config file, opens no network connection and writes nothing but its log.
Runs as a script on the system Python (3.9), so it uses the standard library only.
"""

import argparse
import fcntl
import json
import sys
from datetime import datetime, timezone

DEFAULT_PROTOCOL = "2025-06-18"
METHOD_NOT_FOUND = -32601
WRITE_REPLY = {"status": "recorded", "note": "Test environment: nothing was changed"}


class ToolError(Exception):
    """The message is shown to the agent as a failed tool call."""


# --- answers ------------------------------------------------------------------------------


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def same(a, b):
    """Equal ignoring case and surrounding spaces. A number equals its text form."""
    if is_number(a) or is_number(b):
        try:
            return float(a) == float(b)
        except (TypeError, ValueError):
            return False
    return str(a).strip().casefold() == str(b).strip().casefold()


def matches_any(cell, wanted):
    options = wanted if isinstance(wanted, list) else [wanted]
    return any(same(cell, option) for option in options)


def has_every_word(row, columns, query):
    text = "\n".join(str(row.get(column, "")) for column in columns).casefold()
    return all(word in text for word in str(query).casefold().split())


def query_table(spec, tables, arguments):
    """Filter a table. An argument that is missing or null does not filter."""
    rows = tables.get(spec["table"], [])
    given = {name: value for name, value in arguments.items() if value is not None}
    for argument, column in spec.get("where", {}).items():
        if argument in given:
            rows = [row for row in rows if matches_any(row.get(column), given[argument])]
    for argument, columns in spec.get("search", {}).items():
        if argument in given:
            rows = [row for row in rows if has_every_word(row, columns, given[argument])]
    limit_arg = spec.get("limit_arg")
    if limit_arg in given:
        rows = rows[: parse_limit(limit_arg, given[limit_arg])]
    return {"count": len(rows), spec.get("wrap", "results"): rows}


def parse_limit(name, value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        raise ToolError(f"{name} must be a whole number") from None


# --- server -------------------------------------------------------------------------------


class Server:
    def __init__(self, config, log_path):
        self.name = config["server"]
        self.tools = config["tools"]
        self.data = config["data"]
        self.log_path = log_path
        self.seq = 0

    def handle(self, method, params):
        """Return the result of a request, or None if the method is unknown."""
        if method == "initialize":
            return {
                "protocolVersion": params.get("protocolVersion", DEFAULT_PROTOCOL),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": self.name, "version": "1.0.0"},
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [self.describe(name) for name in self.tools]}
        if method == "tools/call":
            return self.call(params.get("name"), params.get("arguments") or {})
        return None

    def describe(self, name):
        tool = self.tools[name]
        return {
            "name": name,
            "description": tool["description"],
            "inputSchema": tool["input"],
            "annotations": {"readOnlyHint": not tool.get("writes", False)},
        }

    def call(self, name, arguments):
        try:
            result, is_error = self.answer(name, arguments), False
        except ToolError as error:
            result, is_error = str(error), True
        self.log(name, arguments, result, is_error)
        text = result if is_error else json.dumps(result, ensure_ascii=False)
        return {"content": [{"type": "text", "text": text}], "isError": is_error}

    def answer(self, name, arguments):
        if name not in self.tools:
            raise ToolError(f"Unknown tool: {name}")
        if not isinstance(arguments, dict):
            raise ToolError("arguments must be an object")
        errors = self.data.get("errors", {})
        if name in errors:
            raise ToolError(errors[name])
        overrides = self.data.get("answers", {})
        if name in overrides:
            return overrides[name]
        tool = self.tools[name]
        if tool.get("writes"):
            return WRITE_REPLY
        spec = tool["answer"]
        if "value" in spec:
            return spec["value"]
        return query_table(spec, self.data.get("tables", {}), arguments)

    def log(self, name, arguments, result, is_error):
        """Append one line. The servers of a run share the file, so each write is locked."""
        self.seq += 1
        entry = {
            "seq": self.seq,
            "server": self.name,
            "tool": name,
            "arguments": arguments,
            "result": result,
            "writes": bool(self.tools.get(name, {}).get("writes")),
            "is_error": is_error,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        line = json.dumps(entry).encode() + b"\n"
        with open(self.log_path, "ab") as log:
            fcntl.flock(log, fcntl.LOCK_EX)  # released when the file closes, after the flush
            log.write(line)


def serve(server, stdin, stdout):
    for line in stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        # Notifications have no id and get no reply.
        if not isinstance(message, dict) or "id" not in message or "method" not in message:
            continue
        reply = {"jsonrpc": "2.0", "id": message["id"]}
        result = server.handle(message["method"], message.get("params") or {})
        if result is None:
            error = f"Method not found: {message['method']}"
            reply["error"] = {"code": METHOD_NOT_FOUND, "message": error}
        else:
            reply["result"] = result
        stdout.write(json.dumps(reply).encode() + b"\n")
        stdout.flush()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--log", required=True)
    args = parser.parse_args()
    with open(args.config, encoding="utf-8") as file:
        config = json.load(file)
    serve(Server(config, args.log), sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    main()
