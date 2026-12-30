"""The app that people use, in a real browser: from a folder to "Ready to use", and somebody who was asked for help."""

import shutil

import pytest
from playwright.sync_api import expect

from evalcore import cases

pytestmark = pytest.mark.e2e

EXAMPLE = "examples/invoice-review"
PHONE, DESK = {"width": 390, "height": 844}, {"width": 1280, "height": 900}
SOON_MS = 40_000


@pytest.fixture
def new_app(app):
    app.pages = []
    app.claude_plays({"agents": [{"works_as": "invoices", "sleep_s": 0.1}], "judges": {}, "drafting_s": 0.3})
    return app.start()


@pytest.fixture
def example(tmp_path, pytestconfig):
    return shutil.copytree(pytestconfig.rootpath / EXAMPLE, tmp_path / "work" / "invoice-review")


def connects(person, folder):
    person.page.locator("[data-files]").set_input_files(folder)


def presses(person, name):
    person.page.get_by_role("button", name=name, exact=True).first.click()


def sees(person, text, timeout=10_000):
    expect(person.page.locator("main")).to_contain_text(text, timeout=timeout)


def fits_on_a_phone(person):
    person.page.set_viewport_size(PHONE)
    over = person.page.evaluate("document.documentElement.scrollWidth - innerWidth")
    assert over <= 0, f"{person.page.url} is {over} pixels too wide"
    person.page.set_viewport_size(DESK)


def has_tests(person, example):
    person.opens("/")
    connects(person, example)
    sees(person, "Generate 20 tests", SOON_MS)
    presses(person, "Generate tests")
    sees(person, "20 tests to review", SOON_MS)


def approve_all(app):
    for case in cases.drafts(app.store, "invoice-review"):
        cases.approve(app.store, case["id"], "Ansh", case["version"])


def test_from_a_folder_to_ready_to_use(new_app, person_at, example, picture):
    ansh = person_at(new_app)
    ansh.opens("/")
    sees(ansh, "Connect a folder")
    fits_on_a_phone(ansh)
    has_tests(ansh, example)
    fits_on_a_phone(ansh)
    picture(ansh, "v1-to-review")

    ansh.follows("Review tests")
    presses(ansh, "Approve")
    expect(ansh.page.locator(".where")).to_contain_text("2 of 20")
    fits_on_a_phone(ansh)
    second = ansh.page.url
    ansh.follows("Not right")
    ansh.page.get_by_label("What’s wrong with this test?").fill("Use other amounts.")
    presses(ansh, "Rewrite test")
    expect(ansh.page.locator(".where")).to_contain_text("3 of 20")
    ansh.page.goto(second)
    sees(ansh, "Rewritten.", SOON_MS)  # the page changes by itself
    approve_all(new_app)  # the rest; one by one is in the fast tests

    ansh.opens("/folders/invoice-review")
    presses(ansh, "Run tests")
    sees(ansh, "Running your tests")
    sees(ansh, "2 tests failed", SOON_MS)
    picture(ansh, "v1-results")

    ansh.follows("See what went wrong")
    sees(ansh, "What the agent did")
    fits_on_a_phone(ansh)
    picture(ansh, "v1-failed")
    ansh.follows("Fix the skill")
    sees(ansh, "didn’t follow the highlighted rule")

    skill = example / "skills" / "flag-exceptions" / "SKILL.md"
    better = skill.read_text().replace("add up to the total.", "add up to the total. Add the lines up yourself.")
    better = better.replace("in the vendor list.", "in the vendor list. Compare the account number every time.")
    skill.write_text(better)
    ansh.follows("Update folder")
    connects(ansh, example)
    sees(ansh, "Your folder changed", SOON_MS)
    presses(ansh, "Run tests")
    sees(ansh, "All 20 tests passed once", SOON_MS)
    presses(ansh, "Run 2 more times")
    sees(ansh, "Ready to use", SOON_MS)
    fits_on_a_phone(ansh)
    picture(ansh, "v1-ready")


