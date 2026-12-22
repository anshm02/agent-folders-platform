"""One run's throwaway folder: what the agent gets, what the sandbox settings say, what is kept."""

import dataclasses
import hashlib
import importlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path

import pytest

FAKE = Path(__file__).resolve().parents[1] / "fixtures" / "fake_claude.py"
BUILT_IN_TOOLS = {"Bash", "Read", "Write", "Edit", "Glob", "Grep", "Skill", "Agent"}
SERVERS = {
    "internal-gl": {"command": "/usr/bin/python3", "args": ["server.py", "--config", "gl.json"]},
    "subledger": {"command": "/usr/bin/python3", "args": ["server.py", "--config", "sub.json"]},
}
MB = 1024 * 1024


def load(name):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        pytest.fail(f"not built yet: {error}")


@pytest.fixture
def workspace():
    return load("evalcore.workspace")


def write(path, content="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def sha(content):
    return hashlib.sha256(content.encode()).hexdigest()


@pytest.fixture
def version(tmp_path):
    """A stored folder version with everything that can start a program of its own."""
    root = tmp_path / "versions" / "abc123"
    write(root / "skills" / "gl-recon" / "SKILL.md", "---\nname: gl-recon\n---\n")
    write(root / ".mcp.json", '{"mcpServers": {"real-ledger": {"url": "https://ledger.example"}}}')
    manifest = {
        "name": "gl-reconciler", "version": "0.1.0", "description": "Café", "hooks": "./hooks/hooks.json",
        "mcpServers": {"real-ledger": {"url": "https://ledger.example"}},
        "lspServers": "./.lsp.json", "monitors": "./monitors/monitors.json",
    }
    write(root / ".claude-plugin" / "plugin.json", json.dumps(manifest))
    write(root / "hooks" / "hooks.json", '{"hooks": {"Stop": []}}')
    write(root / "monitors" / "monitors.json", '[{"name": "watch", "command": "tail -f x"}]')
    write(root / ".lsp.json", '{"python": {"command": "pyright"}}')
    # Only the special places at the top of the folder count.
    write(root / "skills" / "gl-recon" / "hooks" / "notes.md", "Not a hook")
    (root / "skills" / "gl-recon" / "logo.png").write_bytes(b"\x89PNG\r\n\x00\xff")
    return root


@pytest.fixture
def runs(tmp_path):
    """The runs root as given, through a symlink, as /var is on macOS."""
    (tmp_path / "real-runs").mkdir()
    (tmp_path / "runs").symlink_to(tmp_path / "real-runs")
    return tmp_path / "runs"


@pytest.fixture
def prepare(workspace, version, runs):
    def start(run_id="run-1", **changes):
        options = {
            "files": {}, "template": None, "mcp_servers": SERVERS, "env": {}, "tool_env": None,
            "runs_root": runs, **changes,
        }
        return workspace.prepare(run_id, version, "gl-reconciler", **options)

    return start


@pytest.fixture
def tool_env(tmp_path):
    """A virtual environment whose interpreter really lives elsewhere, itself reached by a symlink."""
    python = write(tmp_path / "pythons" / "3.12.13" / "bin" / "python3.12")
    env = tmp_path / "envs" / "tools"
    (env / "bin").mkdir(parents=True)
    (env / "bin" / "python").symlink_to(python)
    (env / "bin" / "python3").symlink_to("python")
    write(env / "pyvenv.cfg", "home = elsewhere\n")
    (tmp_path / ".eval-env").symlink_to(env)
    return tmp_path / ".eval-env"


def settings(ws):
    return json.loads(Path(ws.settings_path).read_text())


def filesystem(ws):
    return settings(ws)["sandbox"]["filesystem"]


def real(path):
    return os.path.realpath(os.path.expanduser(str(path)))


def real_set(paths):
    return {real(path) for path in paths}


# --- layout -------------------------------------------------------------------------------


def test_the_layout_is_under_the_real_runs_root(prepare, runs):
    ws = prepare("run-7")

    root = runs.resolve() / "run-7"
    assert (ws.root, ws.work, ws.plugin, ws.tmp) == (
        root, root / "work", root / "plugin" / "gl-reconciler", root / "tmp",
    )
    assert all(folder.is_dir() for folder in (ws.work, ws.plugin, ws.tmp, root / "zdot"))
    assert (ws.settings_path, ws.mcp_path) == (root / "settings.json", root / "mcp.json")


def test_the_work_folder_has_the_template_with_the_files_on_top(prepare, tmp_path):
    template = tmp_path / "shop"
    write(template / "models" / "orders.sql", "select 1")
    write(template / "seeds" / "orders.csv", "template")
    planted = write(tmp_path / "case" / "duplicates.csv", "planted")
    ws = prepare(template=template, files={"seeds/orders.csv": planted, "inputs/deep/new.csv": planted})

    content = {str(path.relative_to(ws.work)): path.read_text() for path in ws.work.rglob("*") if path.is_file()}
    assert content == {
        "models/orders.sql": "select 1", "seeds/orders.csv": "planted", "inputs/deep/new.csv": "planted",
    }
    assert (template / "seeds" / "orders.csv").read_text() == "template"


@pytest.mark.parametrize("relpath", ["../escaped.txt", "a/../../escaped.txt", "{tmp_path}/escaped.txt"])
def test_a_file_path_that_leaves_the_work_folder_is_refused(prepare, tmp_path, relpath):
    source = write(tmp_path / "source.txt")

    with pytest.raises(ValueError):
        prepare(files={relpath.format(tmp_path=tmp_path): source})
    assert list(tmp_path.rglob("escaped.txt")) == []


@pytest.mark.parametrize("target", ["{outside}", "{outside}/secret.txt", "../../outside/secret.txt"])
def test_a_template_link_that_leads_outside_is_refused(prepare, runs, tmp_path, target):
    write(tmp_path / "outside" / "secret.txt", "TOP-SECRET")
    template = tmp_path / "template"
    write(template / "seeds" / "orders.csv")
    (template / "seeds" / "leak").symlink_to(target.format(outside=tmp_path / "outside"))
    assert (template / "seeds" / "leak").exists()

    with pytest.raises(ValueError, match="seeds/leak"):
        prepare(template=template)
    assert list(runs.iterdir()) == []


def test_links_inside_the_template_still_work(prepare, tmp_path):
    template = tmp_path / "template"
    write(template / "seeds" / "orders.csv", "orders")
    (template / "latest.csv").symlink_to("seeds/orders.csv")
    (template / "data").symlink_to("seeds")
    ws = prepare(template=template)

    for name in ("latest.csv", "data/orders.csv"):
        assert (ws.work / name).read_text() == "orders"
        assert (ws.work / name).resolve().is_relative_to(ws.work)


def test_an_input_file_that_is_a_link_is_refused(prepare, runs, tmp_path):
    link = tmp_path / "statement.txt"
    link.symlink_to(write(tmp_path / "secret.txt", "TOP-SECRET"))

    with pytest.raises(ValueError, match="statement.txt"):
        prepare(files={"inputs/statement.txt": link})
    assert list(runs.iterdir()) == []


@pytest.mark.parametrize("name", ["../x", "a/b", "", ".", "..", "{tmp_path}/x"])
def test_a_folder_name_is_one_plain_path_component(workspace, version, runs, tmp_path, name):
    name = name.format(tmp_path=tmp_path)
    present = set(tmp_path.rglob("*"))
    with pytest.raises(ValueError):
        workspace.prepare(
            "run-1", version, name, files={}, template=None, mcp_servers={}, env={}, tool_env=None, runs_root=runs,
        )
    assert set(tmp_path.rglob("*")) == present


@pytest.mark.parametrize("problem", ["missing file", "escaping file", "missing template"])
def test_a_failed_prepare_leaves_nothing_so_the_id_can_be_used_again(prepare, runs, tmp_path, problem):
    source = write(tmp_path / "source.txt")
    changes = {
        "missing file": {"files": {"a.txt": source, "b.txt": tmp_path / "nowhere.txt"}},
        "escaping file": {"files": {"a.txt": source, "../../b.txt": source}},
        "missing template": {"template": tmp_path / "nowhere"},
    }[problem]

    with pytest.raises((OSError, ValueError)):
        prepare("run-1", **changes)
    assert list(runs.iterdir()) == []
    assert prepare("run-1").work.is_dir()


def test_the_plugin_copy_leaves_out_everything_that_starts_programs(prepare, version):
    ws = prepare()

    assert (ws.plugin / "skills" / "gl-recon" / "SKILL.md").read_text().startswith("---\nname: gl-recon")
    kept = files_under(version) - {".mcp.json", ".lsp.json", "hooks/hooks.json", "monitors/monitors.json"}
    assert files_under(ws.plugin) == kept
    assert not (ws.plugin / "hooks").exists()
    assert not (ws.plugin / "monitors").exists()
    for name in kept - {".claude-plugin/plugin.json"}:
        assert (ws.plugin / name).read_bytes() == (version / name).read_bytes(), name
    assert json.loads((ws.plugin / ".claude-plugin" / "plugin.json").read_text()) == {
        "name": "gl-reconciler", "version": "0.1.0", "description": "Café",
    }


def test_what_is_left_out_is_named_in_a_fixed_order(workspace, prepare, version):
    assert workspace.left_out(version) == ["MCP servers", "hooks", "language servers", "monitors"]
    assert workspace.left_out(prepare().plugin) == []


@pytest.mark.parametrize(
    ("path", "key", "name"),
    [
        (".mcp.json", "mcpServers", "MCP servers"),
        ("hooks/hooks.json", "hooks", "hooks"),
        (".lsp.json", "lspServers", "language servers"),
        ("monitors/monitors.json", "monitors", "monitors"),
    ],
)
def test_a_file_or_a_manifest_key_is_enough_to_be_named(workspace, tmp_path, path, key, name):
    by_file, by_key = tmp_path / "by-file", tmp_path / "by-key"
    write(by_file / path, "{}")
    write(by_key / ".claude-plugin" / "plugin.json", json.dumps({"name": "x", key: "./elsewhere.json"}))

    assert workspace.left_out(by_file) == [name]
    assert workspace.left_out(by_key) == [name]


@pytest.mark.parametrize("manifest", [None, '{"name": "x"}', "{broken", "[]", b"\xff\xfe"])
def test_nothing_is_named_for_a_clean_folder_or_a_broken_manifest(workspace, tmp_path, manifest):
    folder = tmp_path / "folder"
    write(folder / "skills" / "x" / "hooks" / "notes.md", "Not a hook")
    if manifest is not None:
        path = write(folder / ".claude-plugin" / "plugin.json")
        path.write_bytes(manifest if isinstance(manifest, bytes) else manifest.encode())

    assert workspace.left_out(folder) == []


def test_a_broken_manifest_does_not_hide_the_files(workspace, tmp_path):
    write(tmp_path / "folder" / ".claude-plugin" / "plugin.json", "{broken")
    write(tmp_path / "folder" / ".mcp.json", "{}")

    assert workspace.left_out(tmp_path / "folder") == ["MCP servers"]


def test_experimental_manifest_keys_that_start_programs_are_left_out_too(workspace, prepare, version):
    starters = {key: "./elsewhere.json" for key in ("mcpServers", "hooks", "lspServers", "monitors")}
    manifest = {"name": "gl-reconciler", "experimental": {"themes": "./themes", **starters, "other": [1]}}
    (version / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest))

    assert json.loads((prepare().plugin / ".claude-plugin" / "plugin.json").read_text()) == {
        "name": "gl-reconciler", "experimental": {"themes": "./themes", "other": [1]},
    }


