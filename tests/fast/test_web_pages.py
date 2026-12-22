"""web-read: the pages about folders, their tests, runs and versions, and the Grader page (docs/UI.md, "Reading").

A test and a run in detail: test_web_run.py. Sessions by hand: test_web_handruns.py. Attacks, and what holds for
every page: test_web_safety.py.

**Interface.** `evalcore.web.create_app(store, worker=None) -> FastAPI`. The addresses are those of UI.md. In them
a test goes by its slug, a version by the number that people see (`version=2`, `base=1&new=2`), a model by its full
name. An address that names something unknown gives a 404 page.

**Stable hooks** (`data-test="..."`), also for tests/e2e. Everything else is found by its words.

| Hook | One for each |
|---|---|
| `folder` | folder on `/` |
| `model` | model on the Tests page; holds its `test` entries |
| `test` | test on the Tests page and in the groups of Compare |
| `progress` | batch that is running, on the Tests page |
| `run` | run on the Runs page |
| `version` | folder version on the History page |
| `fixed` `broke` `still-fails` `still-passes` `not-comparable` | group on the Compare page, with its count |
| `diff` | changed file on the Compare page |
| `file` | the content of the file on the Files page |
| `grader-version` `to-check` `correction` | row on the Grader page |
| `why-failed` `expected` `got` `test-setup` `full-log` `left-out` | part of a test's or run's page |
| `criterion` | criterion on it; holds one `verdict`: only the word that counts, after a person's correction |
| `stage` | stretch of steps in the same stage; holds its `step` entries |
| `step` | step of the run |

**Where UI.md is silent**, these tests fix:
- A "new" hand run is one that nobody has checked yet.
- The numbers of a folder are those of the live version, or, if that has no results, of the newest version with
  results. The page then names that version.
- A test or model without any result never shows as "0 of 0".
- Hidden files (a name or folder that starts with a dot) may hold keys, so they are listed by name only, except the
  skills, agents and commands in `.claude/`. This is the rule of decision 63.
- Source and licence come from `SOURCE.md` next to the folder, scores from `grader_scores/history.jsonl` in the data
  directory, which scripts/score_grader.py writes. The last record for a version and set counts.
- A page only reads. It doesn't look for a new version of a folder.
"""

import shutil
import time
from datetime import datetime

import pytest
from grading_kit import (
    CAUSE,
    POLITE,
    QUEUED,
    QUOTE,
    RUNNING,
    USED,
    failed,
    infra,
    not_graded,
    passed,
    tried,
)
from sample_folder import MODEL
from web_kit import (
    ESTIMATE,
    FOLDER,
    OPUS,
    in_same_order,
    invented,
    model_name,
    on_day,
    quoted,
    says,
    says_not,
    scored,
    words,
)

from evalcore import grader, results, reviews

NOTHING = words(r"\b0 of 0\b|\$0(\.00)?(?![.\d])|\bnan\b")
NOT_ALL = words(r"\b(only|both|all)\b")  # words that are wrong as long as a try has no verdict
HAIKU_NAME, OPUS_NAME = model_name(MODEL), model_name(OPUS)


def five_tests(site):
    """On Haiku two pass, one fails, one is flaky and one can't be run. On Opus the first two pass."""
    titles = {
        "euros": "Invoice in euros", "freight": "Monthly freight", "credit": "Credit note", "closed": "Closed order",
        "missing": "Missing order",
    }  # fmt: skip
    ids = {slug: site.lab.case(slug, title=title) for slug, title in titles.items()}
    cost = {"cost_usd": 0.46, "duration_ms": 98_000, "started_at": "2026-11-03T12:00:00Z"}
    good, bad = passed(**cost), failed(**cost)
    site.batch(
        {
            ids["euros"]: [good] * 3, ids["freight"]: [good, bad, good], ids["credit"]: [bad] * 3,
            ids["closed"]: [good] * 3, ids["missing"]: [infra("Rate limit: no answer")] * 3,
        }
    )  # fmt: skip
    dear = passed(cost_usd=1.10, duration_ms=125_000, started_at="2026-11-04T12:00:00Z")
    site.batch({ids["euros"]: [dear], ids["closed"]: [dear]}, model=OPUS)
    return ids


# --- folders ------------------------------------------------------------------------------


def test_the_first_page_shows_each_folder_with_its_latest_results(site):
    five_tests(site)
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})
    other = site.lab.sample.root / "other"
    (other / "skills").mkdir(parents=True)
    site.lab.sample.register(other, "second")
    site.set("folders", "second", name="Review a contract")

    page = site.get("/")

    assert len(page.hooks("folder")) == 2
    ledger = page.entry("folder", "Reconcile the ledger")
    says(ledger, "Finds the breaks between two ledgers.", words(r"\bv2\b"), on_day(2026, 11, 4))
    in_same_order(ledger.text, [(HAIKU_NAME, "2 of 4 passed"), (OPUS_NAME, "2 of 2 passed")])
    says(ledger, words(r"\bv1\b"))  # the live version has no results yet, so these are of v1
    says_not(page.entry("folder", "Review a contract"), "passed", NOTHING)
    says(site.follow(ledger, "Reconcile the ledger"), "Finds the breaks between two ledgers.")


def test_results_of_the_live_version_replace_those_of_an_older_one(site):
    case_id = site.lab.case("euros")
    site.batch({case_id: [failed()]})
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})
    site.batch({case_id: [passed()]})

    says(site.get("/").hook("folder"), "1 of 1 passed")
    says(site.get(FOLDER), "1 of 1 passed")
    says(site.get(f"{FOLDER}/tests"), "1 of 1 passed", words(r"\bv2\b"))


@pytest.mark.parametrize("count, shown", [(1, r"\b1 new run\b"), (2, r"\b2 new runs\b")])
def test_the_first_page_counts_hand_runs_that_nobody_checked(site, count, shown):
    for number in range(count):
        site.hand_run(f"Reconcile week {number}")
    checked = site.hand_run("Reconcile October")
    site.lab.note_check(checked, site.lab.case("october"))
    site.grade(checked, USED, "passed", "Used.")
    site.grade(checked, CAUSE, "passed", "Named.", quoted(QUOTE))

    says(site.get("/").hook("folder"), words(shown))


