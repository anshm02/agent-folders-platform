import sys

import pytest
from fake_programs import real_program
from grading_kit import ai, lab  # noqa: F401 (fixtures)
from sample_folder import sample  # noqa: F401 (a fixture)
from ui_kit import acting, desk  # noqa: F401 (fixtures)
from web_kit import grader_versions, site  # noqa: F401 (fixtures)

started = []


def note_programs(event, args):
    if event == "subprocess.Popen":
        started.append(real_program(args[0], args[2]))


sys.addaudithook(note_programs)


@pytest.fixture(autouse=True)
def no_new_executables(tmp_path_factory):
    """Starting a new executable makes a test slow and flaky on macOS. See fake_programs.py."""
    started.clear()
    yield
    made_in = tmp_path_factory.getbasetemp().resolve()
    new = [str(program) for program in started if program and program.is_relative_to(made_in)]
    assert not new, f"use a program from fake_programs.py, not a new executable: {new}"


@pytest.fixture
def store(tmp_path):
    from evalcore.store import Store

    return Store(tmp_path / "data")
