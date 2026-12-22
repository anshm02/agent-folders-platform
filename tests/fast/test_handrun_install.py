"""Adding the hook to a Claude Code settings file and taking it out again."""

import importlib.util
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from handrun_kit import (  # noqa: F401 (fixtures)
    EVENTS,
    SEALED,
    at_most,
    away_from_real_claude,
    checkout,
    child_env,
    cli,
    hand,
    tree,
)  # fmt: skip
from sample_folder import load, write

OTHERS = {
    "$schema": "https://json.schemastore.org/claude-code-settings.json",
    "model": "opus",
    "someKeyWeDoNotKnow": {"b": [], "a": {}, "é": "naïve ☃"},
    "hooks": {
        "Stop": [{"hooks": [{"type": "command", "command": "~/bin/notify --app evalcore handrun"}]}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "~/bin/check", "timeout": 5}]}],
    },
    "permissions": {"allow": ["Bash(ls:*)"]},
}


def text_of(settings, indent=2, end="\n"):
    return json.dumps(settings, indent=indent, ensure_ascii=False) + end


@pytest.fixture
def hook(tmp_path):
    return checkout(tmp_path / "checkout") / "evalcore" / "handrun" / "hook.py"


@pytest.fixture
def install(hook):
    """The module from a copy of the package, as if that were the checkout."""
    load("evalcore.handrun.install")
    spec = importlib.util.spec_from_file_location("install_in_checkout", hook.with_name("install.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def settings(tmp_path):
    (tmp_path / "home" / ".claude").mkdir()
    return tmp_path / "home" / ".claude" / "settings.json"


@pytest.fixture
def data(tmp_path):
    return tmp_path / "data"


def ours(settings):
    """(event, hook) for each of our hooks in a settings file."""
    return [
        (event, hook)
        for event, groups in json.loads(settings.read_text()).get("hooks", {}).items()
        for group in groups
        for hook in group["hooks"]
        if "hook.py" in hook["command"]
    ]


# --- install ---------------------------------------------------------------


def test_install_adds_one_hook_for_each_event(install, hook, settings, data):
    settings.write_text(text_of(OTHERS))

    install.install(settings, data)

    hooks = ours(settings)
    assert sorted(event for event, _ in hooks) == sorted(EVENTS)
    for _, added in hooks:
        assert (added["type"], added["timeout"]) == ("command", 30)
        words = ["/usr/bin/python3", "-I", str(hook), "--data", str(data), "2>/dev/null", "||", "true"]
        assert shlex.split(added["command"]) == words


@pytest.mark.parametrize("end", ["\n", ""])
@pytest.mark.parametrize("indent", [2, 4, "\t"])
def test_install_keeps_everything_else_as_it_was(install, settings, data, indent, end):
    settings.write_text(text_of(OTHERS, indent, end))

    install.install(settings, data)

    text = settings.read_text()
    after = json.loads(text)
    assert text == text_of(after, indent, end)  # the same layout, with é as é
    assert list(after) == list(OTHERS)
    assert list(after["hooks"])[:2] == ["Stop", "PreToolUse"]
    assert after["hooks"]["Stop"][0] == OTHERS["hooks"]["Stop"][0]
    assert after["hooks"]["PreToolUse"] == OTHERS["hooks"]["PreToolUse"]
    assert {k: v for k, v in after.items() if k != "hooks"} == {k: v for k, v in OTHERS.items() if k != "hooks"}


def test_installing_twice_is_the_same_as_once(install, settings, data):
    settings.write_text(text_of(OTHERS))
    install.install(settings, data)
    once = tree(settings.parent)

    install.install(settings, data)

    assert tree(settings.parent) == once


def test_installing_for_another_data_folder_moves_the_hooks(install, settings, data, tmp_path):
    install.install(settings, data)
    install.install(settings, tmp_path / "other-place")

    assert len(ours(settings)) == 3
    assert all("other-place" in hook["command"] and str(data) not in hook["command"] for _, hook in ours(settings))


def test_the_original_is_backed_up_once(install, settings, data, tmp_path):
    settings.write_text(text_of(OTHERS))
    settings.chmod(0o600)  # settings can hold tokens
    backup = settings.with_name("settings.json.evalcore-backup")

    install.install(settings, data)
    assert backup.read_text() == text_of(OTHERS)
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600

    install.install(settings, tmp_path / "other-place")
    assert backup.read_text() == text_of(OTHERS)


# --- uninstall -------------------------------------------------------------

LAYOUTS = {
    "usual": text_of(OTHERS),
    "no newline at the end": text_of(OTHERS, end=""),
    "two newlines at the end": text_of(OTHERS, end="\n\n"),
    "tabs": text_of(OTHERS, "\t"),
    "one line": json.dumps(OTHERS),
    "Windows lines": text_of(OTHERS).replace("\n", "\r\n"),
    "written by hand": '{ "model":"opus",\n\n     "env" : {"A": "\\u00e9", "B":1.50e3, "C": 1.0},   "hooks": {}\n}  \n',
    "empty list of hooks": text_of({"hooks": {"Stop": [], "SessionEnd": []}, "model": "opus"}),
    "empty": "{}",
    "empty with a newline": "{\n}\n",
}


@pytest.mark.parametrize("original", LAYOUTS.values(), ids=LAYOUTS)
def test_install_then_uninstall_gives_back_the_same_bytes(install, settings, data, original):
    settings.write_bytes(original.encode())

    install.install(settings, data)
    assert len(ours(settings)) == 3
    install.install(settings, data)
    install.uninstall(settings)
    assert settings.read_bytes() == original.encode()

    install.uninstall(settings)
    assert settings.read_bytes() == original.encode()


def test_a_second_round_does_not_bring_back_an_older_file(install, settings, data):
    settings.write_text('{"model":  "opus"}')
    install.install(settings, data)
    install.uninstall(settings)
    settings.write_text('{"model":  "sonnet"}')
    install.install(settings, data)
    install.uninstall(settings)

    assert settings.read_text() == '{"model":  "sonnet"}'


def test_a_file_that_was_not_there(install, tmp_path, data):
    settings = tmp_path / "home" / ".claude" / "settings.json"  # the folder is missing too

    install.install(settings, data)
    assert len(ours(settings)) == 3
    install.uninstall(settings)

    assert not settings.exists() or json.loads(settings.read_text()) == {}


def test_uninstall_without_install_changes_nothing(install, settings):
    install.uninstall(settings)
    assert tree(settings.parent) == {}

    settings.write_text(text_of(OTHERS))
    install.uninstall(settings)
    assert settings.read_text() == text_of(OTHERS)


@pytest.mark.parametrize("end", ["\n", ""])
@pytest.mark.parametrize("indent", [2, 4, "\t"])
@pytest.mark.parametrize("hooks", [True, False])
def test_edits_made_in_between_are_kept(install, settings, data, indent, end, hooks):
    original = text_of(OTHERS if hooks else {k: v for k, v in OTHERS.items() if k != "hooks"}, indent, end)
    settings.write_text(original)
    install.install(settings, data)
    settings.write_text(settings.read_text().replace('"opus"', '"sonnet"').replace("Bash(ls:*)", "Bash(cat:*)"))

    install.uninstall(settings)

    assert settings.read_text() == original.replace('"opus"', '"sonnet"').replace("Bash(ls:*)", "Bash(cat:*)")


def test_hooks_that_the_user_added_or_removed_in_between_stay_that_way(install, settings, data):
    mine = {"type": "command", "command": "~/bin/mine"}
    settings.write_text(text_of(OTHERS))
    install.install(settings, data)
    edited = json.loads(settings.read_text())
    edited["hooks"]["Stop"] = [g for g in edited["hooks"]["Stop"] if "notify" not in str(g)]  # removed
    edited["hooks"]["Stop"][-1]["hooks"].append(mine)  # in the same group as ours
    edited["hooks"]["SessionEnd"].insert(0, {"hooks": [mine]})
    settings.write_text(text_of(edited))

    install.uninstall(settings)

    assert json.loads(settings.read_text())["hooks"] == {
        "Stop": [{"hooks": [mine]}],
        "PreToolUse": OTHERS["hooks"]["PreToolUse"],
        "SessionEnd": [{"hooks": [mine]}],
    }


# --- files that must not be damaged ----------------------------------------


@pytest.mark.parametrize("command", ["install", "uninstall"])
@pytest.mark.parametrize(
    "content",
    ['{"model": "opus",}', "// mine\n{}", "[]", '"x"', '{"hooks": []}', '{"hooks": {"Stop": {}}}',
     '{"hooks": {"Stop": ["x"]}}', '{"hooks": {"Stop": [{"hooks": "x"}]}}', b'{"model": "\xff"}'],
)  # fmt: skip
def test_a_file_it_does_not_understand_is_refused_untouched(hand, install, settings, data, content, command):
    settings.write_bytes(content if isinstance(content, bytes) else content.encode())
    before = tree(settings.parent)

    with pytest.raises(ValueError, match=re.escape(str(settings))):
        install.install(settings, data) if command == "install" else install.uninstall(settings)
    done = cli(hand.home, "handrun", command, "--settings", settings, env={"EVALCORE_DATA": str(data)})

    assert tree(settings.parent) == before
    assert done.returncode not in (0, None)
    assert str(settings) in done.stderr and "Traceback" not in done.stderr


def test_a_linked_settings_file_is_written_through(install, settings, data, tmp_path):
    target = write(tmp_path / "dotfiles" / "claude.json", text_of(OTHERS))
    settings.symlink_to(target)

    install.install(settings, data)
    assert settings.is_symlink() and len(ours(target)) == 3
    install.uninstall(settings)

    assert settings.is_symlink() and target.read_text() == text_of(OTHERS)


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o644])
def test_permissions_are_kept(install, settings, data, mode):
    settings.write_text(text_of(OTHERS))
    settings.chmod(mode)

    install.install(settings, data)
    assert stat.S_IMODE(settings.stat().st_mode) == mode
    install.uninstall(settings)
    assert stat.S_IMODE(settings.stat().st_mode) == mode