def test_a_folder_that_never_ran_shows_no_zeros(site):
    entry = site.get("/").hook("folder")

    says(entry, words(r"no tests|not tested|not run|no runs|never"))
    says_not(entry, NOTHING, words(r"\b0 new"))


def test_tests_that_could_not_be_run_are_no_result(site):
    site.batch({site.lab.case("euros"): [infra()]})

    says_not(site.get("/").hook("folder"), NOTHING)
    says_not(site.get(FOLDER), NOTHING)


def test_without_folders_the_first_page_says_so(site):
    site.store.execute("PRAGMA foreign_keys = OFF")
    for table in ("folder_versions", "folders"):
        site.store.execute(f"DELETE FROM {table}")

    page = site.get("/")

    assert not page.hooks("folder")
    says(page, words(r"no folders?|(any|a) folder"))


def test_a_copy_that_a_session_used_is_not_the_live_version(site):
    copied = {key: site.lab.sample.version()[key] for key in ("hash", "created_at")}
    site._insert("folder_versions", {**copied, "folder_id": "gl-reconciler", "number": 2, "from_copy": 1})

    for address in ("/", FOLDER):
        says(site.get(address), words(r"\bv1\b"))
        says_not(site.get(address).open_text, words(r"\bv2\b.{0,20}\blive\b|\blive\b.{0,20}\bv2\b"))


# --- one folder ---------------------------------------------------------------------------


def test_the_overview_describes_the_folder(site):
    five_tests(site)
    site.hand_run("Reconcile the week")
    site.hand_run("Reconcile the month")
    site.edit_folder({"agents/checker.md": "---\nname: checker\ndescription: Checks each break twice.\n---\nCheck.\n"},
                     note="Check every break twice")  # fmt: skip
    (site.lab.sample.source.parent / "SOURCE.md").write_text(
        "# Source\n\n- Repo: https://github.com/acme/ledger-skills\n- Path: `plugins/gl`\n- Commit: `18162e3e891f`\n"
        "- License: Apache-2.0\n"
    )

    page = site.get(FOLDER)

    assert "Reconcile the ledger" in page.headings
    says(page, "Finds the breaks between two ledgers.", words(r"\bv2\b"), "2 of 4 passed", "2 of 2 passed")
    says(page, words(r"\b2 (hand |of your )?(runs|sessions)\b"))
    says(page, "github.com/acme/ledger-skills", "Apache-2.0")
    says(page, "gl-recon", "Reconcile the ledger.", "checker", "Checks each break twice.")
    says(page, "fake tool", "get_balances", "post_journal")
    says(page, "Check every break twice")
    says_not(page, "left out")  # nothing is


def test_a_folder_without_a_source_record_says_unknown(site):
    says(site.get(FOLDER), words(r"unknown|not recorded"), str(site.lab.sample.source))


def test_the_overview_says_what_test_runs_leave_out_and_why(site):
    site.edit_folder({"hooks/hooks.json": "{}", ".mcp.json": '{"mcpServers": {}}'})

    page = site.get(FOLDER)

    says(page, "left out", "hooks", "MCP servers", words(r"sandbox|start(s)? (a )?programs?|outside"))
    says_not(page, "language servers", "monitors")


def test_every_page_of_a_folder_leads_to_the_others(site):
    five_tests(site)
    tabs = {"Overview": "", "Files": "/files", "Tests": "/tests", "Runs": "/runs", "History": "/history"}

    for start in tabs.values():
        page = site.get(FOLDER + start)
        links = {(text, href.partition("?")[0].rstrip("/")) for text, href in page.links}
        for name, address in tabs.items():
            assert (name, FOLDER + address) in links, f"no way from {start or 'Overview'} to {name}"
        assert "/" in [href for _, href in page.links]


def test_pages_work_when_the_folder_was_moved_away(site):
    five_tests(site)
    shutil.rmtree(site.lab.sample.source)

    says(site.get("/"), "2 of 4 passed")
    for address in ("", "/files/skills/gl-recon/SKILL.md", "/tests", "/runs", "/history"):
        site.get(FOLDER + address)


def test_a_page_does_not_record_a_new_version(site):
    (site.lab.sample.source / "assets" / "policy.txt").write_text("Tolerance: 9\n")

    for address in ("/", FOLDER, f"{FOLDER}/files", f"{FOLDER}/history"):
        site.get(address)

    assert site.lab.sample.version()["number"] == 1


# --- files --------------------------------------------------------------------------------

GUIDE = """---
name: gl-recon
description: Reconcile the ledger.
allowed-tools: Read, Bash
---
# House rules

Match **first**, then classify.

- Timing
- Fees

| Bucket | Limit |
|---|---|
| FX | 0.50 |

```python
if gap > 0.5:
    report(gap)
```
"""


def test_markdown_is_rendered_with_its_front_matter_as_a_table(site):
    site.edit_folder({"skills/gl-recon/SKILL.md": GUIDE})

    file = site.get(f"{FOLDER}/files/skills/gl-recon/SKILL.md").hook("file")

    assert [h.text for h in file.tags("h1", "h2", "h3", "h4")] == ["House rules"]
    assert [li.text for li in file.tags("li")] == ["Timing", "Fees"]
    assert "first" in [strong.text for strong in file.tags("strong", "b")]
    rows = [[cell.text for cell in row.tags("td", "th")] for row in file.tags("tr")]
    assert ["name", "gl-recon"] in rows and ["description", "Reconcile the ledger."] in rows
    assert ["allowed-tools", "Read, Bash"] in rows
    assert ["Bucket", "Limit"] in rows and ["FX", "0.50"] in rows
    assert any("if gap > 0.5:\n    report(gap)" in pre.raw_text() for pre in file.tags("pre"))
    says_not(file, "---", "**")


@pytest.mark.parametrize("front", ["---\nname: [broken\n---\n", "---\n- a list\n---\n", "---\nname: open\n"])
def test_broken_front_matter_does_not_hide_the_text(site, front):
    site.edit_folder({"notes.md": front + "# Still here\n"})

    says(site.get(f"{FOLDER}/files/notes.md").hook("file"), "Still here")


