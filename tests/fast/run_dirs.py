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
import zlib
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
    output: str | None = "ok"  # None: the log has no answer
    is_error: bool = False
    denied: bool = False
    inside: tuple = ()  # what a subagent did


def call(tool, /, **given):
    return Call(tool, given)


def answering(made, output):
    return dataclasses.replace(made, output=output)


def failed(made, output="Something went wrong"):
    return dataclasses.replace(made, output=output, is_error=True)


def unanswered(made):
    return dataclasses.replace(made, output=None)


def denied(made):
    message = f"Permission to use {made.tool} has been denied because Claude Code is running in don't ask mode."
    return dataclasses.replace(made, output=message, is_error=True, denied=True)


def skill(name):
    return answering(call("Skill", skill=name), f"Launching skill: {name}")


def subagent(name, *inside):
    return dataclasses.replace(call("Agent", subagent_type=name, description="Hand over", prompt="Go"), inside=inside)


# --- the run folder --------------------------------------------------------


def make_run(
    path, *calls, prompt="Please do the task.", final="Done.", before=None, work=None, cost=0.05, turns=4, tar=True,
    links=None,
):  # fmt: skip
    """`links` {name: target} are symlinks in the final workspace. The runner keeps them only in the archive."""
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
        write_tar(path / "workspace.tar", work, links or {})
    return path


def add_calls(rows, made, calls, parent, agent):
    for c in calls:
        id = f"toolu_{len(made) + 1}"
        made.append((id, c))
        rows.append(
            assistant({"type": "tool_use", "id": id, "name": c.tool, "input": c.input}, f"m-{id}", parent, agent)
        )
        add_calls(rows, made, c.inside, id, c.input.get("subagent_type"))
        if c.output is None:
            continue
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


def write_tar(path, work, links):
    """Like `tar -C work -cf workspace.tar .`: names start with `./`."""
    with tarfile.open(path, "w") as tar:
        for name, body in work.items():
            info = tarfile.TarInfo(f"./{name}")
            info.size = len(as_bytes(body))
            tar.addfile(info, io.BytesIO(as_bytes(body)))
        for name, target in links.items():
            info = tarfile.TarInfo(f"./{name}")
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)


def lose_rows(run_dir, id, *types):
    """Take the lines about one call out of the log: its "tool_use", its "tool_result" or both."""
    kept, lost = [], 0
    for line in (run_dir / "raw.jsonl").read_text().splitlines():
        blocks = (json.loads(line).get("message") or {}).get("content") or []
        if any(b["type"] in types and id in (b.get("id"), b.get("tool_use_id")) for b in blocks):
            lost += 1
        else:
            kept.append(line)
    assert lost == len(types)
    (run_dir / "raw.jsonl").write_text("\n".join(kept) + "\n")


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


def pdf_with_scan(*lines):
    """A page of text, then a page that is only a drawing, like a scan."""
    from reportlab.pdfgen import canvas

    out = io.BytesIO()
    page = canvas.Canvas(out)
    for i, line in enumerate(lines):
        page.drawString(72, 720 - 20 * i, line)
    page.showPage()
    page.rect(72, 72, 300, 500, fill=1)
    page.save()
    return out.getvalue()


def slow_pdf(pages=2000, words=5000):
    """A small file that takes minutes to read: every page shows the same long, compressed text."""
    text = zlib.compress(b"BT /F1 9 Tf 1 0 0 1 9 9 Tm (word) Tj ET\n" * words)
    kids = b" ".join(b"%d 0 R" % (5 + i) for i in range(pages))
    page = b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 99 99]/Resources<</Font<</F1 3 0 R>>>>/Contents 4 0 R>>"
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Count %d/Kids[%s]>>" % (pages, kids),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        b"<</Length %d/Filter/FlateDecode>>stream\n%s\nendstream" % (len(text), text),
        *[page] * pages,
    ]
    body, places = b"%PDF-1.4\n", []
    for number, item in enumerate(objects, 1):
        places.append(len(body))
        body += b"%d 0 obj%s endobj\n" % (number, item)
    table = b"".join(b"%010d 00000 n \n" % place for place in places)
    size = len(objects) + 1
    return body + (
        b"xref\n0 %d\n0000000000 65535 f \n%strailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF"
        % (size, table, size, len(body))
    )


def merged_workbook():
    """One merged range over the whole sheet: 17 billion cells in a file of 5 KB."""
    source, patched = zipfile.ZipFile(io.BytesIO(xlsx({"S": [["cause", "fee"]]}))), io.BytesIO()
    merge = '</sheetData><mergeCells count="1"><mergeCell ref="A1:XFD1048576"/></mergeCells>'
    with zipfile.ZipFile(patched, "w") as target:
        for name in source.namelist():
            body = source.read(name).decode()
            if name == "xl/worksheets/sheet1.xml":
                assert body.count("</sheetData>") == 1
                body = body.replace("</sheetData>", merge)
            target.writestr(name, body)
    return patched.getvalue()
