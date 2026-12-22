"""Adds the hook to a Claude Code settings file and takes it out again. Everything else in the file stays."""

import json
import os
import re
import shlex
import stat
from collections.abc import Callable
from pathlib import Path

from evalcore.handrun import write_atomic

HOOK = Path(__file__).absolute().with_name("hook.py")
EVENTS = ("Stop", "SubagentStop", "SessionEnd")
TIMEOUT_S = 30
ALWAYS_SUCCEED = " 2>/dev/null || true"  # also without the script: exit code 2 would keep Claude from stopping
ATTEMPTS = 5


def install(settings_path: str | Path, data_dir: str | Path) -> None:
    path = Path(settings_path)

    def change(text: str | None, settings: dict) -> str | None:
        before = json.dumps(settings)
        if text is not None and not _ours(settings):
            write_atomic(_backup(path), text.encode(), _mode(path))
        _add(settings, _command(data_dir))
        return _format(settings, text) if json.dumps(settings) != before else None

    _edit(path, change)


def uninstall(settings_path: str | Path) -> None:
    path = Path(settings_path)

    def change(text: str | None, settings: dict) -> str | None:
        hooks = _ours(settings)
        if not hooks:
            return None
        original = _original(path, settings, hooks[0][1]["command"])
        if original is not None:
            return original
        _remove(settings)
        return _format(settings, text)

    _edit(path, change)


def status(settings_path: str | Path, data_dir: str | Path) -> str:
    _, settings = _read(Path(settings_path))
    hooks = _ours(settings)
    if not hooks:
        return "not installed"
    missing = [event for event in EVENTS if event not in {event for event, _ in hooks}]
    if missing:
        return f"installed only in part: {', '.join(missing)} {'is' if len(missing) == 1 else 'are'} missing"
    for _, hook in hooks:
        script, data = _parts(hook)
        if not os.path.isfile(script):
            return f"installed, but the hook file is missing: {script}"
        if data != os.path.abspath(data_dir):
            return f"installed for another data folder: {data}"
    return "installed"


def write_settings(out: str | Path, data_dir: str | Path) -> None:
    """A file with only our hooks, for `claude --settings`. Refuses to touch a file with anything else in it."""
    _, settings = _read(Path(out))
    _remove(settings)
    if settings:
        raise ValueError(f"{out} has other settings in it. Choose a new file.")
    install(out, data_dir)


# --- our hooks -------------------------------------------------------------


def _command(data_dir: str | Path) -> str:
    return shlex.join(["/usr/bin/python3", "-I", str(HOOK), "--data", os.path.abspath(data_dir)]) + ALWAYS_SUCCEED


def _parts(hook: dict) -> tuple[str, str] | None:
    """The script and data folder of one of our hooks, also from another copy of evalcore. None for other hooks."""
    try:
        words = shlex.split(str(hook.get("command")))
    except ValueError:
        return None
    if len(words) >= 5 and words[2].endswith("/evalcore/handrun/hook.py") and words[3] == "--data":
        return words[2], words[4]
    return None


def _ours(settings: dict) -> list[tuple[str, dict]]:
    """(event, hook) for each of our hooks."""
    return [
        (event, hook)
        for event, groups in settings.get("hooks", {}).items()
        for group in groups
        for hook in group["hooks"]
        if _parts(hook)
    ]


def _add(settings: dict, command: str) -> None:
    wanted = {"type": "command", "command": command, "timeout": TIMEOUT_S}
    present = _ours(settings)
    for _, hook in present:
        hook.update(wanted)
    for event in EVENTS:
        if event not in {event for event, _ in present}:
            settings.setdefault("hooks", {}).setdefault(event, []).append({"hooks": [dict(wanted)]})


def _remove(settings: dict) -> None:
    """Take out our hooks, and the groups, events and `hooks` that are empty without them."""
    for event in {event for event, _ in _ours(settings)}:
        groups = settings["hooks"][event]
        for group in [group for group in groups if any(_parts(hook) for hook in group["hooks"])]:
            group["hooks"] = [hook for hook in group["hooks"] if not _parts(hook)]
            if not group["hooks"]:
                groups.remove(group)
        if not groups:
            del settings["hooks"][event]
        if not settings["hooks"]:
            del settings["hooks"]


# --- the file --------------------------------------------------------------


def _edit(path: Path, change: Callable[[str | None, dict], str | None]) -> None:
    """Replace the file's text by what `change` makes of it, or leave it if that is None.

    Claude Code or an editor may save the file at the same moment. Then it starts over with the new contents.
    """
    for _ in range(ATTEMPTS):
        text, settings = _read(path)
        new = change(text, settings)
        if new is None:
            return
        seen = None if text is None else text.encode()
        target = Path(os.path.realpath(path))
        if write_atomic(target, new.encode(), _mode(path), lambda seen=seen: _contents(path) == seen):
            return
    raise ValueError(f"{path} was left as it is, because something else keeps changing it. Try again later.")


def _contents(path: Path) -> bytes | None:
    return path.read_bytes() if path.exists() else None


def _read(path: Path) -> tuple[str | None, dict]:
    """The file's text, or None if there is no file, and its settings."""
    try:
        text = path.read_bytes().decode()
        settings = json.loads(text)
    except FileNotFoundError:
        return None, {}
    except ValueError as error:
        raise ValueError(f"{path} was left as it is, because it isn't valid JSON: {error}") from error
    if not _has_expected_shape(settings):
        raise ValueError(f"{path} was left as it is, because its hooks aren't in the form that Claude Code uses")
    return text, settings


def _has_expected_shape(settings: object) -> bool:
    """`hooks` maps each event to a list of groups, and each group has a list of hooks."""
    hooks = settings.get("hooks", {}) if isinstance(settings, dict) else None
    return isinstance(hooks, dict) and all(
        isinstance(groups, list)
        and all(
            isinstance(group, dict)
            and isinstance(group.get("hooks"), list)
            and all(isinstance(hook, dict) for hook in group["hooks"])
            for group in groups
        )
        for groups in hooks.values()
    )


def _format(settings: dict, like: str | None) -> str:
    """JSON with the indentation, line ends and last line of the text it replaces."""
    like = like or "{}\n"
    indent = re.search(r"\n([ \t]+)\S", like)
    text = json.dumps(settings, indent=indent[1] if indent else 2, ensure_ascii=False)
    text += like[len(like.rstrip()) :].replace("\r\n", "\n")
    return text.replace("\n", "\r\n") if "\r\n" in like else text


def _original(path: Path, settings: dict, command: str) -> str | None:
    """The text from before the install, if nothing else was changed since."""
    try:
        text, original = _read(_backup(path))
    except ValueError:
        return None
    if text is None:
        return None
    _add(original, command)
    return text if json.dumps(original) == json.dumps(settings) else None


def _backup(path: Path) -> Path:
    """Next to the settings file, also if that is a link: its target may be in a repository, and settings can
    hold tokens."""
    return path.with_name(path.name + ".evalcore-backup")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
