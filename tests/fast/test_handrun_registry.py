"""The list of registered folders that the hook reads. The hook can't open the database: it has no evalcore."""

import hashlib
import json
import shutil

import pytest
from handrun_kit import away_from_real_claude, make_plugin, make_skill, skill_text  # noqa: F401 (a fixture)
from sample_folder import load, write

from evalcore import folders


@pytest.fixture
def registry():
    return load("evalcore.handrun.registry")


def entries(store):
    path = store.dir / "registry.json"
    assert path.is_file(), "no registry.json was written"
    return json.loads(path.read_text())


def sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()


def test_an_entry_has_what_the_hook_needs_to_recognise_a_folder(store, registry, tmp_path):
    source = make_plugin(tmp_path / "somewhere", skills=("break-trace", "gl-recon"), body="Trace it.")
    folders.register(store, source, folder_id="ledger", title="Reconcile the ledger")

    path = registry.write(store)

    assert path == store.dir / "registry.json"
    assert entries(store) == [
        {
            "folder_id": "ledger",
            "path": str(source),
            "plugin_name": "gl-reconciler",  # what Claude Code calls it: not the title, not the directory
            "skills": ["break-trace", "gl-recon"],
            "agents": ["gl-reconciler"],
            "skill_hashes": {
                "break-trace": [sha256(skill_text("break-trace", "Trace it."))],
                "gl-recon": [sha256(skill_text("gl-recon", "Trace it."))],
            },
        }
    ]


def test_a_folder_that_is_not_a_plugin_has_no_plugin_name(store, registry, tmp_path):
    folders.register(store, make_skill(tmp_path / "gl-recon"), folder_id="bare")
    registry.write(store)

    [entry] = entries(store)
    assert (entry["plugin_name"], entry["skills"], entry["agents"]) == (None, ["gl-recon"], [])


def test_registering_a_folder_updates_the_list(store, registry, tmp_path):
    folders.register(store, make_plugin(tmp_path / "a", name="a"), folder_id="a")
    folders.register(store, make_plugin(tmp_path / "b", name="b"), folder_id="b")

    assert sorted(entry["folder_id"] for entry in entries(store)) == ["a", "b"]


def test_scanning_a_changed_folder_adds_its_new_contents_and_keeps_the_old(store, registry, tmp_path):
    source = make_plugin(tmp_path / "a", body="Old.")
    folders.register(store, source, folder_id="a")
    write(source / "skills" / "gl-recon" / "SKILL.md", skill_text(body="New."))
    write(source / "skills" / "extra" / "SKILL.md", skill_text("extra"))

    folders.scan(store, "a")

    [entry] = entries(store)
    assert entry["skills"] == ["extra", "gl-recon"]
    # An installed copy may be older than the registered folder.
    assert set(entry["skill_hashes"]["gl-recon"]) == {sha256(skill_text(body="Old.")), sha256(skill_text(body="New."))}


def test_a_folder_that_was_deleted_stays_recognisable(store, registry, tmp_path):
    source = make_plugin(tmp_path / "a")
    folders.register(store, source, folder_id="a")
    before = entries(store)
    shutil.rmtree(source)

    registry.write(store)

    assert entries(store) == before


def test_a_hook_that_is_reading_the_list_never_sees_half_of_a_new_one(store, registry, tmp_path):
    folders.register(store, make_plugin(tmp_path / "a", name="a"), folder_id="a")
    old = (store.dir / "registry.json").read_text()

    with open(store.dir / "registry.json") as reader:
        folders.register(store, make_plugin(tmp_path / "b", name="b"), folder_id="b")
        assert reader.read() == old

    assert len(entries(store)) == 2
    assert [p.name for p in store.dir.iterdir() if "registry" in p.name] == ["registry.json"]
