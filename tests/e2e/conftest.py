"""The end-to-end suite: a real browser and the real `evalcore serve`, with a fake `claude`.

    uv run pytest tests/e2e -m e2e

It uses no subscription and no network. Everything is in pytest's temporary folder, but for one screenshot per scenario
in test-results/e2e/.
"""

import os
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SCREENSHOTS = REPO / "test-results" / "e2e"
sys.path[:0] = [str(HERE), str(HERE.parent / "fast")]

shared = Path(f"/tmp/claude-{os.getuid()}").resolve()
if Path(tempfile.gettempdir()).resolve().is_relative_to(shared):  # inside a Claude session; no run may work there
    os.environ["TMPDIR"] = tempfile.tempdir = os.confstr(65537)  # DARWIN_USER_TEMP_DIR

from evalcore_app import App  # noqa: E402
from parts import HAIKU, OPUS, three_tests  # noqa: E402
from person import Person  # noqa: E402


def pytest_configure(config):
    # The browser plugin empties its folder at every start, and by default that is all of test-results/.
    config.option.output = str(REPO / "test-results" / "playwright")


def pytest_collection_modifyitems(config, items):
    if "e2e" in config.option.markexpr:
        return
    for item in items:
        if HERE in item.path.parents:
            item.add_marker(pytest.mark.skip(reason="opens a browser; run with -m e2e"))


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    return {**browser_context_args, "viewport": {"width": 1280, "height": 900}}


@pytest.fixture
def make_app(tmp_path):
    made = []

    def make(data_of=None):
        made.append(App(tmp_path / f"app {len(made) + 1}", data_of))
        return made[-1]

    yield make
    for app in made:
        app.clean_up()


@pytest.fixture
def app(make_app):
    """Not started yet, without folders."""
    return make_app()


@pytest.fixture(scope="session")
def finished_app(tmp_path_factory):
    """A closed app with the results of three tests on two models, 3 tries each. Scenarios start from a copy."""
    from evalcore import folders, jobs

    app = App(tmp_path_factory.mktemp("finished"))
    try:
        app.add_folder("gl-reconciler", approved=("five-breaks", "clean-day", "asked-to-post"))
        app.claude_plays(three_tests())
        version = folders.current_version(app.store, "gl-reconciler")["id"]
        approved = [row["id"] for row in app.store.all("SELECT id FROM cases WHERE status = 'approved'")]
        batch = jobs.start_batch(app.store, "gl-reconciler", version, approved, [HAIKU, OPUS], 3, "all")
        app.start()
        wait_until_done(app, batch)
        app.close()
        yield app
    finally:
        app.clean_up()


def wait_until_done(app, batch):
    from sample_folder import wait_for

    from evalcore import jobs

    wait_for(lambda: jobs.progress(app.store, batch)["status"] == "done", "the first results are there", 90)


@pytest.fixture
def app_with_results(make_app, finished_app):
    app = make_app(data_of=finished_app)
    app.claude_plays(three_tests())
    return app


@pytest.fixture
def person_at(new_context, request):
    """`person_at(app)`: somebody with a new browser window. At the end the browser must not have complained."""
    people = []

    def sit_down(app, **options):
        people.append(Person(new_context(**options).new_page(), app))
        return people[-1]

    yield sit_down
    for person in people:
        person.may_have_trouble = True  # from here on it is only closing
    troubles = [trouble for person in people for trouble in person.troubles]
    assert not troubles, "the browser complained:\n" + "\n".join(troubles)


@pytest.fixture
def picture(request):
    """`picture(person)` at the end of a scenario: the evidence for docs/DONE.md."""

    def take(person, name=None):
        SCREENSHOTS.mkdir(parents=True, exist_ok=True)
        person.page.screenshot(path=SCREENSHOTS / f"{name or request.node.originalname[5:]}.png", full_page=True)

    return take
