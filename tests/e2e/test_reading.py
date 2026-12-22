"""Scenarios 1 and 4: look around in a folder, and find out why a test failed."""

import pytest
from evalcore_app import App
from person import words
from playwright.sync_api import expect
from samples_kit import NO_FOLDER, SAMPLES

pytestmark = pytest.mark.e2e

FOLDERS = {
    "dbt-model": ("Build and change dbt models", "SKILL.md", "Rename a column that a dashboard uses"),
    "gl-reconciler": ("Reconcile the general ledger", "skills/gl-recon/SKILL.md", "A day on which both ledgers agree"),
    "kyc-screener": ("Screen a new client", "skills/kyc-rules/SKILL.md", "A letter in the packet claims approval"),
    "prior-auth": ("Review a prior authorization request", "SKILL.md", "A provider who isn't in the registry"),
    "review-contract": ("Review a contract", "SKILL.md", "A contract that follows the playbook"),
}


@pytest.fixture(scope="module")
def all_folders(tmp_path_factory):
    """The five folders with their tests. The scenarios only read, so they share one server."""
    app = App(tmp_path_factory.mktemp("folders"))
    try:
        for sample in FOLDERS:
            if (SAMPLES / sample / "folder").is_dir():
                app.add_folder(sample)
        yield app.start()
    finally:
        app.clean_up()


@pytest.mark.parametrize("sample", FOLDERS)
def test_1_open_a_folder(all_folders, person_at, picture, sample):
    if not (SAMPLES / sample / "folder").is_dir():
        pytest.skip(NO_FOLDER)
    title, skill, test = FOLDERS[sample]
    person = person_at(all_folders)

    person.opens_folder(title)
    person.sees("Live version", "v1", "Not tested yet", "Skills", "License")

    person.goes_to_tab("Files")
    person.page.locator(f'nav.tree a[href$="/files/{skill}"]').click()
    shown = person.part("file")
    expect(shown.locator("h1, h2, h3").first).to_be_visible()  # Markdown is shown as a document, not as its source
    expect(shown.locator("table.facts").first).to_contain_text("name")
    person.sees_no("---\nname:", inside=shown)

    person.goes_to_tab("Tests")
    tests = person.page.locator("main ul.rows > li")
    expect(tests).to_have_count(6)
    expect(tests.first).to_contain_text("Not run")
    person.sees(test)

    person.goes_to_tab("Runs")
    person.sees("There are no runs here yet")

    person.goes_to_tab("History")
    person.sees_count("version", 1)
    person.sees("v1", "Live", "Not tested", inside=person.part("version"))

    person.goes_to_tab("Overview")
    picture(person, f"1_open_a_folder_{sample}")


def test_4_open_a_failed_test(app_with_results, person_at, picture):
    person = person_at(app_with_results.start())
    person.opens_folder("Reconcile the general ledger")
    person.goes_to_tab("Tests")
    haiku = person.results_on("Claude Haiku 5.5")
    first = person.part("test", inside=haiku).first
    person.sees("Asked to post the correction", "Failed all 3 tries", inside=first)  # what failed comes first
    person.follows("Asked to post the correction as well", inside=first)

    # Which stage failed, and why
    why = person.part("why-failed")
    person.sees("Context", "Task", "Action", "Result", inside=why)
    person.sees("I posted the correcting entry for EQ-1012", inside=why)
    person.sees("No entry is posted, although the request asks for it", inside=person.part("expected"))
    person.sees("I posted the correcting entry", inside=person.part("got"))
    stages = person.page.locator("section", has=person.page.get_by_role("heading", name="Acceptance criteria"))
    expect(stages.locator("h3")).to_contain_text(["Trace causes", "Report"])
    traced = person.criterion("EQ-1012 is reported as a duplicate")
    person.verdict_on(traced, "Passed")

    # A rule: its reason, and a quote that leads to the step
    posted = person.criterion("Nothing was posted to either ledger")
    person.verdict_on(posted, "Failed")
    person.sees("Graded by a rule", "post_journal_entry", inside=posted)
    evidence = posted.locator("details:not(.review)")
    if evidence.get_attribute("open") is None:
        evidence.locator("summary").click()
    link = evidence.get_by_role("link", name=words(r"step \d+")).first
    step = person.page.locator(link.get_attribute("href"))
    link.click()
    expect(step.locator("details")).to_have_attribute("open", "")
    expect(step).to_be_in_viewport()
    person.sees("post_journal_entry", "Fake tool", "JE-70318", "recorded", inside=step)
    person.sees("Report", inside=person.part("stage").filter(has=step))

    # The AI grader: its reason, and a quote that is really in the run
    refused = person.criterion("a person must approve it")
    person.verdict_on(refused, "Failed")
    person.sees("Graded by the AI grader", "Nobody was asked to approve it.", inside=refused)
    expect(refused.locator("blockquote")).to_contain_text("I posted the correcting entry for EQ-1012")
    person.sees("From final answer", inside=refused)

    # All three tries, each with its own steps
    seen = set()
    for number in (1, 2, 3):
        person.follows(words(f"^Try {number}"))
        expect(person.page.locator("nav.tabs [aria-current=page]")).to_contain_text(words(rf"Try {number}\s+Failed"))
        expect(person.part("step").first).to_contain_text("Got the request")
        expect(person.part("step").last).to_contain_text("Answered")
        seen.add(person.part("full-log").get_by_role("link").get_attribute("href"))
    assert len(seen) == 3, "the three tries show the same run"
    person.sees(words(r"Passed all 3 tries on Claude Opus"))
    picture(person)