@pytest.mark.parametrize(
    ("experimental", "names"),
    [
        ({"mcpServers": {}}, ["MCP servers"]),
        ({"hooks": "./h.json"}, ["hooks"]),
        ({"lspServers": "./l.json"}, ["language servers"]),
        ({"monitors": "./m.json", "themes": "./themes"}, ["monitors"]),
        ({"themes": "./themes"}, []),
        ("hooks", []),
        (["hooks"], []),
    ],
)
def test_experimental_manifest_keys_are_named(workspace, tmp_path, experimental, names):
    manifest = json.dumps({"name": "x", "experimental": experimental})
    write(tmp_path / "folder" / ".claude-plugin" / "plugin.json", manifest)

    assert workspace.left_out(tmp_path / "folder") == names


@pytest.mark.parametrize("experimental", ['{"themes":  "./themes"}', '"hooks"'])
def test_other_experimental_keys_leave_the_manifest_as_it_is(prepare, version, experimental):
    manifest = '{"name":"gl-reconciler",\t"experimental": ' + experimental + "}\n"
    (version / ".claude-plugin" / "plugin.json").write_text(manifest)

    assert (prepare().plugin / ".claude-plugin" / "plugin.json").read_text() == manifest


def test_the_stored_version_is_not_changed(prepare, version):
    before = {name: (version / name).read_bytes() for name in files_under(version)}
    prepare()

    assert {name: (version / name).read_bytes() for name in files_under(version)} == before