def test_a_full_disk_leaves_the_settings_whole(install, settings, data):
    settings.write_text(text_of(OTHERS))
    code = "import sys; from evalcore.handrun.install import install; install(sys.argv[1], sys.argv[2])"
    room = settings.stat().st_size + 20  # enough for the backup, not for the hooks

    done = subprocess.run(
        [*SEALED, sys.executable, "-c", code, str(settings), str(data)], capture_output=True, text=True,
        env=child_env(settings.parent.parent), preexec_fn=at_most(room), timeout=60,
    )  # fmt: skip

    assert done.returncode != 0 and "File too large" in done.stderr
    assert settings.read_text() == text_of(OTHERS)
    assert {p.name for p in settings.parent.iterdir()} <= {"settings.json", "settings.json.evalcore-backup"}


# --- edits by someone else at the same moment ------------------------------

on_write_beside = None  # (folder, function): called once a file is opened for writing in that folder


def watch_writes(event, args):
    global on_write_beside
    if event != "open" or not on_write_beside or not isinstance(args[0], str):
        return
    folder, act = on_write_beside
    if os.path.dirname(args[0]) == str(folder) and args[2] & (os.O_WRONLY | os.O_RDWR):
        on_write_beside = None
        act()


sys.addaudithook(watch_writes)


