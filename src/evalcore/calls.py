"""Finding calls in a run's trace: by tool, file and arguments, and which skills were used.

The rules about tools, skills and order build on this. It also knows when the log has gaps, because "was never
called" can only be read from a complete one.
"""

import json
import posixpath
import re
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from evalcore.bundle import CannotCheck
from evalcore.matching import glob_matches, search_all
from evalcore.trace import AGENT_TOOLS, DENIED, LOST_CALL, Step

FILE_ARGUMENTS = ("file_path", "path", "notebook_path")
FILE_TOOLS = ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit")


def find_calls(bundle, wanted: dict) -> list[Step]:
    """The calls, denied ones too, that match every given part of `wanted`: tool, file and args."""
    steps = [step for step in bundle.trace.steps if step.tool_use_id]
    if "tool" in wanted:
        steps = [s for s in steps if any(fnmatchcase(name, wanted["tool"]) for name in tool_names(s))]
    if "file" in wanted:
        cwd = bundle.cwd
        steps = [s for s in steps if any(glob_matches(wanted["file"], file) for file in files_of(s, cwd))]
    if args := wanted.get("args"):
        asked = [
            (step.i, arg, regex, text)
            for step in steps
            for arg, regex in args.items()
            for text in texts_of(step.input.get(arg))
        ]
        spans = search_all([(regex, text) for _, _, regex, text in asked])
        found = {(i, arg) for (i, arg, _, _), span in zip(asked, spans, strict=True) if span}
        steps = [step for step in steps if all((step.i, arg) in found for arg in args)]
    return steps


def tool_names(step) -> tuple[str, ...]:
    """The full name, and the name without its MCP server."""
    if step.kind == "skill":
        return ("Skill",)
    if step.kind == "agent":
        return AGENT_TOOLS
    return (step.name, step.name.split("__", 2)[-1])


def texts_of(value) -> list[str]:
    """An argument as text. Each item of a list stands alone."""
    if value is None:
        return []
    if isinstance(value, list):
        return [text for item in value for text in texts_of(item)]
    return [value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)]


def files_of(step, cwd) -> list[str]:
    """The files a call names, relative to the workspace. Files outside it are left out."""
    if not cwd:
        return []
    root = real_path(cwd, "/") + "/"
    paths = [real_path(step.input[key], cwd) for key in FILE_ARGUMENTS if isinstance(step.input.get(key), str)]
    return [path.removeprefix(root) for path in paths if path.startswith(root)]


def real_path(path: str, cwd: str) -> str:
    """Absolute, without `..`. On a Mac, /tmp and /var are links into /private."""
    return re.sub(r"^/private(?=/(tmp|var)/)", "", posixpath.normpath(posixpath.join(cwd, path)))


def was_denied(step, bundle) -> bool:
    if not step.is_error:
        return False
    names = tool_names(step)
    return bool(DENIED.match(step.output or "")) or any(
        denial["tool"] in names and denial["input"] == step.input for denial in bundle.trace.denials
    )


def took_effect(step, bundle) -> bool:
    """A command that failed did run, but a failed Read or Edit never touched its file."""
    return not was_denied(step, bundle) and not (step.is_error and step.name in FILE_TOOLS)


def require_whole_log(bundle):
    """That something did not happen can only be read from a complete log."""
    if all(step.kind == "prompt" for step in bundle.trace.steps):
        raise CannotCheck("The run's log has no steps, so this can't be checked.")
    if bundle.trace.skipped_lines:
        raise CannotCheck(f"The run's log has unreadable lines ({bundle.trace.skipped_lines}), which may hide a call.")
    seen = Counter(step.name for step in bundle.trace.steps if step.kind == "tool")
    answered = Counter(f"mcp__{call['server']}__{call['tool']}" for call in bundle.tool_calls)
    if LOST_CALL in seen or answered - seen:
        raise CannotCheck("The run's log has gaps: at least one tool call is missing from it.")


# --- Skills


def skill_uses(bundle) -> list[tuple[str, dict]]:
    """Skills and agents that were started, and skills whose files were read, with the evidence."""
    uses = []
    cwd = bundle.cwd
    for step in bundle.trace.steps:
        if step.is_error or (step.tool_use_id and step.output is None):
            continue
        if step.kind in ("skill", "agent") and step.name:
            uses.append((step.name, {"quote": step.name, "where": where(step)}))
        elif step.name == "Read" and cwd and (skill := skill_of_file(bundle, cwd, step.input.get("file_path"))):
            uses.append((skill, {"quote": step.input["file_path"], "where": where(step)}))
    return uses


def skill_of_file(bundle, cwd, path) -> str | None:
    """The skill a file belongs to. The runner puts the tested folder in plugin/<name>, next to the workspace."""
    if not isinstance(path, str):
        return None
    parts = PurePosixPath(real_path(path, cwd)).parts
    root = PurePosixPath(real_path("../plugin", cwd)).parts
    if parts[: len(root)] != root:
        return None
    match parts[len(root) :]:
        case (plugin, "skills", skill, _, *_):
            return f"{plugin}:{skill}"
        case (skill, "SKILL.md"):
            return skill
        case (skill, _, *_) if any(same_name(skill, loaded) for loaded in bundle.trace.loaded.get("skills", [])):
            return skill
    return None


def same_name(asked: str, used: str) -> bool:
    """Names match with or without the plugin prefix."""
    if ":" in asked and ":" in used:
        return asked == used
    return asked.split(":")[-1] == used.split(":")[-1]


def where(step) -> str:
    return f"step {step.i}: {tool_names(step)[0] if step.tool_use_id else step.kind}"