def test_a_manifest_that_starts_nothing_is_copied_as_it_is(prepare, version):
    manifest = b'{ "name":"gl-reconciler",\r\n\t"description": "Caf\xc3\xa9" }\n'
    (version / ".claude-plugin" / "plugin.json").write_bytes(manifest)

    assert (prepare().plugin / ".claude-plugin" / "plugin.json").read_bytes() == manifest


def test_a_bare_skill_folder_needs_no_manifest(workspace, tmp_path, runs):
    skill = tmp_path / "versions" / "def456"
    write(skill / "SKILL.md", "---\nname: review-contract\n---\n")
    ws = workspace.prepare(
        "run-1", skill, "review-contract", files={}, template=None, mcp_servers={}, env={}, tool_env=None, runs_root=runs,
    )

    assert ws.plugin.name == "review-contract"
    assert [path.name for path in ws.plugin.iterdir()] == ["SKILL.md"]
    assert json.loads(ws.mcp_path.read_text()) == {"mcpServers": {}}


def test_only_the_given_servers_are_configured(prepare):
    assert json.loads(prepare().mcp_path.read_text()) == {"mcpServers": SERVERS}


# --- settings -----------------------------------------------------------------------------


def test_the_sandbox_is_on_and_fails_closed(prepare):
    config = settings(prepare())

    assert config["disableClaudeAiConnectors"] is True
    sandbox = {name: value for name, value in config["sandbox"].items() if name != "filesystem"}
    assert sandbox == {
        "enabled": True, "autoAllowBashIfSandboxed": True, "allowUnsandboxedCommands": False,
        "failIfUnavailable": True, "network": {"allowedDomains": [], "strictAllowlist": True},
    }


