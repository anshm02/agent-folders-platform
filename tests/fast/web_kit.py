"""Reads the web pages as a person does, and fills a store with what they show.

`Page` parses a page with the standard library: visible text, links and the few stable hooks (`data-test`), which
are listed in test_web_pages.py. `Site` adds runs with their logs and grades to a `Lab` (grading_kit.py) and opens
pages. No browser, no model, no network.
"""

import asyncio
import json
import re
import shutil
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import pytest
from grading_kit import CAUSE, QUOTE, REPORT, USED, WROTE_REPORT, tried
from run_dirs import answering, call, make_run, skill, subagent
from sample_folder import MODEL, json_lines, load

from evalcore import folders, grader
from evalcore.runqueue import new_run_id
from evalcore.store import now

HOME = "http://127.0.0.1:8300"
FOLDER = "/folders/gl-reconciler"
OPUS = "claude-opus-5-6"
ESTIMATE = "estimate, at API prices"
NOT_IN_RUN = re.compile(r"(n.t|not|never)( be)?( found)? in (the|this) run", re.IGNORECASE)

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
INLINE = {"a", "abbr", "b", "bdi", "code", "em", "i", "kbd", "mark", "q", "s", "small", "span", "strong", "sub",
          "sup", "time", "u", "wbr"}  # fmt: skip
UNSEEN = {"script", "style", "template", "head"}
CLOSED_BY = {"li": {"li"}, "tr": {"tr", "td", "th"}, "td": {"td", "th"}, "th": {"td", "th"}, "dt": {"dt", "dd"},
             "dd": {"dt", "dd"}, "option": {"option"}}  # fmt: skip
SAME_CHARACTERS = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "\xa0": " ", "\u202f": " "})


# --- a page -------------------------------------------------------------------------------


class Element:
    def __init__(self, tag, attrs=(), parent=None):
        self.tag, self.attrs, self.parent = tag, {name: value or "" for name, value in attrs}, parent
        self.children = []

    def all(self):
        """This element and everything in it, in the order of the page."""
        yield self
        for child in self.children:
            if isinstance(child, Element):
                yield from child.all()

    def tags(self, *names):
        return [element for element in self.all() if element.tag in names]

    def hooks(self, name):
        return [element for element in self.all() if element.attrs.get("data-test") == name]

    def hook(self, name):
        found = self.hooks(name)
        assert len(found) == 1, f'expected one data-test="{name}", found {len(found)} in: {self.text[:600]}'
        return found[0]

    def entry(self, name, words):
        """The one hook of this name that shows these words."""
        found = [element for element in self.hooks(name) if words.lower() in element.text.lower()]
        assert len(found) == 1, (
            f'expected one data-test="{name}" with {words!r}, found {len(found)} of {len(self.hooks(name))} '
            f"in: {self.text[:600]}"
        )
        return found[0]

    @property
    def text(self):
        """Everything a person can read here, also what they have to open first. In one line."""
        return " ".join(self.raw_text().split())

    @property
    def open_text(self):
        """Only what is seen without opening anything."""
        return " ".join(self.raw_text(opened=False).split())

    @property
    def lines(self):
        """The text, a line for each block, such as a cell or a paragraph."""
        lines = (" ".join(line.split()) for line in self.raw_text().splitlines())
        return [line for line in lines if line]

    def raw_text(self, opened=True):
        return "".join(self._pieces(opened)).translate(SAME_CHARACTERS)

    def _pieces(self, opened):
        if self.tag in UNSEEN or (not opened and "hidden" in self.attrs):
            return
        apart = "" if self.tag in INLINE else "\n"
        yield apart
        for child in self.children:
            if isinstance(child, str):
                yield child
            elif opened or self.tag != "details" or "open" in self.attrs or child.tag == "summary":
                yield from child._pieces(opened)
        yield apart

    @property
    def links(self):
        """(text, address) of each link."""
        return [(a.text, a.attrs["href"]) for a in self.tags("a") if a.attrs.get("href")]

    def link(self, words):
        """The address of the first link with these words."""
        found = [href for text, href in self.links if words.lower() in text.lower()]
        assert found, f"no link {words!r}, only {self.links}"
        return found[0]