@pytest.fixture
def edit_during_write(settings):
    """`start(times, text)`: someone saves this text with another model while the new version is being written."""
    made = []

    def start(times, text=None):
        global on_write_beside
        text = text or text_of(OTHERS)

        def act():
            if len(made) >= times:
                return
            made.append(f"op{len(made):02}")  # as long as before, so the size doesn't show it
            settings.write_text(text.replace('"opus"', f'"{made[-1]}"'))
            start(times, text)

        on_write_beside = (settings.parent, act)
        return made

    yield start
    globals()["on_write_beside"] = None


@pytest.mark.parametrize("before", [text_of(OTHERS), None], ids=["changed", "created"])
def test_install_starts_over_when_the_file_changed_meanwhile(install, settings, data, edit_during_write, before):
    if before:
        settings.write_text(before)
    edit_during_write(1)

    install.install(settings, data)

    assert json.loads(settings.read_text())["model"] == "op00"
    assert len(ours(settings)) == 3
    install.uninstall(settings)
    assert settings.read_text() == text_of({**OTHERS, "model": "op00"})


def test_uninstall_starts_over_when_the_file_changed_meanwhile(install, settings, data, edit_during_write):
    settings.write_text(text_of(OTHERS))
    install.install(settings, data)
    made = edit_during_write(1, settings.read_text())

    install.uninstall(settings)

    assert made == ["op00"]
    assert settings.read_text() == text_of({**OTHERS, "model": "op00"})


