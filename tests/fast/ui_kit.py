"""The app that people use, without a browser: it presses buttons and follows links by the words on them.

The AI is `acting_invoices.py`, asked inside this process. Runs are finished by writing their results into the store,
so nothing here starts a program.
"""

import json
import sys
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import pytest
from form_kit import OWN
from sample_folder import wait_for
from web_kit import HOME, Page

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))

import acting_invoices  # noqa: E402
import invoices  # noqa: E402, F401 (tests use it from here)

from evalcore import background, cases, claude_cli, standing  # noqa: E402
from evalcore.store import now  # noqa: E402
from evalcore.ui import create_app  # noqa: E402

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "invoice-review"
FOLDER = "invoice-review"


class ActingAI:
    """Answers the app's questions. `changes` are called with (prompt, answer) and return what is answered instead."""

    def __init__(self):
        self.prompts, self.changes, self.troubles = [], [], []

    def ask(self, prompt, **options):
        self.prompts.append(prompt)
        if self.troubles:
            trouble = self.troubles.pop(0)
            if isinstance(trouble, Exception):
                raise trouble
            return claude_cli.Answer(None, None, 0, 0, 0, trouble, None)
        answer = json.loads(json.dumps(acting_invoices.answer(prompt)))
        for change in self.changes:
            answer = change(prompt, answer)
        assert answer is not None, f"nobody answers this: {prompt[-300:]}"
        return claude_cli.Answer(json.dumps(answer), answer, 0.01, 1, 1, None, None)

    def asked(self, words):
        return [prompt for prompt in self.prompts if words in prompt]


class Desk:
    """One person at one app."""

    def __init__(self, store, ai):
        from fastapi.testclient import TestClient

        self.store, self.ai = store, ai
        self.client = TestClient(create_app(store), base_url=HOME)

    # --- the folder

    def send(self, files, address="/connect"):
        """What the page's script sends. `files` is {path: bytes}."""
        body = [("file", (path.rpartition("/")[2], data)) for path, data in files.items()]
        return self.client.post(address, files=body, data={"paths": json.dumps(list(files))}, headers=OWN)

    def example(self, **changed):
        """Its files with the paths that a browser gives them. `changed` replaces text: {file stem: (old, new)}."""
        files = {f"{FOLDER}/{path.relative_to(EXAMPLE).as_posix()}": path.read_bytes()
                 for path in sorted(EXAMPLE.rglob("*")) if path.is_file()}  # fmt: skip
        for place, (old, new) in changed.items():
            [path] = [path for path in files if place.replace("_", "-") in path]
            assert old.encode() in files[path]
            files[path] = files[path].replace(old.encode(), new.encode())
        return files

    def connects(self):
        assert self.send(self.example()).json() == {"go": f"/folders/{FOLDER}"}
        self.waits()
        return self

    def has_tests(self):
        self.connects()
        self.presses(self.opens(), "Generate tests")
        self.waits()
        return self

    def has_approved(self):
        self.has_tests()
        for case in cases.drafts(self.store, FOLDER):
            cases.approve(self.store, case["id"], "Ansh", case["version"])
        return self

    def waits(self):
        """Until nothing is worked on in the background."""
        def is_quiet():
            rows = self.store.all("SELECT id FROM background_jobs")
            return all(background.get(self.store, row["id"])["state"] != background.WORKING for row in rows)

        wait_for(is_quiet, "the work in the background is done")

    # --- the pages

    def opens(self, address=f"/folders/{FOLDER}", status=200):
        response = self.client.get(address)
        assert response.status_code == status, f"{address} gave {response.status_code}: {response.text[:400]}"
        return Page(response)

    def follows(self, page, words):
        return self.opens(urljoin(page.address, page.link(words)))

    def presses(self, page, button, status=200, **typed):
        """Sends the form that has this button, with what is typed into it, and returns the page that it leads to."""
        form, pressed = self._form_with(page, button)
        fields = {one.attrs["name"]: one.attrs.get("value", "") for one in form.tags("input")
                  if one.attrs.get("name") and one.attrs.get("type") != "radio"}  # fmt: skip
        fields |= {one.attrs["name"]: one.text for one in form.tags("textarea")}
        unknown = set(typed) - set(fields) - {one.attrs.get("name") for one in form.tags("input")}
        assert not unknown, f"the form has no field {unknown}"
        if pressed.attrs.get("name"):
            fields[pressed.attrs["name"]] = pressed.attrs["value"]
        address = urljoin(page.address, form.attrs.get("action") or page.address)
        response = self.client.post(address, data=fields | typed, headers=OWN)
        assert response.status_code == status, f"{button} gave {response.status_code}: {Page(response).text[:400]}"
        return Page(response)

    @staticmethod
    def _form_with(page, words):
        for form in page.tags("form"):
            for button in form.tags("button"):
                if words in (button.text, button.attrs.get("aria-label")):
                    return form, button
        raise AssertionError(f"no button {words!r}: {[one.text for one in page.tags('button')]}")

    def path_of(self, page):
        parts = urlsplit(page.address)
        return parts.path + (f"?{parts.query}" if parts.query else "")

    # --- the runs

    def finishes_runs(self, failing=(), status="done", error=None):
        """Every waiting try ends. `failing` are the slugs of the tests whose first check fails."""
        for run in self.store.all("SELECT * FROM runs WHERE status = 'queued' ORDER BY rowid"):
            case = cases.get(self.store, run["case_id"])
            is_wrong = case["slug"] in failing
            text = "INV-1 can be paid. It matches the order." if is_wrong else "It is on hold."
            self.store.execute(
                "UPDATE runs SET status = ?, error = ?, final_text = ?, graded_at = ?, model = coalesce(model, '') WHERE id = ?",
                (status, error, text, now() if status != "infra_error" else None, run["id"]),
            )
            if status != "done":
                continue
            for place, criterion in enumerate(case["doc"]["criteria"]):
                fails = is_wrong and place == 1  # 0 is that the skill was used
                evidence = [{"quote": "INV-1 can be paid.", "where": "final answer"}] if fails else []
                self.store.execute(
                    "INSERT INTO grades (run_id, criterion_id, kind, verdict, reason, evidence_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (run["id"], criterion["id"], criterion["kind"], "failed" if fails else "passed", "Because.",
                     json.dumps(evidence), now()),
                )  # fmt: skip
        self.store.execute("UPDATE batches SET status = iif(status = 'cancelled', status, 'done'), finished_at = ?", (now(),))

    @property
    def standing(self):
        return standing.of(self.store, FOLDER)

    def case(self, slug):
        return cases.find(self.store, FOLDER, slug)


@pytest.fixture
def acting(monkeypatch):
    ai = ActingAI()
    monkeypatch.setattr(claude_cli, "ask", ai.ask)
    return ai


@pytest.fixture
def desk(store, acting):
    made = Desk(store, acting)
    yield made
    background.stop()
    background.open_again()
