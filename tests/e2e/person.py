"""What a person does in the browser, and what they see.

Pages are found by their links, forms by the hooks that tests/fast/test_web_start.py and test_web_pages.py list.
Every wait is Playwright's own: it looks again until the page says it, or gives up after a while.
"""

import re
import time
from contextlib import contextmanager

from playwright.sync_api import expect

LONG_MS = 60_000  # for test runs and work in the background
MAIN_BUTTON = "button:not([data-test]):not([type=button]), input[type=submit]:not([data-test])"


def words(pattern):
    return re.compile(pattern, re.IGNORECASE)


class Person:
    def __init__(self, page, app):
        self.page, self.app, self.folder = page, app, None
        self.troubles, self.may_have_trouble = [], False
        page.on("console", self._note_console)
        page.on("pageerror", lambda error: self._note(f"error in a script: {error}"))
        page.on("requestfailed", self._note_request)
        page.on("response", self._note_response)
        page.on("request", self._note_address)
        page.set_default_timeout(10_000)

    # --- what the browser complains about

    def _note(self, trouble):
        if not self.may_have_trouble:
            self.troubles.append(f"{self.page.url}: {trouble}")

    def _note_console(self, message):
        if message.type in ("error", "warning"):
            self._note(f"console {message.type}: {message.text}")

    def _note_request(self, request):
        if request.failure != "net::ERR_ABORTED":  # leaving a page ends what it was still loading
            self._note(f"{request.url} failed: {request.failure}")

    def _note_response(self, response):
        if response.status >= 400:
            self._note(f"{response.url} gave {response.status}")

    def _note_address(self, request):
        if not request.url.startswith((self.app.address, "about:")):
            self._note(f"the page asked for {request.url}")

    @contextmanager
    def expecting_trouble(self):
        """While a refused form or a stopped server is what the test wants."""
        self.may_have_trouble = True
        yield
        self.page.evaluate("1")  # what the browser said until now has arrived
        self.may_have_trouble = False

    # --- going places

    def opens(self, path="/"):
        self.page.goto(self.app.address + path)
        return self

    def opens_folder(self, title):
        self.folder = title
        self.opens("/")
        self.page.get_by_role("link", name=title, exact=True).click()
        self.sees_heading(title)

    def goes_to_tab(self, name):
        tabs = self.page.locator("nav.tabs").first
        tabs.get_by_role("link", name=name, exact=True).click()
        expect(self.page.locator("nav.tabs [aria-current=page]").first).to_have_text(name)

    def follows(self, name, inside=None):
        (inside or self.page).get_by_role("link", name=name).first.click()

    def clicks(self, hook, inside=None):
        self.part(hook, inside=inside).click()

    def goes_to_the_drafts(self):
        """Of the folder that was opened last, from anywhere."""
        self.opens_folder(self.folder)
        self.goes_to_tab("Tests")
        self.follows(words(r"\bdrafts?$"))
        self.sees_heading("Drafts")

    # --- finding things

    def part(self, hook, with_words=None, inside=None):
        found = (inside or self.page).locator(f'[data-test="{hook}"]')
        return found.filter(has_text=with_words) if with_words else found

    def field(self, form, name):
        return form.locator(f'[name="{name}"]')

    # --- seeing

    def sees(self, *facts, inside=None, within_ms=10_000):
        place = inside or self.page.locator("main")
        for fact in facts:
            expect(place).to_contain_text(fact, ignore_case=isinstance(fact, str) or None, timeout=within_ms)

    def sees_no(self, *facts, inside=None):
        for fact in facts:
            expect(inside or self.page.locator("main")).not_to_contain_text(fact)

    def sees_heading(self, name):
        expect(self.page.get_by_role("heading", name=name).first).to_be_visible()

    def sees_count(self, hook, number, inside=None, within_ms=10_000):
        expect(self.part(hook, inside=inside)).to_have_count(number, timeout=within_ms)

    def sees_message_beside(self, form, name):
        """The field names the message in `aria-describedby`, so a screen reader says it too."""
        ids = (self.field(form, name).first.get_attribute("aria-describedby") or "").split()
        assert ids, f"nothing is said beside {name}"
        said = self.page.locator(", ".join(f'[data-test="problem"][id="{id}"]' for id in ids))
        expect(said.first).to_contain_text(words(r"\w"))

    # --- filling in and sending forms

    def types(self, form, name, text):
        self.field(form, name).fill(text)

    def chooses(self, form, name, value):
        self.field(form, name).select_option(value)

    def ticks_only(self, form, name, values):
        for box in self.field(form, name).all():
            box.set_checked(box.get_attribute("value") in values)

    def decides(self, form, name, value):
        """One of several radio buttons, or of a list."""
        field = self.field(form, name)
        if field.first.evaluate("one => one.tagName") == "SELECT":
            field.select_option(value)
        else:
            form.locator(f'[name="{name}"][value="{value}"]').check()

    def sends(self, form, button=None):
        """The button with this hook, or else the main one."""
        form.locator(f'[data-test="{button}"]' if button else MAIN_BUTTON).click()

    # --- waiting for work

    def waits_for_the_runs(self):
        """The page follows the runs by itself: nobody reloads it."""
        expect(self.part("progress")).to_have_count(0, timeout=LONG_MS)

    def reloads_until_the_runs_are_done(self):
        """Without JavaScript the page can't follow them."""
        deadline = time.monotonic() + LONG_MS / 1000
        while self.part("progress").count():
            assert time.monotonic() < deadline, "the runs don't end"
            self.page.reload()

    def waits_for_the_job(self, state="done"):
        expect(self.part("job")).to_have_attribute("data-state", state, timeout=LONG_MS)

    # --- longer ways through the app

    def starts_tests(self, **choices):
        """From the Tests page: opens the form, fills it in and starts."""
        self.clicks("run-tests")
        self.fills_in_the_run(**choices)
        self.sends(self.part("run-form"))

    def fills_in_the_run(self, models=(), tries=None, test=None, version=None, also=None):
        form = self.part("run-form")
        if version:
            self.decides(form, "version", version)
        if also:
            self.decides(form, "also", also)
        if test:
            self.decides(form, "tests", "one")
            self.decides(form, "test", test)
        if models:
            self.ticks_only(form, "models", models)
        if tries:
            self.types(form, "tries", str(tries))
        return form

    def cannot_approve(self, draft):
        """There is no button for it, or it says no."""
        if button := self.part("approve", inside=draft).count():
            assert button == 1
            with self.expecting_trouble():
                self.sends(self.part("approve", inside=draft))
                self.sees("To be checked")
        expect(draft).to_be_visible()

    def disagrees_with(self, criterion, why):
        criterion.get_by_text("Grade is wrong?").click()
        form = self.part("review-form", inside=criterion)
        self.types(form, "why", why)
        self.sends(form)

    def results_on(self, model_name):
        return self.part("model", model_name)

    def test_in(self, results, title):
        return self.part("test", title, inside=results)

    def criterion(self, text):
        return self.part("criterion", text)

    def verdict_on(self, criterion, verdict):
        expect(self.part("verdict", inside=criterion)).to_have_text(verdict)
