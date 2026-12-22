"""Fake MCP servers: the tools a tested folder expects, answering from the test case's data."""

import json
from pathlib import Path

SERVER = Path(__file__).resolve().with_name("server.py")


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
        config_path = Path(out_dir).absolute() / f"{name}.json"
        config = {"server": name, "tools": tools, "data": case_tools.get(name) or {}}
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
