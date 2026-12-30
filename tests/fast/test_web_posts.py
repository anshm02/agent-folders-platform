"""web-write: attacks on the posts, and what holds for every form. Hooks and field names: test_web_start.py.

A website that you visit can send a form to 127.0.0.1. It can't choose the `Origin` that the browser adds, so a post
counts only with our own address there, or in `Referer` if there is no `Origin`. "Our own" is the address that the
request itself went to, port included: another program on this computer is somebody else.

`FORMS` has every form of the app. test_every_form_is_known finds a form that is missing there.
"""

import contextlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

import httpx
import pytest
from form_kit import OWN, Form, job_states, opened, settled, snapshot
from grading_kit import CAUSE, QUEUED, USED, WROTE_REPORT, failed
from sample_folder import MODEL, wait_for
from test_drafting import draft, drafts
from test_serve import CODE, SOON_S, is_alive
from test_web_safety import EVIL, SHOWN, check_markup, pages_of
from web_kit import FOLDER, HOME, Page, Site, says, says_not, story, words

import evalcore
from evalcore import background, cases, web

TESTS, DRAFTS = f"{FOLDER}/tests", f"{FOLDER}/drafts"
TEST_PAGE = f"{TESTS}/november?model={MODEL}&version=1&try=1"


@pytest.fixture
def busy(site, grader_versions):
    """A site where every form can be sent."""
    story(site)
    site.batch({site.lab.case("fees", title="The fees case"): [failed()]})
    site.batch({site.lab.case("waiting", title="The waiting case"): [QUEUED]})
    site.lab.sample.add_case("a-draft", approved=False, title="A draft")
    site.session = f"/runs/{site.lab.finished_hand_run('Reconcile Monday.')}"
    return site


def in_first(site, address, around, hook):
    page = site.get(address)
    found = [one for one in page.hooks(around) if one.hooks(hook)]
    assert found, f'no data-test="{around}" on {address} has a data-test="{hook}"'
    return Form(site, page, hook, inside=found[0])


def on(address, hook):
    return lambda site: Form(site, site.get(address), hook)


FORMS = {
    "run-form": lambda site: opened(site, TESTS, "run-tests", "run-form").fill(models=[MODEL]),
    "cancel": on(TESTS, "cancel"),
    "look-for-changes": on(FOLDER, "look-for-changes"),
    "draft-form": lambda site: opened(site, TESTS, "add-tests", "draft-form"),
    "approve": on(DRAFTS, "approve"),
    "delete-draft": on(DRAFTS, "delete-draft"),
    "approve-all": on(DRAFTS, "approve-all"),
    "approve-and-run": lambda site: Form(site, site.get(DRAFTS), "approve-and-run").fill(models=[MODEL]),
    "test-form": lambda site: opened(site, f"{TESTS}/fees", "edit-test", "test-form").fill(title="Changed"),
    "review-form": lambda site: in_first(site, TEST_PAGE, "criterion", "review-form").fill(why="Because."),
    "check-grade": lambda site: in_first(site, "/grader", "to-check", "check-grade").fill(why="Because."),
    "check-form": lambda site: Form(site, site.get(site.session), "check-form"),
    "make-checks": lambda site: Form(site, site.get(site.session), "make-checks"),
    "turn-into-test": lambda site: Form(site, site.get(site.session), "turn-into-test").fill(with_checks=[]),
    "regrade-form": on(TEST_PAGE, "regrade-form"),
}
BUTTON = {"check-grade": "wrong"}
USES_CLAUDE = ["run-form", "draft-form", "approve-and-run", "check-form", "make-checks", "turn-into-test",
               "regrade-form"]  # fmt: skip

STRANGERS = {
    "nobody": {},
    "a website": {"origin": "https://evil.example"},
    "a hidden origin": {"origin": "null"},
    "an empty origin": {"origin": ""},
    "another program here": {"origin": "http://127.0.0.1:9999"},
    "another name of this computer": {"origin": "http://localhost:8300"},
    "another scheme": {"origin": "https://127.0.0.1:8300"},
    "a name like ours": {"origin": "http://127.0.0.1:8300.evil.example"},
    "a website by its referer": {"referer": "https://evil.example/127.0.0.1:8300/"},
    "a referer like ours": {"referer": "http://127.0.0.1:8300@evil.example/"},
    "a website with our referer": {"origin": "https://evil.example", "referer": f"{HOME}/"},
}


# --- who may post -------------------------------------------------------------------------