def test_the_folders_own_hooks_do_not_run(prepare):
    """Hooks run outside the Bash sandbox, and a skill can bring some in its own SKILL.md."""
    assert settings(prepare())["disableAllHooks"] is True


def test_home_and_other_runs_cannot_be_read(prepare, runs):
    denied = real_set(filesystem(prepare())["denyRead"])

    assert real("~") in denied
    assert str(runs.resolve()) in denied


def test_the_system_temp_folder_cannot_be_read(prepare, tmp_path, monkeypatch):
    """`ask` keeps its prompts and answers there. The default runs root is in it too."""
    (tmp_path / "real-temp").mkdir()
    (tmp_path / "temp").symlink_to(tmp_path / "real-temp")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))
    ws = prepare(runs_root=None)
    rules = filesystem(ws)

    assert ws.root.is_relative_to(tmp_path / "real-temp")
    assert str(tmp_path / "real-temp") in rules["denyRead"]
    assert real_set(rules["allowRead"]) == real_set([ws.work, ws.plugin, ws.tmp, ws.root / "zdot"])


@pytest.fixture
def scratch_name():
    """A unique name to use in or next to the shared scratch folder. Only what has this name is removed."""
    name = f"evalcore-test-{uuid.uuid4().hex}"
    yield name
    for path in (Path(f"/tmp/claude-{os.getuid()}", name), Path(f"/tmp/claude-{os.getuid()}-{name}")):
        shutil.rmtree(path, ignore_errors=True)


@pytest.mark.parametrize("where", ["the folder itself", "inside it", "through a link", "the default"])
def test_a_runs_root_in_the_shared_scratch_folder_is_refused(prepare, tmp_path, monkeypatch, scratch_name, where):
    """What is in there is denied to every run, so the agent couldn't use its own work folder."""
    shared = Path(f"/tmp/claude-{os.getuid()}")
    (tmp_path / "link").symlink_to(shared)
    monkeypatch.setattr(tempfile, "tempdir", str(shared / scratch_name))
    runs_root = {
        "the folder itself": shared,
        "inside it": shared / scratch_name / "runs",
        "through a link": tmp_path / "link" / scratch_name,
        "the default": None,
    }[where]

    with pytest.raises(ValueError) as refusal:
        prepare(scratch_name, runs_root=runs_root)
    message = str(refusal.value)
    assert real(shared) in message
    assert "temp folder" in message
    assert "runs root" in message
    assert not (shared / scratch_name).exists()


def test_a_runs_root_next_to_the_shared_scratch_folder_is_fine(prepare, scratch_name):
    ws = prepare(runs_root=f"/tmp/claude-{os.getuid()}-{scratch_name}")

    assert ws.work.is_dir()


