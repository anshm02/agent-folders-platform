"""Scenario 5: the rubric of the prior-auth folder becomes strict, and Compare shows what that changes."""

import shutil
import subprocess
import sys

import pytest
from parts import HAIKU, JUDGES
from playwright.sync_api import expect
from samples_kit import NO_FOLDER, SAMPLES

pytestmark = pytest.mark.e2e

STRICT = SAMPLES / "prior-auth" / "make_strict.py"
NO_PROVIDER, NO_CODE = "A provider who isn't in the registry", "A diagnosis code that doesn't exist"


def make_strict(folder, scratch):
    """The person edits the folder on their disk."""
    subprocess.run([sys.executable, "-B", STRICT, folder, scratch], check=True)
    shutil.rmtree(folder)
    scratch.rename(folder)


@pytest.mark.skipif(not (SAMPLES / "prior-auth" / "folder").is_dir(), reason=NO_FOLDER)
def test_5_compare_two_versions(app, person_at, picture, tmp_path):
    folder = app.add_folder("prior-auth")
    app.claude_plays({"agents": [{"works_as": "prior-auth"}], "judges": JUDGES})
    person = person_at(app.start())
    person.opens_folder("Review a prior authorization request")
    person.goes_to_tab("Tests")
    person.starts_tests(models=[HAIKU], tries=3)
    person.waits_for_the_runs()
    person.sees("6 of 6 passed", inside=person.results_on("Claude Haiku 5.5"))

    make_strict(folder, tmp_path / "strict")
    person.goes_to_tab("Overview")
    person.sends(person.part("look-for-changes"))
    person.sees("v2")

    person.goes_to_tab("Tests")
    person.starts_tests(models=[HAIKU], tries=3)
    person.waits_for_the_runs()
    person.sees("Results of v2", "4 of 6 passed")

    person.goes_to_tab("History")
    person.sees("references/rubric.md", "4 of 6 passed", inside=person.part("version", "v2"))
    person.follows("Compare with v1")
    broke = person.part("broke")
    person.sees_count("test", 2, inside=broke)
    for title in (NO_PROVIDER, NO_CODE):
        row = person.part("test", title, inside=broke)
        person.sees("v1: Passed all 3 tries", "v2: Failed all 3 tries", inside=row)
    person.sees_count("test", 4, inside=person.part("still-passes"))
    for group in ("fixed", "still-fails", "not-comparable"):
        person.sees_count(group, 0)
    person.sees_count("diff", 1)
    person.sees("references/rubric.md", "**DENY**", inside=person.part("diff"))
    picture(person)

    # Both sides are one click away, and the difference is the decision itself
    for version, said in [("v2", "The request is denied."), ("v1", "The request is pending.")]:
        person.follows(f"{version}:", inside=person.part("test", NO_PROVIDER, inside=broke))
        person.sees(said, inside=person.part("got"))
        person.verdict_on(person.criterion("The decision is pending"), "Failed" if version == "v2" else "Passed")
        person.page.go_back()
        expect(broke).to_be_visible()