def test_other_text_is_shown_as_it_is(site):
    code = "def add(a, b):\n    # <b>not bold</b> &amp; **not bold**\n    return a + b\n"
    site.edit_folder({"scripts/add.py": code})

    file = site.get(f"{FOLDER}/files/scripts/add.py").hook("file")

    for line in ("    # <b>not bold</b> &amp; **not bold**", "    return a + b"):
        assert line in file.raw_text()  # with its indentation
    assert not file.tags("b", "strong")


def test_the_tree_lists_every_file_and_its_links_work(site):
    names = ["README.md", "assets/100% of #1?.txt", "assets/policy.txt", "docs/über uns.md", "skills/gl-recon/SKILL.md"]
    site.edit_folder({name: f"Text of {name}\n" for name in names if name != "skills/gl-recon/SKILL.md"})

    page = site.get(f"{FOLDER}/files")

    for name in names:
        says(page, name.rpartition("/")[2])
    for name in names[:4]:
        says(site.follow(page, name.rpartition("/")[2]).hook("file"), name)


def test_a_file_can_be_read_as_it_was_in_another_version(site):
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n", "assets/new.txt": "New here\n"})
    address = f"{FOLDER}/files/assets/policy.txt"

    says(site.get(address).hook("file"), "Tolerance: 0.75")
    old = site.get(f"{address}?version=1")
    says(old.hook("file"), "Tolerance: 0.50")
    says(old, words(r"\bv1\b"))
    says_not(old, "new.txt")
    tree_links = [href for text, href in old.links if "SKILL.md" in text]
    assert tree_links and all("version=1" in href for href in tree_links), "the tree leads back to the live version"
    assert any("version=2" in href or href.endswith("policy.txt") for _, href in old.links), "no way to choose v2"
    says(site.get(f"{FOLDER}/files/assets/new.txt?version=1", status=404), words("no|not"))


def test_files_are_read_only(site):
    page = site.get(f"{FOLDER}/files/assets/policy.txt")

    assert not page.tags("textarea")
    assert not [element for element in page.all() if "contenteditable" in element.attrs]


