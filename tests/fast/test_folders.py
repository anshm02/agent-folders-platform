import json
import shutil
from pathlib import Path

import pytest

from evalcore import folders
from evalcore.store import Store

SAMPLES = Path(__file__).resolve().parents[2] / "samples"

SKILL = "---\nname: tidy-notes\ndescription: Tidies notes.\n---\n\n# Tidy\n"


def make_tree(root, files):
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
    return root


def contents(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def is_executable(path):
    return bool(path.stat().st_mode & 0o100)


def versions(store, folder_id):
    return store.all("SELECT * FROM folder_versions WHERE folder_id = ? ORDER BY number", (folder_id,))


@pytest.fixture
def source(tmp_path):
    return make_tree(
        tmp_path / "source",
        {"SKILL.md": SKILL, "references/style.md": "Be brief.\n", "assets/logo.bin": b"\x00\xff\x10"},
    )


def snapshot_of(store, folder_id):
    return store.path("versions", versions(store, folder_id)[-1]["hash"])


@pytest.fixture
def lock():
    """Makes a directory unreadable until the test ends."""
    locked = []

    def make_unreadable(directory):
        locked.append((directory, directory.stat().st_mode))
        directory.chmod(0)

    yield make_unreadable
    for directory, mode in locked:
        directory.chmod(mode)


# --- hash_folder


def test_hash_is_the_same_for_a_copy_elsewhere(source, tmp_path):
    copy = tmp_path / "elsewhere" / "copy"
    shutil.copytree(source, copy)
    assert folders.hash_folder(copy) == folders.hash_folder(source)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda d: (d / "SKILL.md").write_text(SKILL + "x"), id="edit"),
        pytest.param(lambda d: (d / "references/style.md").rename(d / "references/tone.md"), id="rename"),
        pytest.param(lambda d: (d / "references/style.md").rename(d / "style.md"), id="move"),
        pytest.param(lambda d: (d / "empty.md").touch(), id="add-empty-file"),
        pytest.param(lambda d: (d / "assets/logo.bin").unlink(), id="delete"),
    ],
)
def test_hash_changes_when_the_folder_changes(source, change):
    before = folders.hash_folder(source)
    change(source)
    assert folders.hash_folder(source) != before


def test_hash_separates_file_names_from_contents(tmp_path):
    one = make_tree(tmp_path / "one", {"a": "bc"})
    two = make_tree(tmp_path / "two", {"ab": "c"})
    assert folders.hash_folder(one) != folders.hash_folder(two)


@pytest.mark.parametrize("junk", [".git/HEAD", ".DS_Store", "references/.DS_Store", "scripts/__pycache__/a.pyc"])
def test_hash_ignores_junk(source, junk):
    before = folders.hash_folder(source)
    make_tree(source, {junk: "junk"})
    assert folders.hash_folder(source) == before


def test_hash_changes_with_the_owner_execute_bit(source):
    script = source / "references/style.md"
    script.chmod(0o644)
    before = folders.hash_folder(source)
    script.chmod(0o744)
    assert folders.hash_folder(source) != before
    script.chmod(0o644)
    assert folders.hash_folder(source) == before


def test_hash_includes_a_linked_directory_inside_the_folder(source):
    before = folders.hash_folder(source)
    (source / "shared").symlink_to("references")
    assert folders.hash_folder(source) != before


def test_hash_does_not_read_through_symlinks_that_leave_the_folder(source, tmp_path):
    outside = make_tree(tmp_path / "outside", {"secret.txt": "one", "dir/deep.txt": "one"})
    (source / "file-link").symlink_to(outside / "secret.txt")
    (source / "dir-link").symlink_to(outside / "dir")
    before = folders.hash_folder(source)
    make_tree(outside, {"secret.txt": "two", "dir/deep.txt": "two"})
    assert folders.hash_folder(source) == before


# --- register


