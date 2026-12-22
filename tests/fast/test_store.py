import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from evalcore.store import Store

# The tables in docs/DESIGN.md. Extra columns are fine; missing ones are not.
TABLES = {
    "folders": "id name path description layout created_at",
    "folder_versions": "id folder_id number hash created_at note files_changed",
    "cases": "id folder_id slug status source source_ref current_version approved_by approved_at",
    "case_versions": "case_id version doc_json hash created_at",
    "batches": "id folder_id version_id models_json tries selection status created_at finished_at error",
    "runs": "id batch_id folder_id version_id case_id case_version model try_no kind status started_at "
    "duration_ms cost_usd tokens_in tokens_out cli_version final_text error session_id title",
    "grades": "id run_id criterion_id kind verdict reason evidence_json stage grader_version created_at is_current",
    "reviews": "id grade_id run_id criterion_id ai_verdict human_verdict agrees why created_at",
    "failure_summaries": "run_id context task action result grader_version",
}


def add_folder(store, folder_id):
    store.execute(
        "INSERT INTO folders (id, name, path, description, layout, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (folder_id, folder_id, f"/src/{folder_id}", "", "skill", "2026-12-21T00:00:00Z"),
    )


def folder_ids(store):
    return {row["id"] for row in store.all("SELECT id FROM folders")}


def test_creates_the_data_directory_and_database_file(tmp_path):
    data = tmp_path / "not" / "there" / "yet"
    Store(data)
    assert (data / "evalcore.db").is_file()


@pytest.mark.parametrize("table", TABLES)
def test_table_has_the_designed_columns(store, table):
    columns = {row["name"] for row in store.all(f"PRAGMA table_info({table})")}
    assert set(TABLES[table].split()) <= columns


def test_reopening_keeps_data(tmp_path):
    add_folder(Store(tmp_path / "data"), "kept")
    assert folder_ids(Store(tmp_path / "data")) == {"kept"}


def test_one_returns_a_dict_or_none(store):
    add_folder(store, "a")
    assert store.one("SELECT id, layout FROM folders WHERE id = ?", ("a",)) == {"id": "a", "layout": "skill"}
    assert store.one("SELECT id FROM folders WHERE id = ?", ("missing",)) is None


def test_all_returns_dicts_in_query_order(store):
    for folder_id in ("b", "a"):
        add_folder(store, folder_id)
    assert store.all("SELECT id FROM folders ORDER BY id") == [{"id": "a"}, {"id": "b"}]
    assert store.all("SELECT id FROM folders WHERE id = ?", ("missing",)) == []


def test_transaction_commits_everything_on_success(tmp_path):
    store = Store(tmp_path / "data")
    with store.transaction():
        add_folder(store, "a")
        add_folder(store, "b")
    assert folder_ids(Store(tmp_path / "data")) == {"a", "b"}


def test_transaction_rolls_back_everything_and_reraises(store):
    add_folder(store, "before")
    with pytest.raises(sqlite3.IntegrityError):
        with store.transaction():
            add_folder(store, "during")
            add_folder(store, "before")  # duplicate id
    assert folder_ids(store) == {"before"}
    add_folder(store, "after")  # the store is still usable
    assert folder_ids(store) == {"before", "after"}


def test_concurrent_writes_from_eight_threads_all_land(tmp_path):
    store = Store(tmp_path / "data")
    barrier = threading.Barrier(8)

    def write(thread):
        barrier.wait(timeout=10)
        for n in range(25):
            add_folder(store, f"{thread}-{n}")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(write, range(8)))  # list() re-raises any error from a thread

    expected = {f"{thread}-{n}" for thread in range(8) for n in range(25)}
    assert folder_ids(Store(tmp_path / "data")) == expected


def test_eight_threads_can_open_the_same_fresh_directory_at_once(tmp_path):
    for round_no in range(20):
        data = tmp_path / f"data-{round_no}"
        barrier = threading.Barrier(8)

        def open_and_write(thread, data=data, barrier=barrier):
            barrier.wait(timeout=10)
            add_folder(Store(data), f"t{thread}")

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(open_and_write, range(8)))
        assert folder_ids(Store(data)) == {f"t{thread}" for thread in range(8)}


def test_rollback_in_one_thread_does_not_lose_another_threads_write(store):
    other = threading.Thread(target=add_folder, args=(store, "other-thread"))
    with pytest.raises(RuntimeError):
        with store.transaction():
            add_folder(store, "rolled-back")
            other.start()
            other.join(timeout=0.3)  # it may write now or wait for us; both are fine
            raise RuntimeError
    other.join(timeout=10)
    assert folder_ids(store) == {"other-thread"}


def test_path_points_inside_the_data_directory(store, tmp_path):
    assert store.path("runs", "r1", "raw.jsonl") == tmp_path / "data" / "runs" / "r1" / "raw.jsonl"


@pytest.mark.parametrize(
    "parts",
    [("..", "x"), ("runs", "../../x"), ("/etc/passwd",), ("runs", "/etc/passwd"), ("../data-sibling/x",)],
)
def test_path_refuses_to_escape_the_data_directory(store, parts):
    with pytest.raises(ValueError):
        store.path(*parts)
