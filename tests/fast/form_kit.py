"""Fills in and sends the forms of the web pages as a browser without JavaScript does. For web-write.

A form is found by its `data-test`, and sent to the address, with the hidden fields and in the encoding that it has
itself. So no test knows the address of a post. Hooks and field names: test_web_start.py.

As in a browser:
- What isn't on the form can't be sent, and of a choice only what it offers. `forge` is for somebody who tries.
- Line breaks are sent as CR LF, and a line break right after `<textarea>` isn't part of the text.
- A button sends its own name and value, and may have its own address and method.
"""

import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

from fake_programs import FAKE_CLAUDE
from web_kit import HOME, Page, says, words

import evalcore

OWN = {"origin": HOME}
BUTTONS = ("submit", "image", "reset", "button")

# Work in the background can outlive a test that fails, and the test's own setting is gone by then. Without this
# default it would start the real `claude`.
os.environ["EVALCORE_CLAUDE_BIN"] = str(FAKE_CLAUDE)


def snapshot(store):
    """Everything in the database."""
    tables = [row["name"] for row in store.all("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return {table: store.all(f"SELECT * FROM {table}") for table in tables}


def in_lines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def text_in(element):
    """The text as it stands in the page, with its line breaks."""
    return "".join(child if isinstance(child, str) else text_in(child) for child in element.children)


def ancestors(element):
    while element.parent:
        element = element.parent
        yield element


class Form:
    def __init__(self, site, page, hook, inside=None):
        """`inside` is the element that holds it, where the page has several with this hook."""
        self.site, self.page, self.hook = site, page, hook
        self.element = (inside or page).hook(hook)
        assert self.element.tag == "form", f'data-test="{hook}" belongs on the <form>, not on <{self.element.tag}>'
        self.values = {}
        for control in self.controls():
            name = control.attrs["name"]
            self.values.setdefault(name, [])
            self.values[name] += self._given(control)

    # --- what is on it

    def _owned(self):
        """What belongs to the form, also if it stands elsewhere and names the form."""
        id = self.element.attrs.get("id")
        for element in self.page.all():
            owner = element.attrs.get("form")
            if (owner == id) if owner else any(one is self.element for one in ancestors(element)):
                off = [one for one in (element, *ancestors(element)) if "disabled" in one.attrs]
                if not off:
                    yield element

    def controls(self, name=None):
        """The fields that would be sent, or those with this name."""
        found = [
            one
            for one in self._owned()
            if one.attrs.get("name")
            and (one.tag in ("select", "textarea") or (one.tag == "input" and one.attrs.get("type") not in BUTTONS))
        ]
        return found if name is None else [one for one in found if one.attrs["name"] == name]

    def _given(self, control):
        """What the page has filled in."""
        if control.tag == "textarea":
            return [in_lines(text_in(control)).removeprefix("\n")]
        if control.tag == "select":
            options = control.tags("option")
            chosen = [one for one in options if "selected" in one.attrs]
            if not chosen and "multiple" not in control.attrs:
                chosen = [one for one in options if "disabled" not in one.attrs][:1]
            return [self._value_of(one) for one in chosen]
        if control.attrs.get("type") in ("checkbox", "radio"):
            return [control.attrs.get("value", "on")] if "checked" in control.attrs else []
        return [in_lines(control.attrs.get("value", ""))]

    @staticmethod
    def _value_of(option):
        return option.attrs["value"] if "value" in option.attrs else option.text

    def choices(self, name):
        """The values that a select, radio buttons or check boxes offer, in the order of the page."""
        found = self.controls(name)
        assert found, self._has_no(name)
        if found[0].tag == "select":
            return [self._value_of(one) for one in found[0].tags("option") if "disabled" not in one.attrs]
        return [one.attrs.get("value", "on") for one in found]

    def _has_no(self, name):
        return f"the form {self.hook!r} has no field {name!r}, only {sorted(self.values)}"

    def value(self, name):
        """The one value of a field."""
        assert name in self.values, self._has_no(name)
        assert len(self.values[name]) == 1, f"{name} has the values {self.values[name]}"
        return self.values[name][0]

    @property
    def text(self):
        return self.element.text

    # --- filling it in

    def fill(self, fields=None, **more):
        """A text for each field, or a list of values where several can be chosen."""
        for name, value in {**(fields or {}), **more}.items():
            controls = self.controls(name)
            assert controls, self._has_no(name)
            values = [str(one) for one in value] if isinstance(value, list | tuple) else [str(value)]
            control = controls[0]
            if control.tag == "select" or control.attrs.get("type") in ("checkbox", "radio"):
                offered = self.choices(name)
                assert set(values) <= set(offered), f"{name} offers {offered}, not {values}"
            else:
                assert control.attrs.get("type") != "hidden", f"{name} is hidden, so nobody can fill it in"
                assert "readonly" not in control.attrs, f"{name} can't be changed"
            self.values[name] = [in_lines(one) for one in values]
        return self

    def forge(self, fields=None, **more):
        """Send this, whatever the form offers."""
        for name, value in {**(fields or {}), **more}.items():
            assert name in self.values, self._has_no(name)
            self.values[name] = list(map(str, value)) if isinstance(value, list | tuple) else [str(value)]
        return self

    def aim(self, *pairs):
        """Point the form at something else. Of the (old id, new id) pairs, the first counts whose old id is in the
        form's address or a hidden field: nobody needs to know whether it names a test by its slug or its number."""
        action = self.element.attrs.get("action") or self.page.address
        hidden = [one.attrs["name"] for one in self.controls() if one.attrs.get("type") == "hidden"]
        for old, new in pairs:
            changed = re.sub(rf"(?<=[/=]){re.escape(str(old))}(?=[/?&]|$)", str(new), action)
            named = [name for name in hidden if self.values[name] == [str(old)]]
            if changed != action or named:
                self.element.attrs["action"] = changed
                return self.forge(dict.fromkeys(named, new))
        raise AssertionError(f"none of {pairs} is in {action} or in the hidden fields {hidden}")

    # --- sending it

    def button(self, hook=None):
        """The button with this hook. Without one: the main button, the only one that has no hook."""
        buttons = [
            one
            for one in self._owned()
            if (one.tag == "button" and one.attrs.get("type", "submit") == "submit")
            or (one.tag == "input" and one.attrs.get("type") == "submit")
        ]
        found = [one for one in buttons if one.attrs.get("data-test") == hook]
        assert len(found) == 1, f"the form {self.hook!r} has {len(found)} buttons with the hook {hook!r}"
        return found[0]

    def request(self, button=None):
        """(method, address, [(name, value)], is multipart) of what a click would send."""
        pressed = self.button(button)
        method = pressed.attrs.get("formmethod") or self.element.attrs.get("method") or "get"
        action = pressed.attrs.get("formaction") or self.element.attrs.get("action") or self.page.address
        fields = [(name, value.replace("\n", "\r\n")) for name, values in self.values.items() for value in values]
        if pressed.attrs.get("name"):
            fields.append((pressed.attrs["name"], pressed.attrs.get("value", "")))
        address = urljoin(self.page.address, action)
        return method.lower(), address, fields, self.element.attrs.get("enctype") == "multipart/form-data"

    def send(self, button=None, *, headers=OWN, client=None):
        """The plain answer, without going where it leads."""
        method, address, fields, is_multipart = self.request(button)
        client = client or self.site.client
        if method == "get":
            place = urlsplit(address)
            return client.get(f"{place.path}?{urlencode(fields)}", follow_redirects=False)
        if is_multipart:
            body = {"files": [(name, (None, value)) for name, value in fields]}
        else:
            kind = {"content-type": "application/x-www-form-urlencoded"}
            body, headers = {"content": urlencode(fields)}, {**headers, **kind}
        return client.post(address, headers=headers, follow_redirects=False, **body)

    def landing(self, response):
        """Where the answer to an accepted post leads. Reloading that page sends nothing again."""
        assert response.status_code in (302, 303), (
            f"{self.hook!r} gave {response.status_code} instead of leading to a page: {Page(response).text[:1500]}"
        )
        target = urljoin(self.page.address, response.headers["location"])
        assert target.startswith(f"{HOME}/"), f"it leads out of the app: {target}"
        return target

    def submit(self, button=None):
        """Click, and see the page that it leads to."""
        return self.site.get(self.landing(self.send(button)))

    def outcome(self, button=None):
        """The page that a person sees next, whether the post was accepted or not."""
        response = self.send(button)
        if response.status_code in (302, 303):
            return self.site.get(self.landing(response))
        assert 400 <= response.status_code < 500, f"{self.hook!r} gave {response.status_code}"
        return Page(response)

    def press(self, button):
        """A click that only shows the form again, such as one more row. Nothing is stored."""
        before = snapshot(self.site.store)
        response = self.send(button)
        assert response.status_code == 200, f"{button} gave {response.status_code}: {response.text[:500]}"
        assert snapshot(self.site.store) == before, f"{button} has stored something"
        return Form(self.site, Page(response), self.hook)

    def refused(self, button=None):
        """The form again, after a post that was not accepted: nothing is stored, and nothing typed is lost."""
        before = snapshot(self.site.store)
        response = self.send(button)
        assert 400 <= response.status_code < 500, f"{self.hook!r} gave {response.status_code}"
        assert snapshot(self.site.store) == before, "a refused post has changed something"
        page = Page(response)
        around = [one.parent for one in page.hooks(self.hook)]
        assert around, f"the form {self.hook!r} didn't come back: {page.text[:600]}"
        if len(around) > 1:  # such as one for each criterion: the one with the message
            around = [one for one in around if one.hook(self.hook).hooks("problem")]
            assert len(around) == 1, f"{len(around)} of the {self.hook!r} forms have a message"
        again = Form(self.site, page, self.hook, inside=around[0])
        again.has_all_of(self)
        return again

    def sent_before(self):
        """The form again, because it was already sent with something else in it: the browser's Back, a change, and
        the same button. Sending what comes back does it."""
        again = self.refused()
        says(again.page, words(r"already (been )?sent|sent (already|before|once)"), "again")
        return again

    def refused_or_forged(self, name):
        """What the page says beside this field, if its value could have been typed. A select doesn't offer it."""
        if self.controls(name)[0].tag != "select":
            return self.refused().problem(name)
        before = snapshot(self.site.store)
        assert 400 <= self.send().status_code < 500
        assert snapshot(self.site.store) == before
        return "refused"

    def has_all_of(self, typed):
        hidden = {one.attrs["name"] for one in typed.controls() if one.attrs.get("type") == "hidden"}
        for name, values in typed.values.items():
            if name not in hidden:
                kept = self.values.get(name)
                assert kept is not None and sorted(kept) == sorted(map(in_lines, values)), (
                    f"{name} was {values} and is now {kept}"
                )

    def problem(self, name):
        """What the page says beside this field: the field, or the group that it is in, names a `problem` element."""
        fields = self.controls(name)
        assert fields, self._has_no(name)
        around = [one for field in fields for one in (field, *ancestors(field)) if one is not self.page]
        ids = {id for one in around for id in one.attrs.get("aria-describedby", "").split()}
        said = [one.text for one in self.page.hooks("problem") if one.attrs.get("id") in ids]
        assert said, f"nothing beside {name!r}. Problems: {[one.text for one in self.page.hooks('problem')]}"
        return " ".join(said)


def opened(site, address, link, hook):
    """Follow the link with this hook, and take the form on the page that it leads to."""
    page = site.get(address)
    return Form(site, site.get(urljoin(page.address, page.hook(link).attrs["href"])), hook)


# What tells that something isn't any more as it was on the page.
MEANWHILE = words(
    r"\bmeanwhile\b|\bchanged\b|\bnewer\b|\bno longer\b|\banother (test|draft)\b|\bnot the (same )?(test|draft)\b"
    r"|\b(was|been|is) (edited|deleted|replaced|retired)\b"
)


def told(page, before):
    """The page says that something has changed, in words that the page `before` didn't have."""
    says("\n".join(line for line in page.lines if line not in before.lines), MEANWHILE)


def sent_together(forms, button=None):
    """The answers to several posts that arrive at the same moment."""
    ready = threading.Barrier(len(forms))
    for form in forms:
        assert form.site.client  # made before the threads start

    def send(form):
        ready.wait()
        return form.send(button)

    with ThreadPoolExecutor(len(forms)) as pool:
        return list(pool.map(send, forms))


# --- work in the background ---------------------------------------------------------------


def job_states(page):
    return [one.attrs.get("data-state") for one in page.hooks("job")]


def settled(site, address, seconds=20):
    """The page once nothing on it is being worked on any more."""
    deadline = time.monotonic() + seconds
    while True:
        page = site.get(address)
        if "working" not in job_states(page):
            return page
        assert time.monotonic() < deadline, f"still working after {seconds} s: {page.hook('job').text}"
        time.sleep(0.02)


def dies_after(site, scratch, code):
    """Runs `code` with a `site` on the same data in a process of its own, which is killed right afterwards."""
    scratch.mkdir()  # a killed process can't clean up its temporary files
    program = (
        "import os, sys\nfrom form_kit import Form, opened\nfrom web_kit import FOLDER, Site\n"
        f"from evalcore.store import Store\nsite = Site(Store(sys.argv[1]))\n{code}\n"
        "print('started', flush=True)\nos._exit(1)\n"
    )
    places = os.pathsep.join([str(Path(__file__).parent), str(Path(evalcore.__file__).parents[1])])
    ended = subprocess.run(
        [sys.executable, "-c", program, str(site.store.dir)], capture_output=True, text=True, timeout=60,
        env={**os.environ, "TMPDIR": str(scratch), "PYTHONPATH": places},
    )  # fmt: skip
    assert "started" in ended.stdout, (
        f"the other process stopped before: {ended.stderr.strip().splitlines()[-1:]}\n{ended.stderr[-3000:]}"
    )


def query_of(address):
    return dict(parse_qsl(urlsplit(address).query))
