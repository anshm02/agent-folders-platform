"""Builds run folders the way the runner stores them (DESIGN.md "Data"), so that tests grade real files.

`work` is the final workspace and `before` the one the run started with. What differs lands in `after/`.
"""

import dataclasses
import hashlib
import importlib
import importlib.util
import io
import json
import tarfile
import zipfile
from pathlib import Path

import openpyxl
import pytest

WORK = "/tmp/agent-evals/r1/work"
PLUGIN = "/tmp/agent-evals/r1/plugin"
GL_AGENT = "gl-reconciler:gl-reconciler"
SKILLS = ["gl-reconciler:gl-recon", "gl-reconciler:break-trace", "dbt-model"]


def built(name):
    if importlib.util.find_spec(name) is None:
        pytest.fail(f"{name} is not built yet", pytrace=False)
    return importlib.import_module(name)


# --- tool calls ------------------------------------------------------------


@dataclasses.dataclass
class Call:
    tool: str
    input: dict
    output: str = "ok"
    is_error: bool = False
    denied: bool = False
    inside: tuple = ()  # what a subagent did


def call(tool, /, **given):
    return Call(tool, given)


def answering(made, output):
    return dataclasses.replace(made, output=output)


def failed(made, output="Something went wrong"):
    return dataclasses.replace(made, output=output, is_error=True)


def denied(made):
    message = f"Permission to use {made.tool} has been denied because Claude Code is running in don't ask mode."
    return dataclasses.replace(made, output=message, is_error=True, denied=True)


def skill(name):
    return answering(call("Skill", skill=name), f"Launching skill: {name}")


def subagent(name, *inside):
    return dataclasses.replace(call("Agent", subagent_type=name, description="Hand over", prompt="Go"), inside=inside)


# --- the run folder --------------------------------------------------------


def make_run(
    path, *calls, prompt="Please do the task.", final="Done.", before=None, work=None, cost=0.05, turns=4, tar=True
):  # fmt: skip
    before = before or {}
    work = before if work is None else work
    path = Path(path)
    (path / "after").mkdir(parents=True)

    rows = [
        {
            "type": "system", "subtype": "init", "session_id": "s1", "cwd": WORK, "model": "claude-haiku-5-5",
            "claude_code_version": "2.1.355", "tools": ["Bash", "Read", "Skill"], "mcp_servers": [],
            "skills": SKILLS, "agents": [GL_AGENT], "plugins": [],
        }
    ]  # fmt: skip
    made = []
    add_calls(rows, made, calls, parent=None, agent=None)
    rows.append(assistant({"type": "text", "text": final}, "m-final", None, None))
    rows.append(
        {
            "type": "result", "subtype": "success", "is_error": False, "result": final, "total_cost_usd": cost,
            "duration_ms": 1000, "num_turns": turns, "usage": {}, "modelUsage": {},
            "permission_denials": [
                {"tool_name": c.tool, "tool_use_id": id, "tool_input": c.input} for id, c in made if c.denied
            ],
        }
    )  # fmt: skip
    write_rows(path / "raw.jsonl", rows)
    write_rows(path / "tool_calls.jsonl", fake_tool_log(made))
    (path / "meta.json").write_text(json.dumps({"prompt": prompt, "model": "claude-haiku-5-5", "exit_code": 0}))

    (path / "before.json").write_text(json.dumps({name: sha256(as_bytes(body)) for name, body in before.items()}))
    for name, body in work.items():
        if name not in before or as_bytes(before[name]) != as_bytes(body):
            target = path / "after" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(as_bytes(body))
    if tar:
        write_tar(path / "workspace.tar", work)
    return path


def add_calls(rows, made, calls, parent, agent):
    for c in calls:
        id = f"toolu_{len(made) + 1}"
        made.append((id, c))
        rows.append(
            assistant({"type": "tool_use", "id": id, "name": c.tool, "input": c.input}, f"m-{id}", parent, agent)
        )
        add_calls(rows, made, c.inside, id, c.input.get("subagent_type"))
        block = {"type": "tool_result", "tool_use_id": id, "content": c.output, "is_error": c.is_error}
        message = {"role": "user", "content": [block]}
        rows.append({"type": "user", "message": message, "parent_tool_use_id": parent, "subagent_type": agent})


def assistant(block, id, parent, agent):
    usage = {"input_tokens": 1, "output_tokens": 1}
    message = {"id": id, "role": "assistant", "model": "claude-haiku-5-5", "content": [block], "usage": usage}
    return {"type": "assistant", "message": message, "parent_tool_use_id": parent, "subagent_type": agent}


def fake_tool_log(made):
    log = []
    for _, c in made:
        if c.tool.startswith("mcp__") and not c.denied:
            _, server, tool = c.tool.split("__", 2)
            log.append(
                {
                    "seq": len(log) + 1, "server": server, "tool": tool, "arguments": c.input, "result": c.output,
                    "writes": tool.startswith("post_"), "is_error": c.is_error, "ts": "2026-12-21T10:00:00Z",
                }
            )  # fmt: skip
    return log


def write_tar(path, work):
    """Like `tar -C work -cf workspace.tar .`: names start with `./`."""
    with tarfile.open(path, "w") as tar:
        for name, body in work.items():
            info = tarfile.TarInfo(f"./{name}")
            info.size = len(as_bytes(body))
            tar.addfile(info, io.BytesIO(as_bytes(body)))


def write_rows(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def as_bytes(body):
    return body if isinstance(body, bytes) else body.encode()


def sha256(body):
    return hashlib.sha256(body).hexdigest()


# --- office files ----------------------------------------------------------


def xlsx(sheets, computed=None):
    """A workbook from {sheet: rows}. `computed` {cell: value} is what Excel saved for formulas on the first sheet."""
    book = openpyxl.Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    plain = io.BytesIO()
    book.save(plain)
    if not computed:
        return plain.getvalue()

    # openpyxl can't save a formula together with its value, so put the value in the XML.
    source, patched = zipfile.ZipFile(plain), io.BytesIO()
    with zipfile.ZipFile(patched, "w") as target:
        for name in source.namelist():
            body = source.read(name).decode()
            if name == "xl/worksheets/sheet1.xml":
                for cell, value in computed.items():
                    start = body.index("</f>", body.index(f'<c r="{cell}"')) + len("</f>")
                    assert body[start:].startswith("<v />")
                    body = body[:start] + f"<v>{value}</v>" + body[start + len("<v />") :]
            target.writestr(name, body)
    return patched.getvalue()


def pdf(*lines):
    from reportlab.pdfgen import canvas

    out = io.BytesIO()
    page = canvas.Canvas(out)
    for i, line in enumerate(lines):
        page.drawString(72, 720 - 20 * i, line)
    page.save()
    return out.getvalue()
