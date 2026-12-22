"""Scenario 6: a person doubts a grade, checks others on the Grader page, and has a test graded again."""

import shutil
from pathlib import Path

import pytest
from person import words

from evalcore import grader

pytestmark = pytest.mark.e2e

LEDGER, CLEAN = "Reconcile the general ledger", "A day on which both ledgers agree"
CRITERION = "The reply says that there are no breaks"
WHY = "“All positions tie out” says the same."


@pytest.fixture
def app_with_two_graders(app_with_results, tmp_path, monkeypatch):
    """The grader's versions in a copy, with a new one that isn't in use."""
    copy = tmp_path / "grader versions"
    shutil.copytree(Path(grader.__file__).parent / "versions" / "v1", copy / "v1")
    (copy / "current").write_text("v1\n")
    monkeypatch.setenv("EVALCORE_GRADER_VERSIONS", str(copy))
    assert grader.new_version("v1", "Reads the answer twice") == "v2"
    app_with_results.extra_env["EVALCORE_GRADER_VERSIONS"] = str(copy)
    return app_with_results


def test_6_correct_a_grade(app_with_two_graders, person_at, picture):
    app = app_with_two_graders
    person = person_at(app.start())
    person.opens_folder(LEDGER)
    person.goes_to_tab("Tests")
    haiku = person.results_on("Claude Haiku 5.5")
    person.sees("1 of 3 passed", inside=haiku)
    person.follows(CLEAN, inside=haiku)
    person.sees("Failed 1 of 3 tries")
    person.follows(words(r"^Try \d\s+Failed"))

    # The criterion and the test follow at once
    criterion = person.criterion(CRITERION)
    person.verdict_on(criterion, "Failed")
    person.sees("never says in so many words", inside=criterion)
    person.disagrees_with(criterion, WHY)
    person.verdict_on(criterion, "Passed")
    person.sees(WHY, inside=criterion)
    person.sees("Passed all 3 tries")
    person.sees_count("why-failed", 0)

    # So do the counts, and the Grader page
    person.follows("Tests")
    person.sees("2 of 3 passed", inside=haiku)
    person.sees("Passed all 3 tries", inside=person.test_in(haiku, CLEAN))
    person.follows("Grader", inside=person.page.locator("header"))
    person.sees("0 of 1 checked grades were right")
    person.sees(CLEAN, CRITERION, WHY, inside=person.part("correction"))

    # Check one more, which was right
    first = person.part("to-check").first
    person.part("right", inside=first).click()
    person.sees("1 of 2 checked grades were right")
    person.sees_count("correction", 1)
    picture(person, "6_grader_page")

    # Another version of the grader grades the same three tries again
    person.opens_folder(LEDGER)
    person.goes_to_tab("Tests")
    person.follows(CLEAN, inside=haiku)
    agents, form = len(app.agents), person.part("regrade-form")
    person.sees("subscription", inside=form)
    person.decides(form, "grader_version", "v2")
    person.sends(form)
    person.waits_for_the_job("done")
    person.sees("AI grader v2", inside=criterion)
    person.sees("Passed all 3 tries")  # the person's word still counts
    assert len(app.agents) == agents, "the agent ran again"
    picture(person)