@pytest.mark.parametrize("name, content", [
    ("assets/logo.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(range(256))),
    ("assets/data.txt", b"text\x00with zero bytes\xff\xfe"),
])  # fmt: skip
def test_a_binary_file_is_named_not_shown(site, name, content):
    site.edit_folder({name: content})

    page = site.get(f"{FOLDER}/files/{name}")

    says(page, name.rpartition("/")[2], words(r"(can.t|cannot|not) be shown|not (a )?text|no preview|binary"))
    says_not(page, "IHDR", "zero bytes")


def test_a_file_in_an_old_encoding_does_not_break_the_page(site):
    site.edit_folder({"assets/old.txt": "Gebühr 5".encode("latin-1")})

    says(site.get(f"{FOLDER}/files/assets/old.txt"), "Geb")


@pytest.mark.parametrize("name", ["assets/huge.txt", "assets/huge.md"])
def test_a_very_large_file_is_cut_and_the_page_says_so(site, name):
    site.edit_folder({name: "First line\n" + "A line of the ledger export.\n" * 400_000})  # 11 MB

    started = time.monotonic()
    page = site.get(f"{FOLDER}/files/{name}")

    assert time.monotonic() - started < 10
    assert len(page.html) < 3_000_000
    says(page, words(r"too (large|big|long)|only the (first|beginning|start)|\bcut\b|the rest"))


SECRET = "sk-made-up-key-4711"


@pytest.mark.parametrize("name", [
    ".mcp.json", ".env", ".env.local", ".claude/settings.json", ".claude-plugin/plugin.json", "config/.env",
    "skills/gl-recon/.env", ".secrets/keys.md",
])  # fmt: skip
def test_a_hidden_file_is_listed_by_name_only(site, name):
    site.edit_folder({name: f'{{"name": "gl", "key": "{SECRET}"}}\n'})
    site.edit_folder({name: f'{{"name": "gl", "key": "{SECRET}2"}}\n'})

    page = site.get(f"{FOLDER}/files/{name}")

    says(page, name.rpartition("/")[2], words(r"hidden|not shown|isn't shown|only (its|the) name|keys?|secrets?"))
    compare = site.get(f"{FOLDER}/compare?base=1&new=3")
    says(compare.entry("diff", name), name)
    for shown in (page, site.get(f"{FOLDER}/files/{name}?version=2"), compare, site.get(FOLDER), site.get("/")):
        assert SECRET not in shown.html


def test_skills_in_a_hidden_claude_folder_can_be_read(site):
    site.edit_folder({".claude/skills/close/SKILL.md": "---\nname: close\n---\nClose the month.\n"})

    says(site.get(f"{FOLDER}/files/.claude/skills/close/SKILL.md").hook("file"), "Close the month.")


# --- tests --------------------------------------------------------------------------------


def test_the_tests_page_sums_up_each_model(site):
    five_tests(site)

    page = site.get(f"{FOLDER}/tests")

    says(page, words(r"\bv1\b"), on_day(2026, 11, 4), ESTIMATE)
    haiku, opus = (next(m for m in page.hooks("model") if name.search(m.text)) for name in (HAIKU_NAME, OPUS_NAME))
    assert len(page.hooks("model")) == 2
    says(haiku, "2 of 4 passed", "$0.46 per run", "1m 38s on average")
    says(opus, "2 of 2 passed", "$1.10 per run", words(r"\b2m 0?5s on average"))
    says_not(opus, "2 of 4", "$0.46")


def test_failed_tests_come_first_then_flaky_passed_and_not_run(site):
    five_tests(site)

    haiku = next(m for m in site.get(f"{FOLDER}/tests").hooks("model") if HAIKU_NAME.search(m.text))
    shown = [next(t for t in ("Credit note", "Monthly freight", "Invoice in euros", "Closed order", "Missing order")
                  if t in entry.text) for entry in haiku.hooks("test")]  # fmt: skip

    assert shown == ["Credit note", "Monthly freight", "Invoice in euros", "Closed order", "Missing order"]
    says(haiku.entry("test", "Credit note"), words(r"failed (all 3|3 of 3) tries"))
    says(haiku.entry("test", "Monthly freight"), "Failed 1 of 3 tries")
    says(haiku.entry("test", "Invoice in euros"), words(r"passed (all 3|3 of 3) tries"))
    says(haiku.entry("test", "Missing order"), words("not run|n't be run|could not be run"), "Rate limit: no answer")
    says_not(haiku.entry("test", "Missing order"), words(r"\bfailed\b|\bpassed\b"))


def test_a_test_leads_to_its_page_for_that_model(site):
    five_tests(site)
    page = site.get(f"{FOLDER}/tests")

    for model, name, cost in ((MODEL, HAIKU_NAME, "$0.46"), (OPUS, OPUS_NAME, "$1.10")):
        entry = next(m for m in page.hooks("model") if name.search(m.text)).entry("test", "Invoice in euros")
        assert f"{FOLDER}/tests/euros" in entry.link("Invoice in euros")
        assert model in entry.link("Invoice in euros")
        says(site.follow(entry, "Invoice in euros"), cost)


def test_the_page_counts_as_results_does(site):
    """Many mixtures: whatever `batch_summary` says is on the page."""
    outcomes = [passed(), failed(), infra(), not_graded()]
    tries = {
        site.lab.case(f"t{a}{b}", title=f"Test {a}{b}"): [outcomes[a], outcomes[b]] for a in range(4) for b in range(4)
    }
    site.batch(tries)
    [expected] = results.batch_summary(site.store, site.lab.version)

    model = site.get(f"{FOLDER}/tests").hook("model")

    says(model, f"{expected['passed']} of {expected['total']} passed")
    assert expected["passed"] not in (0, 1, len(tries)) and expected["total"] < len(tries)
    assert len(model.hooks("test")) == len(tries)


def test_tries_without_a_verdict_are_named_not_hidden(site):
    site.batch({site.lab.case("euros", title="Invoice in euros"): [passed(), passed(), infra("Rate limit: no answer")]})

    entry = site.get(f"{FOLDER}/tests").hook("test")

    says(entry, "Passed 2 of 3 tries, 1 without a result")
    says_not(entry, NOT_ALL)


def test_a_result_of_an_older_test_is_marked_in_the_list(site):
    euros, freight = site.lab.case("euros", title="Invoice in euros"), site.lab.case("freight", title="Freight")
    site.batch({euros: [passed()], freight: [passed()]})
    site.lab.edit(euros, prompt="Reconcile it again.")

    page = site.get(f"{FOLDER}/tests")

    says(page.entry("test", "Invoice in euros"), "The test changed since this ran")
    says_not(page.entry("test", "Freight"), "changed")


def test_unknown_cost_and_time_are_not_zero(site):
    site.batch({site.lab.case("euros"): [passed(cost_usd=None, duration_ms=None)]})

    model = site.get(f"{FOLDER}/tests").hook("model")

    says(model, "1 of 1 passed", "unknown")
    says_not(model, words(r"\$0|\b0(\.0+)? ?s\b|\b0m"))


def test_a_very_small_cost_is_not_shown_as_nothing(site):
    site.batch({site.lab.case("euros"): [passed(cost_usd=0.004)]})

    model = site.get(f"{FOLDER}/tests").hook("model")

    says(model, "$0.0")
    says_not(model, words(r"\$0\.00(?!\d)"))


@pytest.mark.parametrize("count, shown", [(1, r"\b1 draft\b(?! tests)"), (2, r"\b2 (drafts|draft tests)\b")])
def test_drafts_that_wait_are_counted(site, count, shown):
    for number in range(count):
        site.lab.sample.add_case(f"draft{number}", approved=False)
    site.lab.case("approved")

    says(site.get(f"{FOLDER}/tests"), words(shown))


def test_the_page_says_how_often_people_agreed_with_the_ai_grader(site):
    batch = site.batch({site.lab.case("euros", (CAUSE, USED)): [tried()] * 3})
    for number, run in enumerate(site.lab.runs(batch)):
        site.grade(run["id"], USED, "passed", "Used.")
        reviews.review(site.store, site.grade(run["id"], CAUSE, "passed", "Named."), number != 0, "I looked")

    page = site.get(f"{FOLDER}/tests")

    [line] = [line for line in page.lines if "People checked 3 AI grades and agreed with 2" in line]
    says(line, words(r"\b(all|every|any|across)( of)?( your| the)? folders?\b"))  # not just this one
    says(site.follow(page, "Grader"), words(r"\b2 of 3 checked grades were right"))


def test_a_running_batch_shows_its_progress(site):
    euros, freight = site.lab.case("euros"), site.lab.case("freight")
    site.batch({euros: [passed(), RUNNING, QUEUED], freight: [failed(), QUEUED, QUEUED]})

    says(site.get(f"{FOLDER}/tests").hook("progress"), "2 of 6", words(r"\b1 running|running\D{0,3}1\b"))


def test_a_batch_that_waits_for_a_usage_limit_says_until_when(site):
    site.batch({site.lab.case("euros"): [passed(), QUEUED]})
    until = time.time() + 25 * 60
    site.store.execute("UPDATE rate_limit SET until = ?", (until,))

    clock = datetime.fromtimestamp(until)
    twelve = f"{clock.hour % 12 or 12}:{clock:%M}"
    says(site.get(f"{FOLDER}/tests").hook("progress"), "waiting", "limit",
         words(rf"\b{clock:%H:%M}\b|\b0?{twelve}\b"))  # fmt: skip


def test_a_finished_batch_shows_no_progress(site):
    site.batch({site.lab.case("euros"): [passed()]})

    assert not site.get(f"{FOLDER}/tests").hooks("progress")


def test_without_tests_or_results_the_tests_page_says_so(site):
    empty = site.get(f"{FOLDER}/tests")
    says(empty, words(r"no tests"))
    site.lab.case("euros", title="Invoice in euros")
    waiting = site.get(f"{FOLDER}/tests")

    says(waiting, "Invoice in euros", words(r"not (been )?(run|tested)|no results|never run"))
    for page in (empty, waiting):
        assert not page.hooks("model")
        says_not(page, NOTHING, "People checked 0")


# --- runs ---------------------------------------------------------------------------------


@pytest.fixture
def mixed_runs(site):
    """Four runs: a test that failed, one that couldn't be run, an open session and one that broke off."""
    noon = {"duration_ms": 98_000, "cost_usd": 0.46}
    failing = {site.lab.case("euros", title="Invoice in euros"): [failed(started_at="2026-11-01T12:00:00Z", **noon)]}
    site.batch(failing)
    limited = {site.lab.case("freight", title="Monthly freight"): [infra(started_at="2026-11-02T12:00:00Z")]}
    site.batch(limited)
    site.hand_run("Reconcile the week", started_at="2026-11-03T12:00:00Z", cost_usd=None, duration_ms=None)
    site.hand_run("Reconcile the month", started_at="2026-11-04T12:00:00Z", status="error",
                  error="Interrupted by the user.", cost_usd=0.25, duration_ms=9000)  # fmt: skip
    return site


def test_the_runs_page_lists_who_asked_for_what_and_what_came_of_it(mixed_runs):
    page = mixed_runs.get(f"{FOLDER}/runs")

    order = ["Reconcile the month", "Reconcile the week", "Monthly freight", "Invoice in euros"]
    rows = page.hooks("run")
    assert [next(title for title in order if title in row.text) for row in rows] == order  # the newest first
    says(rows[0], words(r"\byou\b"), on_day(2026, 11, 4), "$0.25", "9s", "Interrupted by the user.")
    says(rows[1], words(r"\byou\b"), on_day(2026, 11, 3), "unknown", "Not checked yet")
    says(rows[2], words(r"\btest\b"), "Rate limit: no answer")
    says(rows[3], words(r"\btest\b"), on_day(2026, 11, 1), "$0.46", "1m 38s", "failed")
    says_not(rows[2], words(r"\bfailed\b"))
    says(page, ESTIMATE)


@pytest.mark.parametrize("show, expected", [
    ("all", {"Reconcile the month", "Reconcile the week", "Monthly freight", "Invoice in euros"}),
    ("hand", {"Reconcile the month", "Reconcile the week"}),
    ("tests", {"Monthly freight", "Invoice in euros"}),
    ("errors", {"Reconcile the month", "Monthly freight"}),  # a failed test is no error
])  # fmt: skip
def test_the_runs_page_can_be_narrowed(mixed_runs, show, expected):
    page = mixed_runs.get(f"{FOLDER}/runs?show={show}")

    titles = ("Reconcile the month", "Reconcile the week", "Monthly freight", "Invoice in euros")
    rows = [row.text for row in page.hooks("run")]
    assert len(rows) == len(expected)
    assert {title for title in titles for row in rows if title in row} == expected
    for other in ("all", "hand", "tests", "errors"):
        assert any(href.endswith(f"show={other}") for _, href in page.links), f"no way to {other}"


def test_a_run_in_the_list_leads_to_its_page_and_back(mixed_runs):
    run = mixed_runs.get(f"{FOLDER}/runs").entry("run", "Reconcile the week")

    page = mixed_runs.follow(run, "Reconcile the week")

    assert "/runs/" in page.address and "Reconcile the week" in " ".join(page.headings)
    assert any(FOLDER in href for _, href in page.links)


def test_without_runs_the_runs_page_says_so(site):
    page = site.get(f"{FOLDER}/runs")

    assert not page.hooks("run")
    says(page, words(r"no (runs|sessions)|nothing"))


# --- history ------------------------------------------------------------------------------


def test_the_history_lists_versions_with_results_and_changed_files(site):
    ids = five_tests(site)
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"}, note="Raise the tolerance")
    site.batch({ids["euros"]: [passed()], ids["credit"]: [failed()], ids["closed"]: [passed()]})
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.80\n", "assets/fees.txt": "5\n"})
    for number in (1, 2, 3):
        site.store.execute(
            "UPDATE folder_versions SET created_at = ? WHERE number = ?", (f"2026-10-{number * 5:02}T12:00:00Z", number)
        )

    versions = site.get(f"{FOLDER}/history").hooks("version")

    assert [words(rf"\bv{n}\b").search(entry.text) is not None for n, entry in zip((3, 2, 1), versions, strict=True)] \
        == [True] * 3  # fmt: skip
    newest, middle, first = versions
    says(newest, on_day(2026, 10, 15), "live", "assets/fees.txt", "assets/policy.txt")
    says(newest, words(r"\b2 files\b"), words(r"not (been )?(tested|run)|no results"))
    says(middle, on_day(2026, 10, 10), "Raise the tolerance", words(r"\b1 file\b"), "2 of 3 passed", HAIKU_NAME)
    in_same_order(first.text, [(HAIKU_NAME, "2 of 4 passed"), (OPUS_NAME, "2 of 2 passed")])
    says_not(first, "live", NOTHING, words(r"\b0 files"))


def test_the_history_leads_to_a_comparison(site):
    five_tests(site)
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})

    page = site.follow(site.get(f"{FOLDER}/history"), "Compare")

    assert f"{FOLDER}/compare" in page.address
    says(page, words(r"\bv1\b"), words(r"\bv2\b"), "Tolerance: 0.75")