class Page(Element):
    def __init__(self, response):
        super().__init__("page")
        self.address, self.status, self.html = str(response.url), response.status_code, response.text
        _Parser(self).feed(self.html)

    @property
    def headings(self):
        return [element.text for element in self.tags("h1", "h2", "h3", "h4", "h5", "h6")]


class _Parser(HTMLParser):
    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.at = page

    def handle_starttag(self, tag, attrs):
        if self.at.tag in CLOSED_BY.get(tag, ()):  # the end tag may be left out
            self.at = self.at.parent
        element = Element(tag, attrs, self.at)
        self.at.children.append(element)
        if tag not in VOID:
            self.at = element

    def handle_startendtag(self, tag, attrs):
        self.at.children.append(Element(tag, attrs, self.at))

    def handle_endtag(self, tag):
        element = self.at
        while element.parent and element.tag != tag:
            element = element.parent
        if element.parent:
            self.at = element.parent

    def handle_data(self, data):
        self.at.children.append(data)


# --- what a page must say -----------------------------------------------------------------


def says(element, *facts):
    """Each fact is on the page: words, in any case, or a pattern."""
    text = element if isinstance(element, str) else element.text
    for fact in facts:
        found = fact.search(text) if isinstance(fact, re.Pattern) else fact.lower() in text.lower()
        assert found, f"the page doesn't say {fact!r}. It says: {text[:3000]}"


def says_not(element, *facts):
    text = element if isinstance(element, str) else element.text
    for fact in facts:
        found = fact.search(text) if isinstance(fact, re.Pattern) else fact.lower() in text.lower()
        assert not found, f"the page says {fact!r}: {text[:3000]}"


def words(pattern):
    return re.compile(pattern, re.IGNORECASE)


def model_name(model):
    """claude-opus-5-6 may be shown as Claude Opus 5.6."""
    _, family, major, minor = model.split("-")
    return words(rf"(claude[- ])?{family}[- ]{major}[-.]{minor}")


def on_day(year, month, day):
    """2026-11-03, Nov 3, 3 November and the like. Use a time around noon, so that the time zone doesn't matter."""
    name = datetime(year, month, day).strftime("%B")
    name = rf"{name[:3]}({name[3:]})?\.?"
    return words(rf"{year}-{month:02}-{day:02}|\b{name} 0?{day}\b|\b0?{day}\.? {name}")


def in_same_order(text, pairs):
    """Each name stands with its own value: whichever name comes first, its value does too."""
    places = []
    for name, value in pairs:
        says(text, name, value)
        places.append((name.search(text).start(), text.lower().index(value.lower())))
    assert sorted(places) == sorted(places, key=lambda place: place[1]), f"values under the wrong name: {text[:1500]}"


# --- grades and evidence ------------------------------------------------------------------


def quoted(quote, where="report.md", context=None):
    """Evidence of the AI grader that code found in the run."""
    return {"quote": quote, "where": where, "verified": True, "context": context or quote}


def invented(quote):
    """Evidence that code didn't find."""
    return {"quote": quote, "where": "", "verified": False, "context": ""}


def seen(quote, where="report.md"):
    """Evidence of a rule: it says nothing about being verified, because code took it from the run."""
    return {"quote": quote, "where": where}


# --- the site -----------------------------------------------------------------------------


