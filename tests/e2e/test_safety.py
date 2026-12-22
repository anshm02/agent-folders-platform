"""Scenario 10: other websites, planted scripts, and what the browser's console says."""

import re
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urljoin, urlsplit

import pytest
from parts import HAIKU, JUDGES, plays, take, three_tests
from person import words
from playwright.sync_api import expect

from evalcore import cases, folders

pytestmark = pytest.mark.e2e

LEDGER = "Reconcile the general ledger"
SCRIPT = "<script>window.planted = true</script>"
PICTURE = '<img src="http://planted.invalid/x.png" onerror="window.planted = true">'
PLANTED = f"{SCRIPT} {PICTURE} [click](javascript:window.planted=true) ![x](http://planted.invalid/y.png)"


# --- another website ----------------------------------------------------------------------


@contextmanager
def website(html):
    """Another site on this computer, which the browser can open. Gives its address."""

    class Answer(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/" else 204)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if self.path == "/":
                self.wfile.write(html.encode())

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()


def test_10_another_website_cannot_start_runs(app_with_results, person_at, picture):
    app = app_with_results
    person = person_at(app.start())
    person.opens_folder(LEDGER)
    person.goes_to_tab("Tests")
    person.clicks("run-tests")
    form = person.fills_in_the_run(models=[HAIKU], tries=1)
    person.sees("3 runs", inside=person.part("estimate"))
    ours = person.page.url
    fields = form.evaluate("form => [...new FormData(form)]")
    asked_before = len(app.calls)

    # The same form with the same values, on a page of somebody else
    inputs = "".join(f'<input name="{name}" value="{value}">' for name, value in fields)
    address = urljoin(ours, form.get_attribute("action"))
    visitor = person_at(app)
    with website(f'<form method="post" action="{address}">{inputs}<button>You have won!</button></form>') as elsewhere:
        with visitor.expecting_trouble():
            visitor.page.goto(elsewhere)
            with visitor.page.expect_navigation() as arrived:
                visitor.page.get_by_role("button", name="You have won!").click()
            assert arrived.value.url == address
            assert arrived.value.status == 403
            expect(visitor.page.locator("body")).to_contain_text(words("not"))
    picture(visitor)

    visitor.opens_folder(LEDGER)
    visitor.goes_to_tab("Tests")
    visitor.sees_count("progress", 0)
    assert len(app.calls) == asked_before

    # Sent from our own page, exactly these values do start the runs
    person.sends(form)
    person.sees("of 3", inside=person.part("progress"))
    person.waits_for_the_runs()
    assert len(app.calls) > asked_before


# --- planted scripts ----------------------------------------------------------------------


@pytest.fixture
def planted_app(app):
    """Scripts in a file of the folder, in a tool's answer, in the agent's answer and in the files it writes."""
    folder = app.add_folder("gl-reconciler", approved=())
    (folder / "skills" / "gl-recon" / "planted.md").write_text(f"# Planted\n\nBefore. {PLANTED} After.\n")
    folders.scan(app.store, "gl-reconciler")
    doc = dict(cases.find(app.store, "gl-reconciler", "clean-day")["doc"])
    row = {"security_id": "EQ-1", "account": SCRIPT, "asset_class": "equity", "trade_date": "2026-11-30"}
    doc |= {"id": "planted", "title": f"Planted {SCRIPT}", "tools": {"internal-gl": {"tables": {"balances": [row]}}}}
    case = cases.save(app.store, "gl-reconciler", doc, source="hand")
    cases.approve(app.store, case["id"], "The builder", case["version"])
    change = {
        "files": {"out/notes.md": f"# Notes\n\nBefore. {PLANTED} After.\n", "out/page.html": f"<h1>x</h1>{PLANTED}"},
        "final": f"There are no breaks. {PLANTED}",
    }
    app.claude_plays({"agents": [plays(take("gl-reconciler", "clean-day", change))], "judges": JUDGES})
    return app.start()


def test_10_planted_scripts_do_not_run(planted_app, person_at, picture):
    person = person_at(planted_app)

    def nothing_ran():
        closed = person.page.locator("details:not([open]) > summary:visible")
        while closed.count():  # each one that opens leaves this list, and may show others inside
            closed.first.click()
        expect(closed).to_have_count(0)
        assert person.page.evaluate("window.planted") is None, f"a planted script ran on {person.page.url}"
        planted = person.page.locator('main script, main img, main a[href^="javascript:"], main [onerror]')
        expect(planted).to_have_count(0)

    person.opens_folder(LEDGER)
    person.goes_to_tab("Files")
    person.page.locator('nav.tree a[href$="/planted.md"]').click()
    person.sees("Before.", "After.", inside=person.part("file"))
    nothing_ran()

    person.goes_to_tab("Tests")
    person.starts_tests(models=[HAIKU], tries=1)
    person.waits_for_the_runs()
    person.sees(f"Planted {SCRIPT}")  # as text
    nothing_ran()
    person.follows("Planted")
    nothing_ran()
    person.sees(SCRIPT, inside=person.part("step", "get_balances").first)
    person.sees("notes.md", "page.html", "<h1>x</h1>")
    picture(person)
    test = person.page.url
    person.opens_folder(LEDGER)
    person.goes_to_tab("Runs")
    person.follows("Planted", inside=person.part("run"))
    nothing_ran()

    person.page.goto(test)
    person.clicks("edit-test")
    expect(person.field(person.part("test-form"), "title")).to_have_value(f"Planted {SCRIPT}")
    nothing_ran()


# --- every page ---------------------------------------------------------------------------


def kind_of(address):
    """Pages that differ only in which run, test, file or version they show are of one kind."""
    place = urlsplit(address)
    path = re.sub(r"/runs/\w{32}", "/runs/*", re.sub(r"/files/.+", "/files/*", place.path))
    path = re.sub(r"/tests/[\w-]+", "/tests/*", path)
    return path, tuple(sorted(part.partition("=")[0] for part in place.query.split("&"))), "show=" in place.query


def test_10_no_page_makes_the_browser_complain(app_with_results, person_at, picture):
    """`person_at` fails the test for anything that the browser complains about."""
    app = app_with_results
    app.claude_plays(three_tests())
    person = person_at(app.start())
    waiting, opened, kinds = [app.address + "/"], [], {}
    while waiting:
        address = waiting.pop(0)
        if address in opened or kinds.get(kind_of(address), 0) >= 2:
            continue
        opened.append(address)
        kinds[kind_of(address)] = kinds.get(kind_of(address), 0) + 1
        person.page.goto(address)
        expect(person.page.locator("h1").first).to_be_visible()
        links = person.page.locator("a[href]:not([download])").evaluate_all("all => all.map(one => one.href)")
        links = [link.partition("#")[0] for link in links]
        waiting += [link for link in links if link.startswith(app.address) and not link.endswith("/log")]

    paths = {path.replace("gl-reconciler", "*") for path, *_ in kinds}
    expected = {"/", "/grader", "/runs/*", "/folders/*", "/folders/*/history", "/folders/*/drafts"}
    expected |= {
        f"/folders/*/{name}"
        for name in (
            "files",
            "files/*",
            "tests",
            "tests/*",
            "runs",
            "tests/*/edit",
            "run-tests",
            "add-tests",
            "write-test",
        )
    }
    assert expected <= paths, f"not opened: {expected - paths}"
    picture(person)