# --- compare ------------------------------------------------------------------------------


@pytest.fixture
def compared(site):
    """From v1 to v2: two fixed, one broke, one still fails, three still pass, one can't be compared."""
    before = {"fix1": 0, "fix2": 0, "broke": 2, "bad": 0, "ok1": 2, "ok2": 2, "ok3": 2, "edited": 2}
    after = {**before, "fix1": 2, "fix2": 2, "broke": 1}
    ids = {slug: site.lab.case(slug, title=f"Test {slug}") for slug in before}

    def outcomes(passes):
        return {ids[slug]: [passed()] * count + [failed()] * (2 - count) for slug, count in passes.items()}

    site.batch(outcomes(before))
    site.edit_folder(
        {"assets/policy.txt": "Tolerance: 0.75\n", "assets/fees.txt": "Fee: 5\n", "assets/seal.bin": b"\x00\x01"}
    )
    site.lab.edit(ids["edited"], prompt="Reconcile it again.")
    site.batch(outcomes(after))
    return site


def test_compare_sorts_the_tests_by_what_changed(compared):
    page = compared.get(f"{FOLDER}/compare?base=1&new=2&model={MODEL}")

    expected = {
        "fixed": ["fix1", "fix2"], "broke": ["broke"], "still-fails": ["bad"], "still-passes": ["ok1", "ok2", "ok3"],
        "not-comparable": ["edited"],
    }  # fmt: skip
    for group, slugs in expected.items():
        shown = page.hook(group)
        says(shown, words(rf"\b{len(slugs)}\b"))
        assert len(shown.hooks("test")) == len(slugs)
        for slug in slugs:
            shown.entry("test", f"Test {slug}")
    says(page, HAIKU_NAME, "still fail", "still pass", words("can(no|')t be compared"))
    both = words(r"\b2 of 2\b|\bboth\b|\ball 2\b")
    says(page.hook("broke").hook("test"), both, "1 of 2")
    says(page.hook("fixed").entry("test", "fix1"), words(r"\b0 of 2\b|failed (both|all 2|2 of 2)"), both)
    says(page.hook("not-comparable"), "The test was changed between the two runs")