class Site:
    def __init__(self, store, lab=None):
        self.store, self.lab = store, lab
        self._client = None

    @property
    def app(self):
        return self.client.app

    @property
    def client(self):
        if self._client is None:
            create_app = load("evalcore.web").create_app
            from fastapi.testclient import TestClient

            self._client = TestClient(create_app(self.store), base_url=HOME)
        return self._client

    def get(self, address, status=200):
        response = self.client.get(address)
        assert response.status_code == status, f"{address} gave {response.status_code}: {response.text[:300]}"
        kind = response.headers["content-type"]
        assert kind.startswith("text/html"), f"{address} is {kind}: {response.text[:300]}"
        return Page(response)

    def follow(self, page, words):
        """Click the first link with these words."""
        element = page
        while element.parent:
            element = element.parent
        return self.get(urljoin(element.address, page.link(words)))

    def raw_get(self, raw_path, host="127.0.0.1:8300"):
        """(status, body) for exactly this path. Every HTTP client would tidy up `..` first."""
        path, _, query = raw_path.partition("?")
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
            "path": unquote(path), "raw_path": path.encode(), "query_string": query.encode(), "root_path": "",
            "headers": [(b"host", host.encode())], "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8300),
        }  # fmt: skip
        asyncio.run(self.app(scope, receive, send))
        body = b"".join(message.get("body", b"") for message in sent)
        return sent[0]["status"], body.decode(errors="replace")

    def crawl(self, start="/", limit=400):
        """Follow every link inside the site. {address: response}, each of which must be a page or a file."""
        found, waiting = {}, [start]
        while waiting:
            address = waiting.pop(0)
            if address in found:
                continue
            assert len(found) < limit, f"more than {limit} pages, such as {list(found)[-3:]}"
            response = self.client.get(address)
            assert response.status_code == 200, f"a link leads to {address}, which gives {response.status_code}"
            found[address] = response
            if response.headers["content-type"].startswith("text/html"):
                for _, href in Page(response).links:
                    target = urlsplit(urljoin(HOME + address, href))
                    if f"{target.scheme}://{target.netloc}" == HOME:
                        waiting.append(target.path + (f"?{target.query}" if target.query else ""))
        return found

    # --- data: runs of tests

    def batch(self, tries, **options):
        """`Lab.batch`, with the state that the worker would leave the batch in."""
        batch = self.lab.batch(tries, **options)
        open_runs = [run for run in self.lab.runs(batch) if run["status"] in ("queued", "running")]
        times = [run["started_at"] for run in self.lab.runs(batch) if run["started_at"]] or [now()]
        self.set("batches", batch, status="running" if open_runs else "done", created_at=min(times),
                 finished_at=None if open_runs else max(times))  # fmt: skip
        self.store.execute("UPDATE runs SET owner = 'a worker' WHERE batch_id = ? AND status = 'running'", (batch,))
        return batch

    def run_ids(self, batch, case_id):
        """In the order of the tries."""
        return [run["id"] for run in self.lab.runs(batch) if run["case_id"] == case_id]

    def set(self, table, key, **values):
        changes = ", ".join(f"{name} = ?" for name in values)
        self.store.execute(f"UPDATE {table} SET {changes} WHERE id = ?", (*values.values(), key))

    def log(self, run_id, *calls, left_out=(), **options):
        """What the run left on disk, as the runner stores it."""
        folder = self.store.path("runs", run_id)
        if folder.exists():
            shutil.rmtree(folder)
        make_run(folder, *calls, tar=False, **options)
        self.note(run_id, left_out=list(left_out))
        return folder

    def note(self, run_id, **values):
        """Add to the run's meta.json."""
        path = self.store.path("runs", run_id, "meta.json")
        path.write_text(json.dumps({**json.loads(path.read_text()), **values}))

    def grade(self, run_id, criterion, verdict, reason, *evidence, left_out=(), version="v1", current=1):
        """A stored grade, with what a rule or the AI grader notes. Returns its id."""
        is_ai = criterion["kind"] == "ai"
        row = {
            "run_id": run_id, "criterion_id": criterion["id"], "kind": criterion["kind"], "verdict": verdict,
            "reason": reason, "evidence_json": json.dumps(evidence), "stage": criterion.get("stage"),
            "grader_version": version if is_ai else None, "grader_model": "claude-sonnet-5-6" if is_ai else None,
            "left_out": json.dumps(left_out) if is_ai else None, "created_at": now(), "is_current": current,
        }  # fmt: skip
        return self._insert("grades", row)

    def explain(self, run_id, **parts):
        self._insert("failure_summaries", {"run_id": run_id, "grader_version": "v1", **parts})

    def _insert(self, table, row):
        columns, places = ", ".join(row), ", ".join("?" * len(row))
        return self.store.execute(f"INSERT INTO {table} ({columns}) VALUES ({places})", tuple(row.values())).lastrowid

    # --- data: a person's own sessions

    def hand_run(self, title, *calls, known_version=True, left_out=(), **row):
        """A session as `ingest` stores it, but with the log of a test run: the pages see only its steps."""
        run_id = new_run_id()
        final = row.pop("final", "I looked at the account.")
        work = row.pop("work", {})
        values = {
            "id": run_id, "folder_id": "gl-reconciler", "kind": "hand", "status": "done", "title": title,
            "version_id": self.lab.version if known_version else None, "model": MODEL, "started_at": now(),
            "session_id": f"session-{run_id[:6]}", "final_text": final, **row,
        }  # fmt: skip
        self._insert("runs", values)
        self.log(run_id, *calls, prompt=title, final=final, work=work, left_out=left_out)
        return run_id

    # --- data: the folder

    def edit_folder(self, files, note=None):
        """Change files ({path: text, bytes, or None to delete}) and record the new version. Returns its number."""
        source = self.lab.sample.source
        for name, content in files.items():
            path = source / name
            if content is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode())
        version = folders.scan(self.store, "gl-reconciler")
        assert version, "the folder didn't change"
        self.set("folder_versions", version["id"], note=note)
        return version["number"]

    def version_dir(self):
        return self.lab.sample.version_dir()