@pytest.mark.parametrize("name", FORMS)
def test_a_post_from_elsewhere_is_refused(busy, ai, name):
    form = FORMS[name](busy)
    before = snapshot(busy.store)

    for who, headers in STRANGERS.items():
        response = form.send(BUTTON.get(name), headers=headers)
        assert response.status_code == 403, f"{who} got {response.status_code}"
        says(Page(response), words(r"page|site|address"))
        says_not(Page(response), "Traceback", "null", "evil")

    assert snapshot(busy.store) == before and not ai.calls
    settled(busy, form.landing(form.send(BUTTON.get(name), headers=OWN)))


@pytest.mark.parametrize("headers", [
    {"referer": f"{HOME}{TESTS}"}, {"origin": HOME, "referer": f"{HOME}/"},
    {"host": "localhost:8300", "origin": "http://localhost:8300"}, {"host": "127.0.0.1", "origin": "http://127.0.0.1"},
])  # fmt: skip
def test_a_post_from_our_own_pages_is_accepted(busy, headers):
    response = FORMS["cancel"](busy).send(headers=headers)
    assert response.status_code == 303
    assert busy.store.one("SELECT status FROM batches ORDER BY id DESC")["status"] == "cancelled"


def test_a_name_that_was_pointed_at_this_computer_can_not_post(busy):
    """DNS rebinding: the origin then is the host, but neither is ours."""
    form, before = FORMS["cancel"](busy), snapshot(busy.store)
    for host in ("evil.example", "evil.example:8300", "127.0.0.1.evil.example:8300"):
        response = form.send(headers={"host": host, "origin": f"http://{host}"})
        assert 400 <= response.status_code < 500
    assert snapshot(busy.store) == before


@pytest.mark.parametrize("address", ["/", TESTS, DRAFTS, "/grader", TEST_PAGE])
def test_browsers_send_our_address_with_a_form(busy, address):
    """With `no-referrer`, browsers send `Origin: null` and no `Referer`, so our own forms would be refused."""
    policy = busy.client.get(address).headers.get("referrer-policy")
    assert policy == "same-origin", f"{policy!r}: it must give other sites nothing, and our own forms our address"


@pytest.mark.parametrize("name", FORMS)
def test_opening_the_address_of_a_post_changes_nothing(busy, ai, name):
    """Links, previews and images are fetched with GET, from any website."""
    method, address, fields, _ = FORMS[name](busy).request(BUTTON.get(name))
    assert method == "post"
    before = snapshot(busy.store)

    for query in ("", f"?{urlencode(fields)}"):
        response = busy.client.get(address.partition("?")[0] + query)
        assert response.status_code < 500

    assert snapshot(busy.store) == before and not ai.calls


def test_every_form_is_known(busy):
    """So that the tests above cover all of them."""
    pages = pages_of(busy.crawl())

    found = {}
    for address, page in pages.items():
        for form in page.tags("form"):
            if form.attrs.get("method", "get").lower() == "post":
                assert form.attrs.get("data-test"), f"a form without a hook on {address}"
                found[form.attrs["data-test"]] = address
                target = urlsplit(urljoin(page.address, form.attrs.get("action") or page.address))
                assert f"{target.scheme}://{target.netloc}" == HOME, f"{address} sends to {target.netloc}"
    assert set(found) == set(FORMS)


def test_opening_pages_with_forms_changes_nothing(busy, ai):
    busy.get("/")
    before = snapshot(busy.store)
    pages = pages_of(busy.crawl())
    assert sum(len(page.tags("form")) for page in pages.values()) >= len(FORMS)
    assert snapshot(busy.store) == before and not ai.calls


@pytest.mark.parametrize("name", USES_CLAUDE)
def test_what_uses_the_subscription_says_so(busy, name):
    says(FORMS[name](busy), "subscription")


# --- what is typed ------------------------------------------------------------------------


def test_markup_in_a_refused_test_stays_text(busy):
    form = FORMS["test-form"](busy)
    form.fill(title=EVIL, prompt=f"</textarea>{EVIL}", expected=EVIL, tools=EVIL, tries=EVIL)
    form.fill({"criterion-1-text": EVIL, "criterion-1-settings": f"any_of: [\n{EVIL}"})

    again = form.refused()

    check_markup("the refused form", again.page)
    assert again.value("title") == EVIL