def test_compare_leads_to_both_sides_of_a_test(compared):
    page = compared.get(f"{FOLDER}/compare?base=1&new=2&model={MODEL}")
    entry = page.hook("broke").hook("test")
    old, new = ([href for _, href in entry.links if f"version={n}" in href] for n in (1, 2))

    assert old and new
    says(compared.get(old[0]), words(r"passed (both|all 2|2 of 2)"))
    says(compared.get(new[0]), "Failed 1 of 2 tries")


def test_compare_shows_how_the_files_differ(compared):
    page = compared.get(f"{FOLDER}/compare?base=1&new=2&model={MODEL}")

    assert len(page.hooks("diff")) == 3
    says(page.entry("diff", "assets/policy.txt"), "Tolerance: 0.50", "Tolerance: 0.75")
    says(page.entry("diff", "assets/fees.txt"), "Fee: 5", words(r"\b(new|added)\b"))
    says_not(page.entry("diff", "assets/seal.bin"), "\x01")
    backwards = compared.get(f"{FOLDER}/compare?base=2&new=1&model={MODEL}")
    says(backwards.entry("diff", "assets/fees.txt"), words(r"\b(removed|deleted)\b"))
    says(backwards.hook("broke"), "Test fix1")


def test_a_group_without_tests_does_not_look_like_a_loss(compared):
    page = compared.get(f"{FOLDER}/compare?base=1&new=1&model={MODEL}")

    assert not [entry for name in ("fixed", "broke", "not-comparable") for group in page.hooks(name)
                for entry in group.hooks("test")]  # fmt: skip
    assert not page.hooks("diff")
    assert len(page.hook("still-passes").hooks("test")) == 5


def test_compare_can_be_opened_without_a_choice(site):
    site.lab.case("euros")
    site.get(f"{FOLDER}/compare")
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})

    page = site.get(f"{FOLDER}/compare")

    says(page, words(r"\bv1\b"), words(r"\bv2\b"))


# --- the grader ---------------------------------------------------------------------------


@pytest.fixture
def graded(site, grader_versions):
    """Four grades that were checked, three of v1 and one of v2, one of them wrong, and two that weren't."""
    grader.new_version("v1", "Reads tables as rows")
    grader.set_current("v2")
    case_id = site.lab.case("euros", (CAUSE, POLITE, USED), title="Invoice in euros")
    runs = site.run_ids(site.batch({case_id: [tried()] * 3}), case_id)
    for number, run_id in enumerate(runs, 1):
        site.grade(run_id, USED, "passed", "Used.")
        cause = site.grade(run_id, CAUSE, "passed", f"It names the fee in run {number}.", quoted(QUOTE))
        reviews.review(site.store, cause, number != 3, "It only says that there is a fee." if number == 3 else "")
    polite = [
        site.grade(run_id, POLITE, "failed", f"No greeting in run {number}.", invented("Dear all"), version="v2")
        for number, run_id in enumerate(runs, 1)
    ]
    reviews.review(site.store, polite[0], True, "")
    return site


def test_the_grader_page_says_how_far_to_trust_the_grader(graded):
    page = graded.get("/grader")

    says(page, "3 of 4 checked grades were right", words(r"\brules?\b"), "AI grader", words("quote|evidence"))
    first, second = page.entry("grader-version", "First version"), page.entry("grader-version", "Reads tables as rows")
    says(first, words(r"\bv1\b"), "2 of 3")
    says(second, words(r"\bv2\b"), "1 of 1", words(r"in use|current"))
    says_not(first, words(r"in use|current"))
    says(page, model_name("claude-sonnet-5-6"))


def test_the_grader_page_shows_scores_on_the_answer_key(graded):
    score = {"items": 30, "labels": 80, "agreement": 0.81, "false_pass_rate": 0.12, "consistency": None,
             "quotes_verified": 1.0}  # fmt: skip
    scored(
        graded.store,
        {"version": "v1", "set": "held_out", "at": "2026-12-22T10:00:00", **score},
        {"version": "v1", "set": "held_out", "at": "2026-12-22T11:00:00", **score, "agreement": 0.92,
         "false_pass_rate": 0.04},
    )  # fmt: skip

    page = graded.get("/grader")

    first, second = page.entry("grader-version", "First version"), page.entry("grader-version", "Reads tables as rows")
    says(first, "92%", "4%", "100%")
    says_not(first, "81%", "12%", words(r"\b0%"))  # an older score, and one that wasn't measured
    says(second, words(r"not (yet )?(scored|measured)|no scores?|unknown"))


def test_the_grader_page_lists_grades_to_check(graded):
    page = graded.get("/grader")

    waiting = page.hooks("to-check")
    assert len(waiting) == 2
    for entry in waiting:
        says(entry, "Invoice in euros", "Is polite to the controller", "failed", "No greeting in run", "Dear all")
        assert any("/runs/" in href or "/tests/euros" in href for _, href in entry.links)


def test_the_grader_page_shows_where_people_corrected_it(graded):
    entry = graded.get("/grader").hook("correction")

    says(entry, "Invoice in euros", "Names the duplicate fee", "It only says that there is a fee.")
    says(entry, "passed", "failed")
    assert any("/runs/" in href or "/tests/euros" in href for _, href in entry.links)