# --- what came of a try of `story`'s test ---------------------------------------------------


def story_passed(**row):
    return tried(grades={"used": "passed", "cause": "passed", "report": "passed"}, **row)


def story_failed(**row):
    return tried(grades={"used": "passed", "cause": "failed", "report": "passed"}, **row)


# --- a test with a story ------------------------------------------------------------------

BALANCES = call("mcp__internal-gl__get_balances", account="1000")
ANSWER = json.dumps({"rows": [{"account": "1000", "amount": 4321.17}], "count": 1})
FEE_NOTE = f"{QUOTE}, on Monday and on Tuesday."


def story(site, slug="november", title="Reconcile November", **changes):
    """Three tries on Haiku: the first and the last failed, the second passed. Returns the three run ids."""
    case_id = site.lab.case(slug, (USED, CAUSE, WROTE_REPORT), title=title, **changes)
    outcome = {"cost_usd": 0.46, "duration_ms": 98_000, "started_at": "2026-11-03T12:05:00Z",
               "tokens_in": 12_000, "tokens_out": 480}  # fmt: skip
    batch = site.batch({case_id: [tried(final_text=f"Answer of try {n}.", **outcome) for n in (1, 2, 3)]})
    runs = site.run_ids(batch, case_id)
    for number, run_id in enumerate(runs, 1):
        passes = number == 2
        site.log(
            run_id,
            skill("gl:gl-recon"),
            answering(BALANCES, ANSWER),
            subagent("gl:checker", answering(call("Read", file_path="inputs/fees.csv"), f"fees of try {number}")),
            answering(call("Write", file_path="report.md", content=REPORT), "File created"),
            prompt=f"Reconcile {slug}.\nWrite report.md.",
            final=f"Answer of try {number}.",
            work={"report.md": REPORT},
        )
        site.grade(run_id, USED, "passed", "The skill gl-recon was used.", seen("gl:gl-recon", "step 1"))
        site.grade(run_id, WROTE_REPORT, "passed", "report.md is there.")
        if passes:
            site.grade(run_id, CAUSE, "passed", "The report names the fee.", quoted(QUOTE, context=FEE_NOTE))
        else:
            site.grade(run_id, CAUSE, "failed", f"Try {number} never says why.", quoted(QUOTE, context=FEE_NOTE))
            site.explain(
                run_id, context=f"The cash account had one break in try {number}.",
                task="The agent had to name its cause.", action="It wrote a report without a cause.",
                result="The controller can't tell what to fix.",
            )  # fmt: skip
    return runs


# --- fixtures -----------------------------------------------------------------------------


@pytest.fixture
def site(lab):
    lab.store.execute("UPDATE folders SET description = 'Finds the breaks between two ledgers.'")
    return Site(lab.store, lab)


@pytest.fixture
def grader_versions(tmp_path, monkeypatch):
    """Only v1, in a copy that a test may change."""
    copy = tmp_path / "grader versions"
    shutil.copytree(Path(grader.__file__).parent / "versions" / "v1", copy / "v1")
    (copy / "current").write_text("v1\n")
    monkeypatch.setenv("EVALCORE_GRADER_VERSIONS", str(copy))
    return copy


def scored(store, *records):
    """What scripts/score_grader.py appends for each time a grader version was scored on the answer key."""
    path = store.path("grader_scores", "history.jsonl")
    path.parent.mkdir(exist_ok=True)
    rows = [*json_lines(path), *records]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