def test_somebody_else_reviews_with_a_link_and_only_the_keyboard(new_app, person_at, example, picture):
    ansh, priya = person_at(new_app), person_at(new_app)
    has_tests(ansh, example)
    for case in cases.drafts(new_app.store, "invoice-review")[2:]:
        cases.approve(new_app.store, case["id"], "Ansh", case["version"])
    ansh.opens("/folders/invoice-review/ask")
    ansh.page.get_by_label("Their name").fill("Priya Raman")
    presses(ansh, "Create link")
    link = ansh.page.locator("[data-link]").input_value()

    priya.page.goto(link)
    press_until_at(priya, "Start review")
    picture(priya, "v1-guest")
    for _ in range(2):
        expect(priya.page.locator(".topbar")).to_contain_text("Reviewing as Priya Raman")
        press_until_at(priya, "Approve")
    sees(priya, "Thank you, Priya Raman")
    names = [case["approved_by"] for case in cases.in_use(new_app.store, "invoice-review")]
    assert names.count("Priya Raman") == 2


def press_until_at(person, name):
    """Tab to a button or link, see that it can be seen there, and press Enter."""
    page = person.page
    for _ in range(30):
        page.keyboard.press("Tab")
        found = page.evaluate("[document.activeElement.innerText.trim(), getComputedStyle(document.activeElement).outlineStyle]")
        if found[0] == name:
            assert found[1] != "none", f"nobody can see that {name!r} is where the keyboard is"
            with page.expect_navigation():
                page.keyboard.press("Enter")
            return
    raise AssertionError(f"the keyboard never came to {name!r}")


def test_another_folder_replaces_this_one_only_after_a_question(new_app, person_at, example, tmp_path):
    ansh = person_at(new_app)
    ansh.opens("/")
    connects(ansh, example)
    sees(ansh, "Generate 20 tests", SOON_MS)
    other = tmp_path / "shop" / "skills" / "pay"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("---\nname: pay\ndescription: Pays.\n---\nNever pay twice.\n")

    ansh.opens("/folders/invoice-review/update")
    with ansh.expecting_trouble():  # the answer is a 409
        connects(ansh, tmp_path / "shop")
        sees(ansh, "aren’t in the folder you chose. Is it the right one?")
    assert ansh.page.url.endswith("/update")
    presses(ansh, "Yes, use this folder")
    ansh.page.wait_for_url("**/folders/invoice-review?said=updated")


def test_a_page_that_changes_by_itself_keeps_the_place_of_the_keyboard(app, person_at, example):
    app.pages = []
    app.claude_plays({"agents": [], "judges": {}, "drafting_s": 1.5})
    ansh = person_at(app.start())
    ansh.opens("/")
    connects(ansh, example)
    sees(ansh, "Generate 20 tests", SOON_MS)
    presses(ansh, "Generate tests")
    sees(ansh, "Generating your tests")

    ansh.page.locator("summary", has_text="Everyday requests").focus()
    ansh.page.evaluate("document.querySelector('[data-live]').dataset.seen = 'before'")
    sees(ansh, "20 tests to review", SOON_MS)  # the page was replaced several times
    assert not ansh.page.locator("[data-seen]").count()
    assert "Everyday requests" in ansh.page.evaluate("document.activeElement.innerText")
    expect(ansh.page.locator("#announce")).to_have_text("20 tests to review")


def test_what_cannot_be_connected_says_why_and_the_page_goes_on(new_app, person_at, example, tmp_path):
    ansh = person_at(new_app)
    empty = tmp_path / "notes"
    empty.mkdir()
    (empty / "readme.md").write_text("Nothing here.")
    ansh.opens("/")
    with ansh.expecting_trouble():  # the answer is a 422
        connects(ansh, empty)
        sees(ansh, "We found no skills in this folder")
    connects(ansh, example)
    sees(ansh, "Generate 20 tests", SOON_MS)