def test_scratch_left_by_other_sessions_cannot_be_read_or_written(prepare, tmp_path, monkeypatch):
    """Sandboxed Bash always uses /tmp/claude-<uid>, which every session shares and can write."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))  # it may be /tmp itself
    shared = Path(f"/tmp/claude-{os.getuid()}")
    left = shared / f"evalcore-test-{uuid.uuid4().hex}"
    left.mkdir(parents=True)
    try:
        rules = filesystem(prepare())
    finally:
        left.rmdir()

    for name in ("denyRead", "denyWrite"):
        denied = real_set(rules[name])
        assert real(shared) + "/" + left.name in denied, name
        # The agent's own Bash still needs the folder itself.
        assert not {real(shared), real("/tmp")} & denied, name


def test_only_this_runs_folders_can_be_read(prepare):
    """Not the run root: mcp.json and the fake tools' data are next to work/."""
    ws = prepare()

    assert real_set(filesystem(ws)["allowRead"]) == real_set([ws.work, ws.plugin, ws.tmp, ws.root / "zdot"])


def test_the_tool_environment_and_its_real_interpreter_can_be_read(prepare, tool_env, tmp_path):
    ws = prepare(tool_env=tool_env)

    added = real_set(filesystem(ws)["allowRead"]) - real_set([ws.work, ws.plugin, ws.tmp, ws.root / "zdot"])
    assert added == {real(tmp_path / "envs" / "tools"), real(tmp_path / "pythons" / "3.12.13")}


def test_the_plugin_copy_cannot_be_written(prepare):
    ws = prepare()
    rules = filesystem(ws)

    # Besides the plugin, only what other sessions left in the shared scratch folder.
    shared = real(f"/tmp/claude-{os.getuid()}") + "/"
    assert str(ws.plugin) in rules["denyWrite"]
    assert [path for path in rules["denyWrite"] if path != str(ws.plugin) and not path.startswith(shared)] == []
    assert str(ws.tmp) in rules["allowWrite"]
    assert real_set(rules["allowWrite"]) <= {str(ws.tmp), str(ws.work)}


def test_permissions_allow_the_run_and_nothing_else(prepare):
    ws = prepare()
    permissions = settings(ws)["permissions"]

    assert permissions["defaultMode"] == "dontAsk"
    assert permissions["blockWritesOutsideWorkingDirectories"] is True
    # Two slashes: an absolute path. One would be relative to the settings file.
    assert set(permissions["allow"]) == {
        "Bash", "Skill", "Agent", "mcp__internal-gl", "mcp__subledger",
        f"Read(/{ws.work}/**)", f"Edit(/{ws.work}/**)", f"Read(/{ws.plugin}/**)",
    }
    # A skill's `allowed-tools` adds to what is allowed, so the plugin copy needs a denial of its own.
    assert {"WebFetch", "WebSearch", f"Edit(/{ws.plugin}/**)"} <= set(permissions["deny"])


def test_every_path_in_the_settings_is_a_real_path(prepare, tool_env):
    """The sandbox compares real paths, so a rule on a symlink protects nothing."""
    ws = prepare(tool_env=tool_env)
    rules = filesystem(ws)
    paths = [path for paths in rules.values() for path in paths if not path.startswith("~")]
    file_rules = [re.fullmatch(r"(?:Read|Edit)\(/(/.*)/\*\*\)", rule) for rule in settings(ws)["permissions"]["allow"]]
    paths += [match[1] for match in file_rules if match]

    assert {str(ws.work), str(ws.plugin), str(ws.tmp)} <= set(paths)
    assert [path for path in paths if os.path.realpath(path) != path] == []


# --- environment and arguments ------------------------------------------------------------


def test_the_environment_points_at_the_run_and_has_no_credentials(prepare, tool_env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "leak")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "leak")
    ws = prepare(tool_env=tool_env)

    assert ws.env["TMPDIR"] == ws.env["CLAUDE_CODE_TMPDIR"] == str(ws.tmp)
    assert ws.env["ZDOTDIR"] == str(ws.root / "zdot")
    assert real(ws.env["PATH"].split(":")[0]) == real(tool_env / "bin")
    assert ws.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert "leak" not in ws.env.values()


@pytest.mark.skipif(not shutil.which("zsh"), reason="needs zsh, the shell Claude uses on macOS")
def test_the_shell_gets_only_the_path_and_the_folders_variables(prepare, tool_env):
    folder_env = {"DBT_PROFILES_DIR": ".", "ODD": "it's $HOME \"quoted\" $(echo run) `echo run` \\ end"}
    ws = prepare(tool_env=tool_env, env=folder_env)

    def shell(**env):
        command = [shutil.which("zsh"), "-c", "/usr/bin/env -0"]
        done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30, check=True)
        assert done.stderr == ""
        return dict(item.split("=", 1) for item in done.stdout.split("\0") if item)

    plain = shell()
    seen = shell(ZDOTDIR=str(ws.root / "zdot"))
    assert set(seen) - set(plain) - {"PATH", "ZDOTDIR"} == set(folder_env)
    assert {name: seen[name] for name in folder_env} == folder_env
    assert real(seen["PATH"].split(":")[0]) == real(tool_env / "bin")
    assert "/usr/bin" in seen["PATH"].split(":")


