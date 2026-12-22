"""What a step shows to the grader, and what of it is the tested folder's own text."""

import re
from os.path import normpath
from pathlib import Path, PurePosixPath

from evalcore.bundle import RunBundle
from evalcore.trace import FILE_INPUTS, SKILL_BODY, Step

NUMBERED_LINE = re.compile(r" *(\d+)[\t→]")  # how the Read tool shows a line
PATH = re.compile(r"[^\s\"'`=;|&()<>]+")
# What stands before a path in a command that runs the file instead of reading it.
STARTS_PROGRAM = re.compile(
    r"(?:^|[;&|(\n]) *(?:(?:\S*/)?(?:python[\d.]*|bash|sh|zsh|node|uv|run|env|-\w+|\w+=\S*) +)*$"
)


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


class TestedFolder:
    """Knows where the folder under test was during the run."""

    def __init__(self, bundle: RunBundle):
        self.cwd = without_link(bundle.cwd or "/")
        self.roots = {f"{PurePosixPath(self.cwd).parent}/plugin"}  # where the runner puts its copy
        for step in filter(loaded_instructions, bundle.trace.steps):
            skill = Path(without_link(step.output.splitlines()[0].removeprefix(SKILL_BODY).strip()))
            self.roots.add(str(skill.parent if skill.parent.name == "skills" else skill))

    def is_read_by(self, step: Step) -> bool:
        """Running a script of the folder isn't reading: what it prints is the agent's work."""
        given = {key: value for key, value in (step.input or {}).items() if key in FILE_INPUTS}
        for key, value in given.items():
            if not isinstance(value, str):
                continue
            if key != "command" and self.holds(value):
                return True
            if key == "command" and any(
                self.holds(path[0]) and not STARTS_PROGRAM.search(value[max(0, path.start() - 200) : path.start()])
                for path in PATH.finditer(value)
            ):
                return True
        return False

    def holds(self, path: str) -> bool:
        if "/" not in path:
            return False
        full = normpath(without_link(path if path.startswith("/") else f"{self.cwd}/{path}"))
        return any(full == root or full.startswith(f"{root}/") for root in self.roots)


def without_link(path: str) -> str:
    """On macOS, /tmp and /var are links into /private."""
    return path.removeprefix("/private")
