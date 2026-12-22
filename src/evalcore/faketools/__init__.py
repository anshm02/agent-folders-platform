"""Fake MCP servers: the tools a tested folder expects, answering from the test case's data."""

import json
import re
from pathlib import Path

SERVER = Path(__file__).resolve().with_name("server.py")
TOOL_KEYS = {"description", "input", "answer", "writes"}
TABLE_KEYS = {"table", "where", "search", "limit_arg", "wrap"}


def build_configs(folder: dict, case_tools: dict, out_dir: Path, log_path: Path, python: str) -> dict:
    """Write one config file per server of the folder and return the `--mcp-config` content.

    Test data goes in the files, never in the arguments, where any process could read it.
    """
    catalogue = folder.get("tools") or {}
    unknown = sorted(set(case_tools) - set(catalogue))
    if unknown:
        raise ValueError(f"the case has data for servers the folder does not have: {', '.join(unknown)}")

    servers = {}
    for name, tools in catalogue.items():
        data = case_tools.get(name) or {}
        check_server(name, tools, data)
        config_path = Path(out_dir).absolute() / f"faketool-{name}.json"
        config = {"server": name, "tools": tools, "data": data}
        config_path.write_text(json.dumps(config), encoding="utf-8")
        servers[name] = {
            "command": str(python),
            "args": [
                "-I",
                str(SERVER),
                "--config",
                str(config_path),
                "--log",
                str(Path(log_path).absolute()),
            ],
        }
    return {"mcpServers": servers}


def check_server(server: str, tools: dict, data: dict) -> None:
    """Raise ValueError for a mistake that would otherwise silently give wrong answers."""
    for kind, name in (("server", server), *(("tool", name) for name in tools)):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError(f"{kind} name {name!r} in {server!r}: use only letters, digits, - and _")

    tables = data.get("tables", {})
    for name, tool in tools.items():
        problem = tool_problem(tool, tables)
        if problem:
            raise ValueError(f"{server}.{name}: {problem}")

    used_tables = {tool["answer"].get("table") for tool in tools.values() if "answer" in tool}
    known = {"tables": used_tables, "answers": set(tools), "errors": set(tools)}
    if set(data) - set(known):
        raise ValueError(f"{server}: unknown case data: {listed(set(data) - set(known))}")
    for kind, entries in data.items():
        unused = set(entries) - known[kind]
        if unused:
            raise ValueError(f"{server}: no tool uses these case {kind}: {listed(unused)}")


def tool_problem(tool: dict, tables: dict) -> str | None:
    """Say what is wrong with one catalogue entry, or None."""
    if set(tool) - TOOL_KEYS:
        return f"unknown keys: {listed(set(tool) - TOOL_KEYS)}"
    if not {"description", "input"} <= set(tool):
        return "needs a description and an input"
    if bool(tool.get("writes")) == ("answer" in tool):
        return "needs either `writes: true` or an answer"
    if "answer" not in tool:
        return None

    answer = tool["answer"]
    if ("table" in answer) == ("value" in answer):
        return "the answer needs either a table or a value"
    allowed = TABLE_KEYS if "table" in answer else {"value"}
    if set(answer) - allowed:
        return f"unknown answer keys: {listed(set(answer) - allowed)}"

    where, search = answer.get("where", {}), answer.get("search", {})
    arguments = {*where, *search}
    if "limit_arg" in answer:
        arguments.add(answer["limit_arg"])
    undeclared = arguments - set(tool["input"].get("properties", {}))
    if undeclared:
        return f"the input does not declare: {listed(undeclared)}"

    rows = tables.get(answer.get("table"), [])
    columns = set(where.values()).union(*search.values())
    missing = columns - {column for row in rows for column in row}
    if rows and missing:
        return f"no row of the table has these columns: {listed(missing)}"
    return None


def listed(names: set) -> str:
    return ", ".join(sorted(map(str, names)))