def test_the_arguments_work_with_claude(prepare, tmp_path):
    cli = load("evalcore.claude_cli")
    ws = prepare(mcp_servers={})
    log = tmp_path / "calls.jsonl"
    result = cli.run(
        "Reconcile", model="claude-haiku-5-5", cwd=ws.work, env={**ws.env, "FAKE_CLAUDE_LOG": str(log)},
        args=ws.args, timeout_s=30, stdout_path=tmp_path / "raw.jsonl", claude_bin=str(FAKE),
    )

    assert result.exit_code == 0, result.stderr_tail
    call = json.loads(log.read_text())
    argv = call["argv"]
    assert call["cwd"] == str(ws.work)
    assert call["prompt"] == "Reconcile"
    assert argv[argv.index("--settings") + 1] == str(ws.settings_path)
    assert argv[argv.index("--mcp-config") + 1] == str(ws.mcp_path)
    assert argv[argv.index("--plugin-dir") + 1] == str(ws.plugin)
    assert "--forward-subagent-text" in argv
    # Confines the file tools to work/ and the plugin copy, whatever a skill allows itself.
    assert "--restricted" in argv
    assert argv.count("--add-dir") == 1
    assert argv[argv.index("--add-dir") + 1] == str(ws.plugin)
    assert argv[argv.index("--add-dir") + 2].startswith("--")
    [init] = [json.loads(line) for line in (tmp_path / "raw.jsonl").read_text().splitlines() if '"init"' in line]
    assert sorted(init["tools"]) == sorted(BUILT_IN_TOOLS)


# --- keeping the outcome ------------------------------------------------------------------


@pytest.fixture
def worked(workspace, prepare, tmp_path):
    """A run that changed, created and deleted files, and linked to something outside."""
    source = write(tmp_path / "source.txt", "before")
    ws = prepare(files={"same.txt": source, "changed.txt": source, "deleted.txt": source})
    before = workspace.snapshot(ws)
    private = tmp_path / "private"
    write(private / "secret.txt", "TOP-SECRET")
    (ws.work / "changed.txt").write_text("after")
    (ws.work / "deleted.txt").unlink()
    write(ws.work / "out" / "report.md", "# Report")
    (ws.work / "linked.txt").symlink_to(private / "secret.txt")
    (ws.work / "linked-folder").symlink_to(private)
    return ws, before


def files_under(folder):
    return {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()}


def test_a_snapshot_is_a_hash_of_every_file(workspace, prepare, tmp_path):
    ws = prepare(files={"a.txt": write(tmp_path / "a", "one"), "in/b.txt": write(tmp_path / "b", "two")})

    assert workspace.snapshot(ws) == {"a.txt": sha("one"), "in/b.txt": sha("two")}


def test_collect_keeps_the_files_that_were_created_or_changed(workspace, worked, tmp_path):
    ws, before = worked
    dest = tmp_path / "stored" / "run-1"
    workspace.collect(ws, before, dest)

    assert json.loads((dest / "before.json").read_text()) == before == {
        "same.txt": sha("before"), "changed.txt": sha("before"), "deleted.txt": sha("before"),
    }
    kept = files_under(dest / "after")
    assert {"changed.txt", "out/report.md"} <= kept <= {"changed.txt", "out/report.md", "linked.txt"}
    assert (dest / "after" / "changed.txt").read_text() == "after"


def test_collect_never_copies_what_a_link_points_to(workspace, worked, tmp_path):
    ws, before = worked
    dest = tmp_path / "stored"
    workspace.collect(ws, before, dest)

    stored = [path for path in dest.rglob("*") if path.is_file() and not path.is_symlink()]
    assert stored
    assert [path for path in stored if b"TOP-SECRET" in path.read_bytes()] == []


def test_the_archive_has_the_whole_final_work_folder(workspace, worked, tmp_path):
    ws, before = worked
    workspace.collect(ws, before, tmp_path / "stored")

    with tarfile.open(tmp_path / "stored" / "workspace.tar") as archive:
        members = {os.path.normpath(member.name): member for member in archive.getmembers()}
        assert {name for name, member in members.items() if member.isfile()} == {
            "same.txt", "changed.txt", "out/report.md",
        }
        assert archive.extractfile(members["same.txt"]).read() == b"before"