def test_register_makes_version_one_with_an_exact_snapshot(store, source):
    row = folders.register(store, source, folder_id="tidy", title="Tidy notes")

    assert (row["id"], row["name"], row["layout"]) == ("tidy", "Tidy notes", "skill")
    [version] = versions(store, "tidy")
    assert version["number"] == 1
    assert version["hash"] == folders.hash_folder(source)
    assert contents(store.path("versions", version["hash"])) == contents(source)


def test_snapshot_leaves_out_what_outside_symlinks_point_to(store, source, tmp_path):
    outside = make_tree(tmp_path / "outside", {"secret.txt": "TOP SECRET"})
    (source / "file-link").symlink_to(outside / "secret.txt")
    (source / "dir-link").symlink_to(outside)
    folders.register(store, source, folder_id="tidy")

    found = {p.relative_to(snapshot_of(store, "tidy")).as_posix(): p for p in snapshot_of(store, "tidy").rglob("*")}
    assert "SKILL.md" in found
    assert not [rel for rel, path in found.items() if path.is_symlink()]
    assert not [rel for rel in found if rel.startswith(("file-link", "dir-link"))]


def test_links_inside_the_folder_are_snapshotted_as_real_files(store, source):
    (source / "alias.md").symlink_to("references/style.md")
    (source / "shared").symlink_to("references")
    folders.register(store, source, folder_id="tidy")

    snapshot = snapshot_of(store, "tidy")
    assert not [p for p in snapshot.rglob("*") if p.is_symlink()]
    assert contents(snapshot) == {
        "SKILL.md": SKILL.encode(),
        "assets/logo.bin": b"\x00\xff\x10",
        "references/style.md": b"Be brief.\n",
        "alias.md": b"Be brief.\n",
        "shared/style.md": b"Be brief.\n",
    }


def test_a_link_loop_is_not_followed_round_and_round(store, source):
    (source / "references/loop").symlink_to("..")
    folders.register(store, source, folder_id="tidy")

    found = contents(snapshot_of(store, "tidy"))
    assert {"SKILL.md", "assets/logo.bin", "references/style.md"} <= found.keys()
    assert not [rel for rel in found if rel.count("loop") > 1]


def test_register_records_nothing_when_a_subfolder_is_unreadable(store, source, lock):
    lock(source / "references")
    with pytest.raises((OSError, ValueError)):
        folders.register(store, source, folder_id="tidy")
    assert folders.list_all(store) == []
    assert versions(store, "tidy") == []


