"""Live tests spend the Claude subscription, so they run only when `-m live` is given, and never with `-n`.

    uv run pytest tests/live -m live -rs

15 tests, 11 agent runs on Haiku (4 isolation, 5 samples, 2 sessions of a person) and a start with an unknown model,
which is refused. Plus 8 to 14 short calls to Sonnet: 6 grades and up to 5 summaries for the samples, one grade, and
one or two for drafting. A few more if an answer or a quote has to be asked for again.

A skip proves nothing. `-rs` shows why a test was skipped: for a usage limit, with the time when it resets. Run the
suite again after that.
"""

import os
import tempfile
from pathlib import Path

import pytest
from live_kit import KEYS


def pytest_configure(config):
    if "live" in config.option.markexpr and getattr(config.option, "numprocesses", None):
        raise pytest.UsageError("Run the live suite without -n: it uses two runs at a time by itself")


def pytest_collection_modifyitems(config, items):
    if "live" in config.option.markexpr:
        return
    skip = pytest.mark.skip(reason="uses the Claude subscription; run with -m live")
    for item in items:
        if Path(__file__).parent in item.path.parents:
            item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def subscription_only():
    """No child process can bill an API account, whatever the shell has set."""
    with pytest.MonkeyPatch.context() as patch:
        for name in KEYS:
            patch.delenv(name, raising=False)
        yield


@pytest.fixture(scope="session", autouse=True)
def own_temp_folder():
    shared = Path(f"/tmp/claude-{os.getuid()}").resolve()
    if Path(tempfile.gettempdir()).resolve().is_relative_to(shared):
        pytest.exit(
            f"TMPDIR is in {shared}, which every run is kept out of. "
            'Start with: TMPDIR="$(getconf DARWIN_USER_TEMP_DIR)" uv run pytest tests/live -m live',
            returncode=4,
        )