def test_markup_in_a_saved_test_stays_text_on_every_page(busy):
    form = FORMS["test-form"](busy)
    form.fill({"criterion-1-text": EVIL}, title=EVIL, prompt=f"</textarea>{EVIL}", expected=EVIL).submit()
    review = in_first(busy, TEST_PAGE, "criterion", "review-form")
    review.fill(why=EVIL).submit()

    pages = pages_of(busy.crawl())

    for address, page in pages.items():
        check_markup(address, page)
    says(pages[f"{TESTS}/fees/edit"], SHOWN)
    says(busy.get(TEST_PAGE), SHOWN)


@pytest.mark.parametrize("name, field", [("run-form", "tries"), ("draft-form", "n")])
def test_markup_in_a_number_stays_text(busy, name, field):
    page = Page(FORMS[name](busy).forge({field: EVIL}).send())
    assert 400 <= page.status < 500
    check_markup(name, page)


def test_a_large_test_can_be_saved(site):
    """Ten thousand rows of a bank statement."""
    statement = "2026-11-30,Wire fee,25.00\n" * 10_000
    files = [{"path": "inputs/statement.csv", **cases.add_file(site.store, "statement.csv", b"date,text,amount\n")}]
    site.lab.case("november", [USED, WROTE_REPORT, CAUSE], files=files)

    form = opened(site, f"{TESTS}/november", "edit-test", "test-form")
    form.fill({"file-1-text": statement}).submit()

    doc = cases.find(site.store, "gl-reconciler", "november")["doc"]
    path = cases.resolve_files(site.store, doc, site.version_dir())["inputs/statement.csv"]
    assert path.read_text() == statement


@pytest.mark.parametrize("is_chunked", [False, True], ids=["with its length", "without a length"])
def test_a_post_without_end_is_refused(busy, is_chunked):
    _, address, fields, _ = FORMS["test-form"](busy).request()
    before = snapshot(busy.store)
    start, piece = urlencode(fields).encode() + b"&prompt=", b"x" * 1_000_000
    pieces = [start, *[piece] * 60]
    headers = {**OWN, "content-type": "application/x-www-form-urlencoded"}

    body = iter(pieces) if is_chunked else b"".join(pieces)
    response = busy.client.post(address, headers=headers, content=body, follow_redirects=False)

    assert response.status_code == 413
    says(Page(response), words("too (large|big|long|much)"))
    assert snapshot(busy.store) == before


@pytest.mark.parametrize("body, kind", [
    (b"", "application/x-www-form-urlencoded"), (b'{"title": 1}', "application/json"),
    (b"\xff\xfe%zz&=&title=%ff", "application/x-www-form-urlencoded"),
    (b"--x\r\nbroken", "multipart/form-data; boundary=y"),
], ids=["nothing", "json", "no text", "a broken upload"])  # fmt: skip
@pytest.mark.parametrize("name", ["run-form", "test-form", "review-form", "draft-form", "check-form"])
def test_a_post_that_no_form_sends_is_refused(busy, ai, name, body, kind):
    _, address, _, _ = FORMS[name](busy).request()
    before = snapshot(busy.store)
    response = busy.client.post(address, headers={**OWN, "content-type": kind}, content=body, follow_redirects=False)
    assert 400 <= response.status_code < 500
    assert snapshot(busy.store) == before and not ai.calls


# --- sent before, with something else in it ------------------------------------------------


def turn(site, with_checks):
    form = Form(site, site.get(site.session), "turn-into-test")
    return form.fill(with_checks=form.choices("with_checks") if with_checks else [])


def drafted(site, n):
    return opened(site, TESTS, "add-tests", "draft-form").fill(n=n)


def approve_and_run(site, tries):
    site.lab.sample.add_case("raw", approved=False, title="Not ready", expected=f"{cases.TO_BE_CHECKED} Later.")
    return Form(site, site.get(DRAFTS), "approve-and-run").fill(models=[MODEL], tries=tries)


# The form as it is sent first, and what is changed after the browser's Back.
SENT_BEFORE = {
    "turn-into-test": (lambda site: turn(site, with_checks=False), {}),
    "approve-and-run": (lambda site: approve_and_run(site, 1), {"tries": 2}),
    "draft-form": (lambda site: drafted(site, 1), {"n": 2}),
}


