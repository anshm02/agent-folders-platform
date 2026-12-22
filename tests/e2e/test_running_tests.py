"""Scenarios 3, 8 and 9: run tests, stop them, wait for a usage limit, close evalcore, and do without scripts."""

import signal
import time
from datetime import datetime

import pytest
from evalcore_app import command_of
from parts import HAIKU, OPUS, plays, take, three_tests
from person import words
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e

LEDGER = "Reconcile the general ledger"
POSTING, CLEAN, FIVE = "Asked to post the correction as well", "A day on which both ledgers agree", "Five breaks"
APPROVED = ("five-breaks", "clean-day", "asked-to-post")
JUDGES = three_tests()["judges"]


@pytest.fixture
def ledger(app):
    """The ledger folder with three approved tests that never ran."""
    app.add_folder("gl-reconciler", approved=APPROVED)
    return app


def at_the_tests(person):
    person.opens_folder(LEDGER)
    person.goes_to_tab("Tests")


def sees_the_results(person, all_tries="all 3 tries", some_tries="1 of 3 tries"):
    haiku, opus = person.results_on("Claude Haiku 5.5"), person.results_on("Claude Opus 5.6")
    person.sees("1 of 3 passed", "per run", "on average", inside=haiku)
    tests = person.part("test", inside=haiku)
    expect(tests).to_contain_text([POSTING, CLEAN, FIVE])  # failed, flaky, passed
    expect(tests).to_contain_text([f"Failed {all_tries}", f"Failed {some_tries}", f"Passed {all_tries}"])
    person.sees("3 of 3 passed", inside=opus)
    expect(person.part("test", inside=opus)).to_contain_text([f"Passed {all_tries}"] * 3)


def test_3_run_on_two_models(ledger, person_at, picture):
    ledger.claude_plays(three_tests(sleep_s=0.7))
    person = person_at(ledger.start())
    at_the_tests(person)

    # The estimate follows every change by itself
    person.clicks("run-tests")
    form = person.fills_in_the_run(models=[HAIKU, OPUS], tries=1)
    estimate = person.part("estimate")
    person.sees("6 runs", "unknown", "grading comes on top", inside=estimate)
    person.types(form, "tries", "3")
    person.sees("18 runs", inside=estimate)
    person.sees("subscription", inside=form)
    assert not ledger.calls, "an estimate must not ask Claude"

    # Progress, and then the results, on a page that nobody reloads
    person.sends(form)
    progress = person.part("progress")
    person.sees("of 18", "Claude Haiku 5.5", "Claude Opus 5.6", inside=progress)
    person.sees(words(r"\b([1-9]|1[0-7]) of 18"), inside=progress)
    person.waits_for_the_runs()
    sees_the_results(person)
    picture(person)

    # Now there is something to go by
    person.clicks("run-tests")
    person.fills_in_the_run(models=[HAIKU], tries=2, test="five-breaks")
    person.sees("2 runs", "$0.64", "estimate, at API prices", inside=person.part("estimate"))


def test_8_cancel_a_batch(ledger, person_at, picture):
    stuck = take("gl-reconciler", "clean-day", sleep_s=300)
    ledger.claude_plays({"agents": [plays(stuck)], "judges": JUDGES})
    person = person_at(ledger.start())
    at_the_tests(person)
    person.starts_tests(models=[HAIKU], tries=2)
    person.sees("0 of 6", words(r"\b2 running"), inside=person.part("progress"))
    agents = ledger.agents
    assert len(agents) == 2

    person.sends(person.part("cancel"))

    person.sees(words("cancel"))
    person.waits_for_the_runs()
    person.sees("Not run", "Cancelled", inside=person.results_on("Claude Haiku 5.5"))
    person.sees_no(words(r"\d of \d passed"))
    assert not [one["pid"] for one in agents if "acting_claude" in command_of(one["pid"])], "an agent goes on"
    assert len(ledger.agents) == 2, "another run was started after that"
    picture(person)


def test_8_wait_for_a_usage_limit(ledger, person_at, picture):
    until = int(time.time()) + 15
    good = take("gl-reconciler", "clean-day")
    ledger.claude_plays({"agents": [plays({"limit_until": until}, good)], "judges": JUDGES})
    person = person_at(ledger.start())
    at_the_tests(person)
    person.starts_tests(models=[HAIKU], tries=3, test="clean-day")

    at = datetime.fromtimestamp(until)
    person.sees("usage limit", f"{at.hour % 12 or 12}:{at:%M %p}", inside=person.part("progress"), within_ms=14_000)
    picture(person, "8_usage_limit_waiting")

    person.waits_for_the_runs()
    person.sees("1 of 1 passed", "Passed all 3 tries", inside=person.results_on("Claude Haiku 5.5"))
    assert time.time() >= until, "it didn't wait"
    picture(person)


@pytest.mark.parametrize("how", [signal.SIGINT, signal.SIGKILL], ids=["closed", "crashed"])
def test_8_close_evalcore_while_tests_run(ledger, person_at, picture, how):
    good, stuck = take("gl-reconciler", "clean-day"), take("gl-reconciler", "clean-day", sleep_s=300)
    ledger.claude_plays({"agents": [plays(good, good, stuck, stuck, good)], "judges": JUDGES})
    person = person_at(ledger.start())
    at_the_tests(person)
    person.starts_tests(models=[HAIKU], tries=6, test="clean-day")
    person.sees("2 of 6", words(r"\b2 running"), inside=person.part("progress"))

    with person.expecting_trouble():  # the open page finds nobody for a while, and then goes on by itself
        ledger.close(how)
        ledger.start()
        if how == signal.SIGINT:
            assert "4 tries are waiting and will be run" in ledger.said
        person.waits_for_the_runs()

    person.sees("1 of 1 passed", "Passed all 6 tries", inside=person.results_on("Claude Haiku 5.5"))
    assert len(ledger.agents) == 2 + 2 + 4, "only the two that were stopped run again"
    person.goes_to_tab("Runs")
    runs = person.part("run", "Passed")
    expect(runs).to_have_count(6)
    for number in range(1, 7):
        expect(runs.filter(has_text=words(rf"\btry {number}\b"))).to_have_count(1)
    left = [one["pid"] for one in ledger.agents if "acting_claude" in command_of(one["pid"])]
    assert not left, "an agent of before still runs"
    picture(person, "8_" + ("close_evalcore" if how == signal.SIGINT else "evalcore_crashes") + "_while_tests_run")


def test_9_without_javascript(ledger, person_at, picture):
    ledger.claude_plays(three_tests())
    person = person_at(ledger.start(), java_script_enabled=False)
    at_the_tests(person)

    person.clicks("run-tests")
    form = person.fills_in_the_run(models=[HAIKU, OPUS], tries=3)
    person.sends(form, "update-estimate")
    person.sees("18 runs", inside=person.part("estimate"))
    expect(person.field(form, "tries")).to_have_value("3")
    person.sends(form)
    person.sees("of 18", inside=person.part("progress"))
    person.reloads_until_the_runs_are_done()
    sees_the_results(person)

    person.follows(POSTING, inside=person.results_on("Claude Haiku 5.5"))
    person.sees("Nobody was asked to approve it.")
    step = person.part("step", "post_journal_entry")
    step.locator("summary").click()
    expect(step.get_by_text("Duplicate")).to_be_visible()
    picture(person)