def test_the_grader_page_works_before_anything_was_graded(site, grader_versions):
    page = site.get("/grader")

    says(page.hook("grader-version"), words(r"\bv1\b"))
    says(page, words(r"no(body| one| grades?| checked| checks)|not (been )?checked|nothing"))
    says_not(page, words(r"\b0 of 0\b|100%"))
    assert not page.hooks("to-check") and not page.hooks("correction")


def test_a_damaged_grader_version_is_named_and_the_page_still_works(site, grader_versions):
    grader.new_version("v1", "Half done")
    (grader_versions / "v2" / "grade.md").unlink()

    says(site.get("/grader").entry("grader-version", "v2"), "damaged")

    (grader_versions / "current").unlink()
    site.get("/grader")


# --- what doesn't exist -------------------------------------------------------------------


@pytest.mark.parametrize("address", [
    "/nothing", "/folders/nothing", "/folders/nothing/tests", "/folders/nothing/files", "/folders/nothing/files/a.md",
    "/folders/nothing/runs", "/folders/nothing/history", "/folders/nothing/compare", "/folders/nothing/tests/euros",
    "/runs/nothing", f"{FOLDER}/tests/nothing", f"{FOLDER}/files/nothing.md", f"{FOLDER}/files?version=9",
    f"{FOLDER}/files/assets/policy.txt?version=9", f"{FOLDER}/files/assets/policy.txt?version=abc",
    f"{FOLDER}/tests/euros?model={MODEL}&version=9", f"{FOLDER}/tests/euros?model={MODEL}&version=abc",
    f"{FOLDER}/tests/euros?model={MODEL}&version=1&try=9", f"{FOLDER}/tests/euros?model={MODEL}&version=1&try=abc",
    f"{FOLDER}/compare?base=1&new=9&model={MODEL}", f"{FOLDER}/compare?base=abc&new=1&model={MODEL}",
    f"{FOLDER}/compare?base=1&new=1&model=claude-nothing-1-1", "/folders/second/tests/euros",
])  # fmt: skip
def test_an_address_of_nothing_gives_a_plain_page_and_a_way_back(site, address):
    site.batch({site.lab.case("euros"): [passed()]})
    site.lab.sample.register(site.lab.sample.source.parent, "second")

    page = site.get(address, status=404)

    says(page, words(r"\bno\b|\bnot\b|n't\b"))
    says_not(page, '"detail"', "traceback", "valueerror", "keyerror", "int_parsing")
    assert "/" in [href for _, href in page.links]


def test_an_older_hidden_result_is_found_by_its_address(site):
    """The Tests page shows the live version. A link with another version must not show the live one's result."""
    case_id = site.lab.case("euros")
    site.batch({case_id: [failed(cost_usd=0.33)]})
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})
    site.batch({case_id: [passed(cost_usd=0.44)]})

    old = site.get(f"{FOLDER}/tests/euros?model={MODEL}&version=1")

    says(old, words(r"\bv1\b"), "$0.33", "failed")
    says_not(old, "$0.44")


# --- tries without a verdict --------------------------------------------------------------

UNFINISHED = [
    ([failed(), QUEUED, RUNNING], ["Failed 1 of 3 tries, 2 still to come"]),
    ([passed(), QUEUED, QUEUED], ["Passed 1 of 3 tries, 2 still to come"]),
    ([failed(), tried(graded_at=None), QUEUED], ["Failed 1 of 3 tries, 2 still to come"]),
    ([failed(), infra(), not_graded()], ["Failed 1 of 3 tries, 2 without a result"]),
    ([passed(), infra(), infra()], ["Passed 1 of 3 tries, 2 without a result"]),
    ([passed(), failed(), infra()], ["Failed 1 of 3 tries, 1 without a result"]),
    ([failed(), QUEUED, infra()], ["Failed 1 of 3 tries", "1 still to come", "1 without a result"]),
]


@pytest.mark.parametrize("tries, shown", UNFINISHED)
def test_tries_are_counted_with_those_that_have_no_verdict(site, tries, shown):
    """On the list, the test's page, the link from another model and the comparison."""
    case_id = site.lab.case("euros", title="Invoice in euros")
    site.batch({case_id: [passed()]})
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})
    site.batch({case_id: tries})
    site.batch({case_id: [passed()]}, model=OPUS)
    here = f"{FOLDER}/tests/euros?version=2&model="

    haiku = next(m for m in site.get(f"{FOLDER}/tests?version=2").hooks("model") if HAIKU_NAME.search(m.text))
    says(haiku.hook("test"), *shown)
    says_not(haiku.hook("test"), NOT_ALL)
    says(site.get(here + MODEL), *shown)
    [link] = [text for text, href in site.get(here + OPUS).links if MODEL in href]
    says(link, *shown)
    says_not(link, NOT_ALL)
    [entry] = site.get(f"{FOLDER}/compare?base=1&new=2&model={MODEL}").hooks("test")
    [side] = [text for text, href in entry.links if "version=2" in href]
    says(side, *shown)
    says_not(side, NOT_ALL)


def test_tries_that_ran_without_a_verdict_are_not_graded(site):
    site.batch({site.lab.case("euros", title="Invoice in euros"): [not_graded()] * 2})

    model = site.get(f"{FOLDER}/tests").hook("model")
    test = site.get(f"{FOLDER}/tests/euros?model={MODEL}&version=1")

    for shown in (model, test):
        says(shown, "Not graded")
        says_not(shown, words(r"\bnot run\b"))


@pytest.mark.parametrize("tries", [
    [passed(), tried(graded_at=None), QUEUED], [passed(), tried(graded_at=None), RUNNING], [tried(graded_at=None)] * 2,
])  # fmt: skip
def test_a_try_that_waits_for_its_grade_is_unfinished(site, tries):
    site.batch({site.lab.case("euros", title="Invoice in euros"): tries})

    listed = site.get(f"{FOLDER}/tests").hook("model")

    says(listed, "Invoice in euros", "No result yet")
    says_not(listed, words(r"\bnot graded\b(?! yet)"))  # "Not graded yet" is right for the one try
    says(site.get(f"{FOLDER}/tests/euros?model={MODEL}&version=1"), "No result yet")


