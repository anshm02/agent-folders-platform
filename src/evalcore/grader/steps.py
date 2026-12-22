"""What a step shows to the grader, and what of it is the tested folder's own text."""

import re
from os.path import normpath
from pathlib import Path, PurePosixPath

from evalcore.bundle import RunBundle
from evalcore.trace import FILE_INPUTS, SKILL_BODY, Step

NUMBERED_LINE = re.compile(r" *(\d+)[\t→]")  # how the Read tool shows a line
PATH = re.compile(r"[^\s\"'`=;|&()<>]+")
RUNS_SCRIPT = re.compile(
    r"""(?:^|[;&|(\n])\ *+                                                      # where a command starts
    (?:(?:\w+=\S*|env|time|nice|timeout|-\S+|[\d.]+[smh]?)\ ++)*+              # LANG=C timeout -k 5 60
    (?:(?:\S*/)?(?:python[\d.]*|uv|bash|sh|zsh|node|ruby|perl)\ ++             # python3, uv run python
       (?:(?!-c\ |-\ )[^\s;&|<>]++\ ++)*?)?                                     # its options, but no code of its own
    ["']?(?P<script>[^\s;&|<>()"']+\.(?:py|sh|bash|js|mjs|ts|rb|pl))(?![\w.])  # scripts/check.py
    """,
    re.VERBOSE,
)
PICTURE = re.compile(r"^\[(?:image|document)(?:: [^\]\n]*)?\]$", re.MULTILINE)  # how the trace shows one


def loaded_instructions(step: Step) -> bool:
    """The folder's own words say what the agent should do, not what it did. They also show which version ran."""
    return step.kind == "skill" and (step.output or "").startswith(SKILL_BODY)


def result_of(step: Step) -> str:
    """The result without the line numbers that the Read tool adds."""
    if step.name != "Read" or step.is_error:
        return step.output
    first = NUMBERED_LINE.match(step.output)
    if not first:
        return step.output
    lines, number = [], int(first[1])
    for line in step.output.split("\n"):
        numbered = NUMBERED_LINE.match(line)
        if numbered and int(numbered[1]) == number:
            line, number = line[numbered.end() :], number + 1
        lines.append(line)
    return "\n".join(lines)


def has_picture(step: Step) -> bool:
    return PICTURE.search(step.output or "") is not None


class TestedFolder:
    """Knows where the folder under test was during the run."""

    def __init__(self, bundle: RunBundle):
        self.cwd = without_link(bundle.cwd or "/")
        self.roots = {f"{PurePosixPath(self.cwd).parent}/plugin"}  # where the runner puts its copy
        for step in filter(loaded_instructions, bundle.trace.steps):
            skill = Path(without_link(step.output.splitlines()[0].removeprefix(SKILL_BODY).strip()))
            self.roots.add(str(skill.parent if skill.parent.name == "skills" else skill))

    def is_read_by(self, step: Step) -> bool:
        """What a script prints is the agent's work, even if the script or its input is in the folder."""
        given = {
            key: value for key, value in (step.input or {}).items() if key in FILE_INPUTS and isinstance(value, str)
        }
        command = given.pop("command", "")
        if any(self.holds(path) for path in given.values()):
            return True
        return any(self.holds(path[0]) for path in PATH.finditer(command)) and not RUNS_SCRIPT.search(command)

    def holds(self, path: str) -> bool:
        if "/" not in path:
            return False
        full = normpath(without_link(path if path.startswith("/") else f"{self.cwd}/{path}"))
        return any(full == root or full.startswith(f"{root}/") for root in self.roots)


def without_link(path: str) -> str:
    """On macOS, /tmp and /var are links into /private."""
    return path.removeprefix("/private")