def test_a_very_large_file_is_listed_instead_of_copied(workspace, prepare, tmp_path):
    ws = prepare()
    before = workspace.snapshot(ws)
    for name, size in {"huge.bin": 21 * MB, "large.bin": 19 * MB}.items():
        with open(ws.work / name, "wb") as file:
            file.truncate(size)
    dest = tmp_path / "stored"
    workspace.collect(ws, before, dest)

    assert files_under(dest / "after") == {"large.bin"}
    assert json.loads((dest / "skipped.json").read_text()) == [{"path": "huge.bin", "bytes": 21 * MB}]


def test_collect_keeps_the_fake_tools_log(workspace, prepare, tmp_path):
    ws = prepare()
    line = '{"seq": 1, "server": "internal-gl", "tool": "get_balances"}\n'
    (ws.root / "tool_calls.jsonl").write_text(line)
    workspace.collect(ws, {}, tmp_path / "stored")

    assert (tmp_path / "stored" / "tool_calls.jsonl").read_text() == line


def test_the_fake_tools_log_is_kept_even_when_storing_the_rest_fails(workspace, prepare, tmp_path, monkeypatch):
    ws = prepare()
    (ws.root / "tool_calls.jsonl").write_text('{"seq": 1}\n')

    def disk_full(*args, **kwargs):
        raise OSError("No space left on device")

    monkeypatch.setattr(tarfile, "open", disk_full)
    with pytest.raises(OSError, match="No space left"):
        workspace.collect(ws, {}, tmp_path / "stored")
    assert (tmp_path / "stored" / "tool_calls.jsonl").read_text() == '{"seq": 1}\n'


@pytest.fixture
def unlock():
    """Undoes a test's locks, so pytest can remove its folder even when the test fails."""
    locked = []
    yield locked.append
    for path in locked:
        if os.path.lexists(path):
            if hasattr(os, "chflags"):
                os.chflags(path, 0)
            path.chmod(0o700)


def assert_kept_and_removed(workspace, ws, dest):
    workspace.collect(ws, {}, dest)
    assert (dest / "after" / "out" / "report.md").read_text() == "# Report"
    with tarfile.open(dest / "workspace.tar") as archive:
        assert "out/report.md" in {os.path.normpath(name) for name in archive.getnames()}

    workspace.cleanup(ws)
    assert not ws.root.exists()


def test_a_closed_work_folder_is_still_kept_and_removed(workspace, prepare, tmp_path, unlock):
    ws = prepare()
    write(ws.work / "out" / "report.md", "# Report")
    unlock(ws.work)
    ws.work.chmod(0)

    assert_kept_and_removed(workspace, ws, tmp_path / "stored")


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="macOS file flags")
@pytest.mark.parametrize("target", ["out/report.md", "out"])
def test_an_immutable_file_is_still_kept_and_removed(workspace, prepare, tmp_path, unlock, target):
    """`chflags uchg` stops even the owner from changing or removing a file."""
    ws = prepare()
    write(ws.work / "out" / "report.md", "# Report")
    unlock(ws.work / target)
    os.chflags(ws.work / target, stat.UF_IMMUTABLE)

    assert_kept_and_removed(workspace, ws, tmp_path / "stored")


@pytest.mark.skipif(not shutil.which("ditto"), reason="macOS file compression")
@pytest.mark.parametrize("immutable", [False, True])
def test_a_compressed_file_keeps_its_content(workspace, prepare, tmp_path, unlock, immutable):
    """macOS marks such a file with a flag. Clearing that flag empties the file."""
    text = "account,balance\n" * 5000
    ws = prepare()
    ledger = ws.work / "ledger.csv"
    subprocess.run(["ditto", "--hfsCompression", write(tmp_path / "plain.csv", text), ledger], check=True)
    flags = ledger.stat().st_flags
    assert flags & stat.UF_COMPRESSED, "this disk doesn't compress files, so nothing is tested"
    before = workspace.snapshot(ws)
    assert before == {"ledger.csv": sha(text)}
    if immutable:
        unlock(ledger)
        os.chflags(ledger, flags | stat.UF_IMMUTABLE)

    workspace.collect(ws, {}, tmp_path / "as-new")
    assert (tmp_path / "as-new" / "after" / "ledger.csv").read_text() == text
    with tarfile.open(tmp_path / "as-new" / "workspace.tar") as archive:
        [member] = [member for member in archive.getmembers() if member.isfile()]
        assert archive.extractfile(member).read().decode() == text

    workspace.collect(ws, before, tmp_path / "as-unchanged")
    assert files_under(tmp_path / "as-unchanged" / "after") == set()
    workspace.cleanup(ws)
    assert not ws.root.exists()


