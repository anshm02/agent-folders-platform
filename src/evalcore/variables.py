"""The environment variables that a folder's setup may give to a run."""

import re

from evalcore import claude_cli

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SET_BY_THE_RUN = set(claude_cli.child_env("tmp", "zdot", [], None))
# These change how claude, its programs or its connection work.
STEERING = re.compile(r"(CLAUDE|ANTHROPIC|NODE_|BUN_|DYLD_|LD_|GIT_|SSL_).*|BASH_ENV|ENV|RIPGREP_CONFIG_PATH|.*_PROXY")


def check(env: dict) -> None:
    """Raise ValueError for the first variable that a run can't have.

    Setups are checked when they are added, and again before each run, because a stored one may be older than this.
    """
    for name, value in env.items():
        if problem := _problem(name, value):
            raise ValueError(f"'env', {name!r}: {problem}")


def _problem(name, value) -> str | None:
    if not isinstance(name, str) or not NAME.fullmatch(name):
        return "a name has only the letters A to Z, digits and _, and no digit first."
    known = name.upper()  # some programs ignore letter case
    if known in SET_BY_THE_RUN:
        return "every run sets this itself."
    if STEERING.fullmatch(known) or claude_cli.CREDENTIAL.fullmatch(known):
        return "this could change the login, the connection or the programs of a run."
    if type(value) not in (str, int, float):
        return "must be text or a number. Put true and false in quotes."
    if "\0" in str(value):
        return "the value has a null character in it."
    return None
