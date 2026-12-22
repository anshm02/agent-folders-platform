"""Stand-ins for programs, such as `claude`, that a test makes up.

macOS scans every new executable on its first run: 1.5 s or more each, and many seconds on a busy
machine. So a stand-in is a symlink to one committed launcher, with its code in a plain file beside
the link. `conftest.py` fails a test that starts an executable it made itself.
"""

import os
import shlex
import sys
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
FAKE_CLAUDE = FIXTURES / "fake_claude.py"
LAUNCHER = FIXTURES / "launcher"


def shell_program(path: Path, code: str) -> Path:
    """A program at `path` that runs this /bin/sh code. The code finds its own folder with ${0%/*}."""
    path.parent.mkdir(parents=True, exist_ok=True)
    Path(f"{path}.sh").write_text(code)
    path.symlink_to(LAUNCHER)
    return path


def python_program(path: Path, code: str) -> Path:
    """A program at `path` that runs this code with the tests' own Python."""
    source = Path(f"{path}.py")
    shell_program(path, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(source))} "$@"\n')
    source.write_text(code)
    return path


def fake_claude(folder: Path) -> Path:
    """`folder/claude`: the fake one, with its rules in script.json and its log in calls.jsonl, both in `folder`.

    For code that gives its child a clean environment, so FAKE_CLAUDE_* can't be passed in.
    """
    return shell_program(folder / "claude", f"""
export FAKE_CLAUDE_LOG="${{0%/*}}/calls.jsonl"
if [ -f "${{0%/*}}/script.json" ]; then export FAKE_CLAUDE_SCRIPT="${{0%/*}}/script.json"; fi
exec {shlex.quote(sys.executable)} {shlex.quote(str(FAKE_CLAUDE))} "$@"
""")  # fmt: skip


def real_program(program, cwd) -> Path | None:
    """The file that starting `program` runs, after following links. None if it's looked up on the PATH."""
    program = os.fsdecode(program)
    path = os.path.realpath(os.path.join(os.fsdecode(cwd or os.getcwd()), program))
    return Path(path) if "/" in program and os.path.isfile(path) else None