@pytest.mark.parametrize("name", SENT_BEFORE)
def test_a_form_that_was_sent_before_can_only_be_filled_in_again(busy, ai, name):
    """What would be sent may use the subscription, and the page can't show it. So one goes back and chooses again."""
    ai.answers(drafts(draft()))
    fill, change = SENT_BEFORE[name]
    form = fill(busy)
    settled(busy, form.landing(form.send()))
    if name == "turn-into-test":
        change = {"with_checks": form.choices("with_checks")}
    asked, before = len(ai.calls), snapshot(busy.store)

    response = form.fill(change).send()

    assert 400 <= response.status_code < 500
    page = Page(response)
    says(page, words(r"already (been )?sent|sent (already|before|once)"))
    says(page, words(r"nothing (was|has been|is) (done|started|stored|changed)|(wasn't|was not) done"))
    assert not page.tags("form", "button", "input", "textarea", "select"), "it can be sent, or holds what was typed"
    back = {urlsplit(urljoin(page.address, href)).path for _, href in page.links}
    places = {urlsplit(form.page.address).path} | ({f"{FOLDER}/run-tests"} if name == "approve-and-run" else set())
    assert back & places, f"no link to {places}, only {back}"
    assert snapshot(busy.store) == before and len(ai.calls) == asked


# --- closing the window -------------------------------------------------------------------


@contextlib.contextmanager
def drafting_server(site, ai, tmp_path):
    """`evalcore serve`, asked for a draft in its page. Yields (the server, the pid of the model, what it complains)."""
    ai.answers(drafts(draft(), sleep_s=120))
    env = {
        "HOME": str(tmp_path), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": str(tmp_path),
        "PYTHONPATH": str(Path(evalcore.__file__).parents[1]), "PYTHONDONTWRITEBYTECODE": "1",
        "EVALCORE_DATA": str(site.store.dir), "EVALCORE_CLAUDE_BIN": str(ai.binary),
    }  # fmt: skip
    out, err = tmp_path / "serve.out", tmp_path / "serve.err"
    with open(out, "wb") as said, open(err, "wb") as problems:
        server = subprocess.Popen(
            [sys.executable, "-c", CODE, "serve", "--workbench", "--no-open", "--port", "0"], env=env, cwd=tmp_path,
            stdin=subprocess.DEVNULL, stdout=said, stderr=problems, start_new_session=True,
        )  # fmt: skip
    try:
        address = wait_for(lambda: words(r"http://127\.0\.0\.1:\d+").search(out.read_text()), "the address", SOON_S)[0]
        real = Site(site.store)
        with httpx.Client(base_url=address, timeout=SOON_S) as real._client:
            response = opened(real, TESTS, "add-tests", "draft-form").send(headers={"origin": address})
            assert response.status_code == 303, response.text[:500]
            [asked] = wait_for(lambda: ai.calls, "the model is asked", SOON_S)
        yield server, asked["pid"], err
    finally:  # only what this test started
        if server.poll() is None:
            server.kill()
            server.wait()
        for call in ai.calls:
            if is_alive(call["pid"]):
                os.kill(call["pid"], signal.SIGKILL)


def check_stopped(site, server, model, err):
    server.wait(SOON_S)
    wait_for(lambda: not is_alive(model), "the model isn't asked any more", 5)
    page = site.get(DRAFTS)
    assert job_states(page) == ["interrupted"] and not page.hooks("draft")
    assert "Traceback" not in err.read_text(), err.read_text()[-2000:]


@pytest.mark.parametrize("how", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP], ids=lambda how: how.name)
def test_serve_stops_while_a_draft_is_written(site, ai, tmp_path, how):
    with drafting_server(site, ai, tmp_path) as (server, model, err):
        server.send_signal(how)
        check_stopped(site, server, model, err)


def test_what_a_page_starts_while_the_app_ends_does_not_run(site, ai):
    """A request can still be under way when everything that runs has been stopped."""
    ai.answers(drafts(draft()))
    form = opened(site, TESTS, "add-tests", "draft-form")
    try:
        background.stop()
        form.send()

        page = site.get(DRAFTS)
        assert job_states(page) == ["interrupted"] and not page.hooks("draft")
        assert not ai.calls
    finally:
        web.create_app(site.store)  # opens it again for the other tests of this process


@pytest.mark.parametrize("pause_s", [0, 0.05])
def test_pressing_ctrl_c_twice_leaves_nothing_behind(site, ai, tmp_path, pause_s):
    with drafting_server(site, ai, tmp_path) as (server, model, err):
        server.send_signal(signal.SIGINT)
        time.sleep(pause_s)
        server.send_signal(signal.SIGINT)
        check_stopped(site, server, model, err)
