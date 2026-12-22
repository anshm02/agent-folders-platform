"""background: work that a page starts is tied to its row in the database.

A page starts it inside the transaction of its form. If that is rolled back, nobody would know of the work, and it
would use the subscription for nothing.
"""

import threading

import pytest
from sample_folder import wait_for

from evalcore import background, web
from evalcore.store import Store

PLACE, TASK = "a page", "Counting"
A_WHILE_S = 0.3  # far longer than a thread needs to start


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "data")


def ended(store, job_id):
    return wait_for(lambda: (job := background.get(store, job_id))["state"] != "working" and job, "the work ends")


def test_work_starts_once_its_row_is_committed(store):
    other, seen, has_begun = Store(store.dir), [], threading.Event()

    def work():
        seen.append(background.latest(other, PLACE))
        has_begun.set()
        return {"n": 1}

    with store.transaction():
        job_id = background.start(store, PLACE, TASK, work)
        assert not has_begun.wait(A_WHILE_S), "it began although its row may still be rolled back"

    assert has_begun.wait(5), "it never began"
    assert (seen[0]["id"], seen[0]["state"]) == (job_id, "working"), "another connection doesn't know of it"
    assert (ended(store, job_id)["state"], background.get(store, job_id)["result"]) == ("done", {"n": 1})


def test_work_whose_row_was_rolled_back_never_starts(store):
    has_begun = threading.Event()

    with pytest.raises(ZeroDivisionError), store.transaction():
        background.start(store, PLACE, TASK, has_begun.set)
        raise ZeroDivisionError

    assert not has_begun.wait(A_WHILE_S), "it runs although nobody can know of it"
    assert background.latest(store, PLACE) is None
    again = background.start(store, PLACE, TASK, lambda: {"n": 2})
    assert ended(store, again)["result"] == {"n": 2}, "the place is free for the next one"


@pytest.fixture
def opens_again(store):
    """Whatever comes of the test: the others of this process need the work in the background."""
    yield
    web.create_app(store)


def test_after_the_end_nothing_starts_until_the_app_is_opened_again(store, opens_again):
    has_begun = threading.Event()
    background.stop()
    threads = set(threading.enumerate())

    late = background.start(store, PLACE, TASK, has_begun.set)

    assert not has_begun.wait(A_WHILE_S) and set(threading.enumerate()) <= threads
    assert background.get(store, late)["state"] == "interrupted"
    assert background.latest(Store(store.dir), PLACE)["state"] == "interrupted", "another process sees it too"
    web.create_app(store)
    again = background.start(store, PLACE, TASK, lambda: {"n": 3})
    assert ended(store, again)["result"] == {"n": 3}
    assert not has_begun.is_set()


def test_the_end_comes_before_the_commit(store, opens_again):
    has_begun = threading.Event()

    with store.transaction():
        late = background.start(store, PLACE, TASK, has_begun.set)
        background.stop()

    assert not has_begun.wait(A_WHILE_S)
    assert background.get(store, late)["state"] == "interrupted"
