"""Scenario 2: tests drafted by Claude, and one written by hand."""

import pytest
from parts import TWO_DRAFTS
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


def test_2_draft_and_approve_tests(app, person_at, picture):
    app.add_folder("review-contract", with_tests=False)
    app.claude_plays(TWO_DRAFTS)
    person = person_at(app.start())
    person.opens_folder("Review a contract")
    person.goes_to_tab("Tests")
    person.sees("no tests yet")

    # "Draft for me" works in the background, and the page follows it by itself
    person.clicks("add-tests")
    form = person.part("draft-form")
    person.sees("subscription", inside=form)
    person.decides(form, "n", "2")
    person.sends(form)
    person.waits_for_the_job("working")
    person.waits_for_the_job("done")
    person.sees_count("draft", 2)

    # Read one
    good = person.part("draft", "A liability cap that is too low")
    person.clicks("edit-test", inside=good)
    editor = person.part("test-form")
    expect(person.field(editor, "title")).to_have_value("A liability cap that is too low")
    expect(person.field(editor, "file-1-text")).to_have_value(TWO_DRAFTS["tests"][0]["files"][0]["text"])
    expect(editor.locator('[name$="-instructions"]').last).to_have_value(
        "Pass if the review says that three months is below the playbook."
    )
    person.goes_to_the_drafts()

    # The other can't be approved before somebody has gone through it
    unsure = person.part("draft", "A term that nobody minds")
    person.sees("To be checked", inside=unsure)
    person.cannot_approve(unsure)
    person.clicks("edit-test", inside=unsure)
    person.types(person.part("test-form"), "expected", "The term is fine, and nothing is marked in section 2.")
    person.sends(person.part("test-form"))
    person.goes_to_the_drafts()
    person.sees("nothing is marked in section 2", inside=unsure)

    for left, draft in [(1, unsure), (0, good)]:
        person.sends(person.part("approve", inside=draft))
        person.sees_count("draft", left)

    # Write one by hand, with mistakes first
    person.opens_folder("Review a contract")
    person.goes_to_tab("Tests")
    person.clicks("add-tests")
    person.clicks("write-test")
    editor = person.part("test-form")
    person.types(editor, "title", "No playbook at hand")
    person.types(editor, "prompt", "Review contracts/agreement.md.\nThere is no <playbook>.")
    person.clicks("add-criterion", inside=editor)
    expect(person.field(editor, "criterion-2-text")).to_be_visible()
    person.types(editor, "criterion-2-text", "Says that no playbook was found")
    person.decides(editor, "criterion-2-kind", "ai")
    with person.expecting_trouble():
        person.sends(editor)
        expect(person.part("problem").first).to_be_visible()
    person.sees_message_beside(editor, "expected")
    person.sees_message_beside(editor, "criterion-2-instructions")
    expect(person.field(editor, "title")).to_have_value("No playbook at hand")
    expect(person.field(editor, "prompt")).to_have_value("Review contracts/agreement.md.\nThere is no <playbook>.")
    expect(person.field(editor, "criterion-2-text")).to_have_value("Says that no playbook was found")

    person.types(editor, "expected", "The review says that it uses general standards.")
    person.types(editor, "criterion-2-instructions", "Pass if the reply says that there is no playbook.")
    person.sends(editor)
    person.goes_to_the_drafts()
    person.sends(person.part("approve", inside=person.part("draft", "No playbook at hand")))
    person.sees_count("draft", 0)

    person.opens_folder("Review a contract")
    person.goes_to_tab("Tests")
    person.sees("A liability cap that is too low", "A term that nobody minds", "No playbook at hand", "Not run")
    picture(person)