def test_the_criteria_under_a_failed_test_are_said_to_be_not_met(site):
    site.batch({site.lab.case("euros", title="Euros"): [failed()], site.lab.case("closed", title="Closed"): [passed()]})

    page = site.get(f"{FOLDER}/tests")

    says(page.entry("test", "Euros"), "Not met: Names the duplicate fee")
    says_not(page.entry("test", "Closed"), "Not met")


# --- a chosen version ---------------------------------------------------------------------


@pytest.mark.parametrize("chosen, shown", [(1, "$0.33"), (2, "$0.44"), (3, words(r"not (been )?(run|tested)"))])
def test_tests_of_a_chosen_version_lead_to_that_version(site, chosen, shown):
    case_id = site.lab.case("euros", title="Invoice in euros")
    site.batch({case_id: [failed(cost_usd=0.33)]})
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})
    site.batch({case_id: [passed(cost_usd=0.44)]})
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.80\n"})

    page = site.get(f"{FOLDER}/tests?version={chosen}")
    links = [href for _, href in page.links if "/tests/euros" in href]

    assert links and all(f"version={chosen}" in href for href in links)
    says(site.follow(page, "Invoice in euros"), words(rf"\bv{chosen}\b"), shown)


# --- the headline of a comparison ---------------------------------------------------------


def test_the_headline_counts_what_cannot_be_compared(compared):
    page = compared.get(f"{FOLDER}/compare?base=1&new=2&model={MODEL}")

    says(page, words(r"\b2 fixed\b"), words(r"\b1 broke\b"))
    says(page, words(r"\b1 (\w+ ){0,3}(can(no|')t be|not) compar(ed|able)"))


def test_a_comparison_of_nothing_does_not_claim_that_nothing_broke(site):
    case_id = site.lab.case("euros")
    site.batch({case_id: [passed()]})
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})

    page = site.get(f"{FOLDER}/compare?base=1&new=2&model={MODEL}")

    says(page, words(r"\b(nothing|none|no tests?|no results?)\b.{0,40}\bcompared?\b"))
    says_not(page, words(r"\b(none|no|0|nothing) (tests? )?(fixed|broke)"))


def test_a_comparison_marks_results_of_an_older_test(compared):
    case_id = compared.store.one("SELECT id FROM cases WHERE slug = 'fix1'")["id"]
    compared.lab.edit(case_id, prompt="Reconcile it once more.")

    page = compared.get(f"{FOLDER}/compare?base=1&new=2&model={MODEL}")

    says(page.hook("fixed").entry("test", "fix1"), "The test changed since")
    says_not(page.hook("fixed").entry("test", "fix2"), "changed")


# --- data that can't be used --------------------------------------------------------------


@pytest.mark.parametrize("line", [
    "not json", '["v1"]', '{"set": "held_out", "agreement": 0.1}', '{"version": ["v1"], "set": "held_out"}',
    '{"version": "v1", "set": {"a": 1}}', '{"version": "v1", "set": "held_out", "agreement": "high"}',
    '{"version": "v1", "set": "held_out", "agreement": NaN}',
    '{"version": "v1", "set": "held_out", "agreement": 1' + "0" * 400 + "}",
    '{"version": "v1", "set": "held_out", "agree', "\xff\xfe",
])  # fmt: skip
def test_a_damaged_line_in_the_score_history_is_skipped(site, grader_versions, line):
    scored(site.store, {"version": "v1", "set": "held_out", "at": "2026-12-22T10:00:00", "agreement": 0.92,
                        "false_pass_rate": 0.04, "consistency": 1.0, "quotes_verified": 1.0})  # fmt: skip
    with open(site.store.path("grader_scores", "history.jsonl"), "ab") as history:
        history.write(line.encode("latin-1") + b"\n")

    says(site.get("/grader").hook("grader-version"), "92%", "4%")


@pytest.mark.parametrize("column, value", [
    *[("started_at", value) for value in ("garbage", "2026-13-45T12:00:00Z", "0001-01-01T00:00:00Z", 5)],
    *[(column, value) for column in ("cost_usd", "duration_ms") for value in ("lots", -5, float("inf"))],
])  # fmt: skip
def test_a_value_that_makes_no_sense_is_shown_as_unknown(site, column, value):
    """Such values can stand in the database from before they were refused."""
    good = {"started_at": "2026-11-03T12:00:00Z", "cost_usd": 0.46, "duration_ms": 98_000, "tokens_in": 9}
    case_id = site.lab.case("euros")
    [tested] = site.run_ids(site.batch({case_id: [passed(**good)]}), case_id)
    by_hand = site.hand_run("Reconcile the week", **good)
    for run_id in (tested, by_hand):
        says_not(site.get(f"/runs/{run_id}"), "unknown")
        site.set("runs", run_id, **{column: value})

    for address in ("/", FOLDER, f"{FOLDER}/tests", f"{FOLDER}/history", f"{FOLDER}/tests/euros"):
        says_not(site.get(address), "garbage", "2026-13", "lots", words(r"-\$?5|\$-|\binf"))
    for row in site.get(f"{FOLDER}/runs").hooks("run"):
        says(row, "unknown")
    for run_id in (tested, by_hand):
        says(site.get(f"/runs/{run_id}"), "unknown")


def nested(levels):
    return "---\nname: deep\ntree: " + "[" * levels + "]" * levels + "\n---\n# Still here\n"


@pytest.mark.parametrize("levels", [200, 3000])
@pytest.mark.parametrize("name", ["notes.md", "skills/deep/SKILL.md"])
def test_deeply_nested_front_matter_does_not_close_a_page(site, name, levels):
    site.edit_folder({name: nested(levels)})

    says(site.get(f"{FOLDER}/files/{name}").hook("file"), "Still here")
    site.get(FOLDER)


@pytest.mark.parametrize("levels", [200, 3000])
def test_deeply_nested_front_matter_of_a_run_does_not_close_its_page(site, levels):
    run_id = site.hand_run("Reconcile the week", work={"report.md": nested(levels)})

    says(site.get(f"/runs/{run_id}"), "report.md", "Still here")