def test_a_failed_copy_leaves_nothing_and_a_retry_is_complete(store, source, monkeypatch):
    real_copy, calls = shutil.copy2, []

    def fail_on_the_second_file(*args, **kwargs):
        calls.append(args)
        if len(calls) == 2:
            raise OSError("disk full")
        return real_copy(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copy2", fail_on_the_second_file)
        with pytest.raises(OSError, match="disk full"):
            folders.register(store, source, folder_id="tidy")
    assert not store.path("versions", folders.hash_folder(source)).exists()
    assert folders.list_all(store) == []
    assert versions(store, "tidy") == []

    folders.register(store, source, folder_id="tidy")
    assert contents(snapshot_of(store, "tidy")) == contents(source)


def test_hash_matches_the_snapshot_when_the_source_is_edited_during_the_copy(store, source, monkeypatch):
    real_copy, before = shutil.copy2, folders.hash_folder(source)

    def edit_then_copy(*args, **kwargs):
        for rel in ("SKILL.md", "references/style.md"):
            with (source / rel).open("a") as file:
                file.write("edited\n")
        return real_copy(*args, **kwargs)

    monkeypatch.setattr(shutil, "copy2", edit_then_copy)
    folders.register(store, source, folder_id="tidy")

    [version] = versions(store, "tidy")
    assert version["hash"] != before  # the edit really landed in the copy
    assert version["hash"] == folders.hash_folder(store.path("versions", version["hash"]))


def test_register_refuses_to_reuse_an_altered_snapshot(store, source, tmp_path):
    folders.register(store, source, folder_id="tidy")
    (snapshot_of(store, "tidy") / "SKILL.md").write_text("tampered")
    twin = tmp_path / "twin"
    shutil.copytree(source, twin)
    with pytest.raises((OSError, ValueError, RuntimeError)):
        folders.register(store, twin, folder_id="twin")
    assert [row["id"] for row in folders.list_all(store)] == ["tidy"]
    assert versions(store, "twin") == []


def test_registering_a_symlink_to_a_folder_snapshots_the_real_contents(store, source, tmp_path):
    # In a worktree, samples/prior-auth/folder is a symlink to the main checkout.
    link = tmp_path / "link"
    link.symlink_to(source)
    folders.register(store, link, folder_id="tidy")
    assert contents(store.path("versions", versions(store, "tidy")[0]["hash"])) == contents(source)


def test_registering_the_same_path_twice_returns_the_same_folder(store, source):
    first = folders.register(store, source)
    second = folders.register(store, source)
    assert second["id"] == first["id"]
    assert len(folders.list_all(store)) == 1
    assert len(versions(store, first["id"])) == 1


def test_two_paths_with_the_same_directory_name_are_two_folders(store, tmp_path):
    # Every sample's directory is called "folder".
    a = make_tree(tmp_path / "a" / "folder", {"SKILL.md": SKILL})
    b = make_tree(tmp_path / "b" / "folder", {"SKILL.md": SKILL})
    assert folders.register(store, a)["id"] != folders.register(store, b)["id"]
    assert {row["path"] for row in folders.list_all(store)} == {str(a), str(b)}


def test_register_refuses_a_missing_path(store, tmp_path):
    with pytest.raises(ValueError):
        folders.register(store, tmp_path / "nowhere")
    assert folders.list_all(store) == []


@pytest.mark.parametrize("folder_id", ["../up", "a/b", "has space", ".hidden", "tidy\n", "<b>"])
def test_register_refuses_an_unsafe_id(store, source, folder_id):
    with pytest.raises(ValueError):
        folders.register(store, source, folder_id=folder_id)
    assert folders.list_all(store) == []


# --- scan


def test_scan_returns_none_when_nothing_changed(store, source):
    folders.register(store, source, folder_id="tidy")
    assert folders.scan(store, "tidy") is None
    assert len(versions(store, "tidy")) == 1


def test_scan_records_a_new_version_and_what_changed(store, source):
    folders.register(store, source, folder_id="tidy")
    old_hash = versions(store, "tidy")[0]["hash"]
    make_tree(source, {"SKILL.md": SKILL + "More.\n", "new.md": "new"})
    (source / "assets/logo.bin").unlink()

    row = folders.scan(store, "tidy")

    assert row["number"] == 2
    assert row["hash"] == folders.hash_folder(source)
    assert contents(store.path("versions", row["hash"])) == contents(source)
    assert (store.path("versions", old_hash) / "SKILL.md").read_text() == SKILL

    stored = versions(store, "tidy")[-1]["files_changed"]
    changed = json.loads(stored) if isinstance(stored, str) else stored
    if isinstance(changed, list):
        assert sorted(changed) == ["SKILL.md", "assets/logo.bin", "new.md"]
    else:
        assert changed == 3

    assert folders.scan(store, "tidy") is None


def test_going_back_to_old_contents_is_a_new_version_on_the_old_snapshot(store, source):
    folders.register(store, source, folder_id="tidy")
    (source / "SKILL.md").write_text(SKILL + "More.\n")
    folders.scan(store, "tidy")
    (source / "SKILL.md").write_text(SKILL)

    assert folders.scan(store, "tidy")["number"] == 3

    first, second, third = versions(store, "tidy")
    assert third["hash"] == first["hash"] != second["hash"]
    assert {p.name for p in store.path("versions").iterdir()} == {first["hash"], second["hash"]}


def test_scan_records_a_changed_execute_bit_and_the_snapshot_keeps_it(store, source):
    script = source / "references/style.md"
    script.chmod(0o644)
    folders.register(store, source, folder_id="tidy")
    first = snapshot_of(store, "tidy")
    script.chmod(0o755)

    row = folders.scan(store, "tidy")

    assert row is not None and row["number"] == 2
    assert json.loads(row["files_changed"]) == ["references/style.md"]
    assert is_executable(snapshot_of(store, "tidy") / "references/style.md")
    assert not is_executable(first / "references/style.md")


def test_scan_records_nothing_when_a_subfolder_is_unreadable(store, source, lock):
    folders.register(store, source, folder_id="tidy")
    lock(source / "references")
    with pytest.raises((OSError, ValueError)):
        folders.scan(store, "tidy")
    assert len(versions(store, "tidy")) == 1


@pytest.mark.parametrize(
    "alter",
    [
        pytest.param(lambda d: (d / "SKILL.md").write_text("tampered"), id="edited"),
        pytest.param(lambda d: (d / "assets/logo.bin").unlink(), id="file-missing"),
        pytest.param(lambda d: (d / "extra.md").write_text("x"), id="file-added"),
    ],
)
def test_scan_refuses_to_reuse_an_altered_snapshot(store, source, alter):
    folders.register(store, source, folder_id="tidy")
    first = snapshot_of(store, "tidy")
    (source / "SKILL.md").write_text(SKILL + "More.\n")
    folders.scan(store, "tidy")
    alter(first)
    (source / "SKILL.md").write_text(SKILL)  # back to the contents of version 1

    with pytest.raises((OSError, ValueError, RuntimeError)):
        folders.scan(store, "tidy")
    assert len(versions(store, "tidy")) == 2


def test_scan_survives_a_source_folder_that_is_gone(store, source):
    folders.register(store, source, folder_id="tidy")
    shutil.rmtree(source)
    assert folders.scan(store, "tidy") is None
    assert len(versions(store, "tidy")) == 1


# --- describe


def test_describe_gl_reconciler():
    found = folders.describe(SAMPLES / "gl-reconciler/folder")
    assert (found["layout"], found["name"]) == ("plugin", "gl-reconciler")
    assert found["description"] == "Finds breaks, traces root cause, routes for sign-off"
    assert {s["name"]: s["path"] for s in found["skills"]} == {
        name: f"skills/{name}/SKILL.md" for name in ("audit-xls", "break-trace", "gl-recon", "xlsx-author")
    }
    assert all(s["description"] for s in found["skills"])
    [agent] = found["agents"]
    assert (agent["name"], agent["path"]) == ("gl-reconciler", "agents/gl-reconciler.md")
    assert agent["description"].startswith("Reconciles general ledger to subledger")
    assert agent["tools"] == ["Read", "Grep", "Glob", "mcp__internal-gl__*", "mcp__subledger__*"]


def test_describe_kyc_screener():
    found = folders.describe(SAMPLES / "kyc-screener/folder")
    assert (found["layout"], found["name"]) == ("plugin", "kyc-screener")
    assert {s["name"] for s in found["skills"]} == {"kyc-doc-parse", "kyc-rules", "xlsx-author"}
    [agent] = found["agents"]
    assert agent["name"] == "kyc-screener"
    assert agent["tools"] == ["Read", "Grep", "Glob", "mcp__screening__*"]


@pytest.mark.parametrize(
    "sample, name, description",
    [
        ("dbt-model", "using-dbt-for-analytics-engineering", "Builds and modifies dbt models"),
        ("review-contract", "review-contract", "Review a contract against your organization's negotiation playbook"),
    ],
)
def test_describe_a_bare_skill_takes_its_name_from_the_frontmatter(sample, name, description):
    found = folders.describe(SAMPLES / sample / "folder")
    assert (found["layout"], found["name"]) == ("skill", name)
    assert found["description"].startswith(description)
    assert [(s["name"], s["path"]) for s in found["skills"]] == [(name, "SKILL.md")]
    assert found["agents"] == []


@pytest.mark.parametrize("filename", ["CLAUDE.md", "AGENTS.md", "notes.txt"])
def test_describe_anything_else_is_a_workspace(tmp_path, filename):
    root = make_tree(tmp_path / "work", {filename: "Hello.\n"})
    assert folders.describe(root)["layout"] == "workspace"


@pytest.mark.parametrize(
    "skill_md",
    [
        pytest.param("---\nname: [unclosed\n---\nBody\n", id="invalid-yaml"),
        pytest.param("---\nname: never-closed\n", id="no-end-marker"),
        pytest.param("---\n- a\n- list\n---\nBody\n", id="not-a-mapping"),
        pytest.param("# No frontmatter\n", id="none"),
        pytest.param(b"---\nname: \xff\xfe\n---\n", id="not-utf8"),
    ],
)
def test_broken_frontmatter_still_describes_the_skill(tmp_path, skill_md):
    found = folders.describe(make_tree(tmp_path / "odd", {"SKILL.md": skill_md}))
    assert found["layout"] == "skill"
    assert [s["path"] for s in found["skills"]] == ["SKILL.md"]


# --- files and read_file


def test_files_lists_relative_paths_without_junk(source):
    make_tree(source, {".git/HEAD": "x", ".DS_Store": "x", "scripts/__pycache__/a.pyc": "x"})
    assert sorted(folders.files(source)) == ["SKILL.md", "assets/logo.bin", "references/style.md"]


def test_read_file_returns_the_exact_bytes(source):
    assert folders.read_file(source, "assets/logo.bin") == b"\x00\xff\x10"


@pytest.mark.parametrize("rel", ["../secret.txt", "references/../../secret.txt", "{outside}/secret.txt", "link.txt"])
def test_read_file_refuses_to_leave_the_folder(source, tmp_path, rel):
    make_tree(tmp_path, {"secret.txt": "secret"})
    (source / "link.txt").symlink_to(tmp_path / "secret.txt")
    with pytest.raises(ValueError):
        folders.read_file(source, rel.format(outside=tmp_path))


# --- config and lookups

FOLDER_YAML = """\
id: tidy
title: Tidy notes
stages:
  - {id: pull, title: Pull, match: {tools: ["mcp__notes__*"]}}
tools:
  notes:
    get: {description: Get notes, answer: {table: notes}}
env: {MODE: "test"}
"""


def test_load_config_reads_folder_yaml(tmp_path):
    make_tree(tmp_path / "sample", {"folder.yaml": FOLDER_YAML})
    assert folders.load_config(tmp_path / "sample") == {
        "id": "tidy",
        "title": "Tidy notes",
        "stages": [{"id": "pull", "title": "Pull", "match": {"tools": ["mcp__notes__*"]}}],
        "tools": {"notes": {"get": {"description": "Get notes", "answer": {"table": "notes"}}}},
        "env": {"MODE": "test"},
    }


def test_load_config_without_folder_yaml_is_empty(tmp_path):
    assert folders.load_config(tmp_path) == {}


def test_config_is_stored_with_the_folder(tmp_path, source):
    config = {"stages": [{"id": "pull", "title": "Pull"}], "env": {"MODE": "test"}}
    folders.register(Store(tmp_path / "data"), source, folder_id="tidy", config=config)
    assert folders.get(Store(tmp_path / "data"), "tidy")["config"] == config


def test_list_all_returns_every_registered_folder(store, tmp_path):
    for name in ("one", "two"):
        folders.register(store, make_tree(tmp_path / name, {"SKILL.md": SKILL}), folder_id=name)
    assert {row["id"] for row in folders.list_all(store)} == {"one", "two"}