def test_install_gives_up_when_the_file_keeps_changing(install, settings, data, edit_during_write):
    settings.write_text(text_of(OTHERS))
    made = edit_during_write(1000)

    with pytest.raises(ValueError, match=re.escape(str(settings))):
        install.install(settings, data)

    assert 2 <= len(made) < 100  # it tried again, but not forever
    assert settings.read_text() == text_of({**OTHERS, "model": made[-1]})
    assert {p.name for p in settings.parent.iterdir()} <= {"settings.json", "settings.json.evalcore-backup"}


# --- the installed command works -------------------------------------------


def fire_installed(hand, settings, data, sealed=SEALED):
    """Run the Stop hook as Claude Code does: its command line, in a shell."""
    session = hand.used().save()
    [command] = [hook["command"] for event, hook in ours(settings) if event == "Stop"]
    done = subprocess.run(
        [*sealed, "/bin/sh", "-c", command], input=json.dumps(hand.event_of(session)), capture_output=True, text=True,
        env=child_env(hand.home), cwd=hand.project, timeout=30,
    )  # fmt: skip
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    return (Path(data) / "inbox" / session.id / "raw.jsonl").is_file()


def without_hook_file(hand, hook):
    hook.unlink()


def without_repository(hand, hook):
    shutil.rmtree(hook.parents[2])


def without_data_folder(hand, hook):
    shutil.rmtree(hand.data)


def without_python(hand, hook):
    sandbox, option, profile = SEALED
    return [sandbox, option, profile + '(deny process-exec* file-read* (literal "/usr/bin/python3"))']


@pytest.mark.parametrize("gone", [without_hook_file, without_repository, without_data_folder, without_python])
def test_what_is_left_of_an_installed_hook_never_disturbs_a_session(hand, install, hook, settings, gone):
    """Claude Code takes exit code 2 as "don't stop", and that is what Python gives for a missing script."""
    install.install(settings, hand.data)
    sealed = gone(hand, hook) or SEALED

    assert not fire_installed(hand, settings, hand.data, sealed)  # which checks the exit code and the silence


AWKWARD = "it's \"my\" $HOME `x` \\ data"


def test_a_data_folder_with_spaces_and_quotes(hand, settings):
    data = hand.tmp / AWKWARD
    shutil.copytree(hand.data, data)

    done = cli(hand.home, "handrun", "install", "--settings", settings, env={"EVALCORE_DATA": str(data)})

    assert done.returncode == 0, done.stderr
    assert fire_installed(hand, settings, data)


def test_a_repository_with_spaces_and_quotes(hand, hook, settings):
    repo = hand.tmp / AWKWARD
    checkout(repo)
    env = {"EVALCORE_DATA": str(hand.data)}

    assert cli(hand.home, "handrun", "install", "--settings", settings, env=env, path=repo).returncode == 0
    assert str(hook) not in settings.read_text()
    assert fire_installed(hand, settings, hand.data)

    # Then the repository moves away. The hooks it left can still be seen and removed.
    shutil.rmtree(repo)
    assert "hook file is missing" in cli(hand.home, "handrun", "status", "--settings", settings, env=env).stdout
    assert cli(hand.home, "handrun", "uninstall", "--settings", settings, env=env).returncode == 0
    assert json.loads(settings.read_text()) == {}