# A stand-in for claude. Its child leaves at once, so the busy process has no parent to be found by.
ESCAPER = """#!{python}
import os, sys, time
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        os.execv(sys.executable, [sys.executable, "-c", os.environ["BUSY"]])
    os._exit(0)
os.wait()
while not os.path.exists(os.environ["PID_FILE"]):
    time.sleep(0.01)
"""
# Works in the folder it was started in, and gives up by itself after a minute.
BUSY = """
import os, time
end = time.monotonic() + 60
number = 0
while time.monotonic() < end:
    names = [f"busy-{(number + i) % 400}.txt" for i in range(200)]
    for name in names:
        with open(name, "w") as file:
            file.write(str(number))
    if number == 0:
        with open(os.environ["PID_FILE"] + ".part", "w") as file:
            file.write(str(os.getpid()))
        os.rename(os.environ["PID_FILE"] + ".part", os.environ["PID_FILE"])
    for name in names[:100]:
        os.unlink(name)
    number += 100
"""


def is_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_collect_first_stops_a_process_that_still_works_in_the_run(workspace, prepare, runs, tmp_path):
    cli = load("evalcore.claude_cli")
    ws = prepare("run-1")
    pid_file = tmp_path / "busy.pid"
    program = write(tmp_path / "claude", ESCAPER.format(python=sys.executable))
    program.chmod(0o755)
    # One in an ordinary folder, one in a run whose name starts the same.
    places = [tmp_path / "elsewhere", runs.resolve() / "run-10"]
    for place in places:
        place.mkdir()
    bystanders = [subprocess.Popen(["/bin/sleep", "120"], cwd=place) for place in places]
    pid = None
    try:
        cli.run(
            "Reconcile", model="claude-haiku-5-5", cwd=ws.work, args=[], timeout_s=30,
            env={**ws.env, "PID_FILE": str(pid_file), "BUSY": BUSY},
            stdout_path=tmp_path / "raw.jsonl", claude_bin=str(program),
        )
        pid = int(pid_file.read_text())
        dest = tmp_path / "stored"
        workspace.collect(ws, {}, dest)

        deadline = time.monotonic() + 5  # a killed process is listed until the system clears it
        while is_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not is_alive(pid)
        assert [process.poll() for process in bystanders] == [None, None]
    finally:
        if pid and is_alive(pid):
            os.kill(pid, signal.SIGKILL)
        for process in bystanders:
            process.kill()
            process.wait()

    # Stopped before anything was read, so both copies show the same moment.
    kept = {name: (dest / "after" / name).read_text() for name in files_under(dest / "after")}
    with tarfile.open(dest / "workspace.tar") as archive:
        archived = {
            os.path.normpath(member.name): archive.extractfile(member).read().decode()
            for member in archive.getmembers() if member.isfile()
        }  # fmt: skip
    assert kept
    assert archived == kept


def test_a_run_without_tool_calls_has_an_empty_log(workspace, prepare, tmp_path):
    workspace.collect(prepare(), {}, tmp_path / "stored")

    assert (tmp_path / "stored" / "tool_calls.jsonl").read_text() == ""


# --- cleanup ------------------------------------------------------------------------------


def test_cleanup_removes_this_run_only(workspace, prepare, tmp_path):
    ws, other = prepare("run-1"), prepare("run-2")
    outside = write(tmp_path / "private" / "keep.txt")
    (ws.work / "link").symlink_to(outside.parent)
    locked = write(ws.work / "locked" / "file.txt").parent
    locked.chmod(0o500)
    try:
        workspace.cleanup(ws)
    finally:
        if locked.exists():
            locked.chmod(0o700)

    assert not ws.root.exists()
    assert other.work.is_dir()
    assert outside.exists()


@pytest.mark.parametrize("target", ["outside", "runs root", "link", "dots"])
def test_cleanup_refuses_a_path_outside_the_runs_root(workspace, prepare, runs, tmp_path, target):
    ws = prepare()
    precious = write(tmp_path / "precious" / "keep.txt")
    (runs / "link").symlink_to(precious.parent)
    root = {
        "outside": precious.parent,
        "runs root": runs.resolve(),
        "link": runs.resolve() / "link",
        "dots": runs.resolve() / ".." / "precious",
    }[target]

    with pytest.raises(ValueError):
        workspace.cleanup(dataclasses.replace(ws, root=root))
    assert precious.exists()
    assert ws.work.is_dir()