def test_a_checkout_that_is_a_worktree_is_refused(hand, settings):
    """It is removed after the merge, and the hook with it."""
    settings.write_text(text_of(OTHERS))
    before = tree(settings.parent)
    worktree = checkout(hand.tmp / "repo" / ".worktrees" / "handrun" / "src")
    env = {"EVALCORE_DATA": str(hand.data)}

    done = cli(hand.home, "handrun", "install", "--settings", settings, env=env, path=worktree)

    assert done.returncode != 0
    assert ".worktrees" in done.stderr and "Traceback" not in done.stderr
    assert tree(settings.parent) == before


# --- the commands ----------------------------------------------------------


def test_the_default_is_the_settings_file_in_the_home_folder(hand):
    settings = hand.home / ".claude" / "settings.json"
    env = {"EVALCORE_DATA": str(hand.data)}

    installed = cli(hand.home, "handrun", "install", env=env)
    assert installed.returncode == 0, installed.stderr
    assert str(settings) in installed.stdout  # says which file it changed
    assert len(ours(settings)) == 3
    assert cli(hand.home, "handrun", "status", env=env).stdout.strip() == "installed"

    assert cli(hand.home, "handrun", "uninstall", env=env).returncode == 0
    assert cli(hand.home, "handrun", "status", env=env).stdout.strip() == "not installed"


def test_a_relative_data_folder_is_stored_in_full(hand, settings):
    done = cli(hand.home, "handrun", "install", "--settings", settings, env={"EVALCORE_DATA": "data"}, cwd=hand.tmp)

    assert done.returncode == 0, done.stderr
    assert fire_installed(hand, settings, hand.data)  # which runs in another folder


def test_install_tells_the_hook_about_folders_that_are_already_registered(hand, settings):
    (hand.data / "registry.json").unlink()  # registered before this feature existed

    done = cli(hand.home, "handrun", "install", "--settings", settings, env={"EVALCORE_DATA": str(hand.data)})

    assert done.returncode == 0, done.stderr
    assert fire_installed(hand, settings, hand.data)


def status(install, settings, data):
    before = tree(settings.parent)
    said = install.status(settings, data)
    assert tree(settings.parent) == before
    return said


def test_status(install, hook, settings, data, tmp_path):
    assert status(install, settings, data) == "not installed"
    settings.write_text(text_of(OTHERS))
    assert status(install, settings, data) == "not installed"

    install.install(settings, data)
    assert status(install, settings, data) == "installed"
    assert status(install, settings, tmp_path / "b") == f"installed for another data folder: {data}"

    settings.write_text(settings.read_text().replace(str(hook), "/moved/evalcore/handrun/hook.py"))
    assert status(install, settings, data) == (
        "installed, but the hook file is missing: /moved/evalcore/handrun/hook.py"
    )
    install.install(settings, data)  # repairs it
    assert status(install, settings, data) == "installed" and len(ours(settings)) == 3


def test_status_when_one_of_the_hooks_was_removed(install, settings, data):
    install.install(settings, data)
    edited = json.loads(settings.read_text())
    del edited["hooks"]["SessionEnd"]
    settings.write_text(text_of(edited))

    assert status(install, settings, data) == "installed only in part: SessionEnd is missing"
    install.install(settings, data)
    assert status(install, settings, data) == "installed" and len(ours(settings)) == 3


def test_a_stand_alone_settings_file_has_only_our_hooks(hand, install, settings):
    out = hand.tmp / "session settings.json"
    env = {"EVALCORE_DATA": str(hand.data)}

    for _ in range(2):  # again is fine
        done = cli(hand.home, "handrun", "settings", "--out", out, env=env)
        assert done.returncode == 0, done.stderr

    install.install(settings, hand.data)
    assert json.loads(out.read_text()) == json.loads(settings.read_text())
    assert list(json.loads(out.read_text())) == ["hooks"]
    assert fire_installed(hand, out, hand.data)


def test_a_stand_alone_file_never_replaces_someone_elses(hand, settings):
    settings.write_text(text_of(OTHERS))

    done = cli(hand.home, "handrun", "settings", "--out", settings, env={"EVALCORE_DATA": str(hand.data)})

    assert done.returncode != 0 and str(settings) in done.stderr and "Traceback" not in done.stderr
    assert settings.read_text() == text_of(OTHERS)
