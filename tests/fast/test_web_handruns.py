"""web-read: sessions that a person ran by hand, from the inbox to their page. Hooks: test_web_pages.py.

Opening a page reads in what the hook left in the inbox (DESIGN.md, "Logging real use").
"""

import json

import pytest
from grading_kit import CAUSE, QUOTE, REPORT, USED
from handrun_kit import away_from_real_claude, hand  # noqa: F401 (fixtures)
from run_dirs import answering, call, skill, xlsx
from sample_folder import write
from web_kit import ESTIMATE, FOLDER, Site, model_name, on_day, quoted, says, says_not, words

GL_SKILL = "gl-reconciler:gl-recon"


@pytest.fixture
def by_hand(hand):  # noqa: F811
    return Site(hand.store)


# --- from the inbox -----------------------------------------------------------------------


@pytest.mark.parametrize("first", ["/", FOLDER, f"{FOLDER}/runs", f"{FOLDER}/runs?show=hand"])
def test_a_new_session_shows_up_when_a_page_is_opened(hand, by_hand, first):  # noqa: F811
    hand.fire(hand.used().write("notes/breaks.md").say("Two breaks.").cost(0.25))

    by_hand.get(first)

    [run] = by_hand.get(f"{FOLDER}/runs").hooks("run")
    says(run, "Reconcile November.", words(r"\byou\b"), "$0.25", "9s", "Not checked yet")
    page = by_hand.follow(run, "Reconcile November.")
    says(page, "Not checked yet", "notes/breaks.md", words(r"\bv1\b"), ESTIMATE)
    says(page.hook("got"), "Two breaks.")
    assert not page.hooks("test-setup") and not page.hooks("criterion")


def test_a_recorded_session_shows_its_skill_its_subagent_and_its_file(hand, by_hand):  # noqa: F811
    """The session that was recorded with the real Claude Code."""
    hand.run_hook(hand.recorded())
    by_hand.get("/")
    [run] = hand.store.all("SELECT * FROM runs")

    page = by_hand.get(f"/runs/{run['id']}")

    says(page, "notes/answer.md", model_name("claude-haiku-5-5"), "$0.0039", words(r"\b[89]s"))
    steps = page.hooks("step")
    assert any(GL_SKILL in step.text and "skill" in step.text.lower() for step in steps)
    assert any("gl-reconciler:gl-reconciler" in s.open_text and "I query the GL and subledger" in s.text for s in steps)


def test_a_damaged_session_does_not_break_the_page(hand, by_hand):  # noqa: F811
    write(hand.inbox / "broken" / "meta.json", "{not json")
    hand.fire(hand.used().say("Fine."))

    for address in ("/", FOLDER, f"{FOLDER}/runs"):
        by_hand.get(address)

    assert len(by_hand.get(f"{FOLDER}/runs").hooks("run")) == 1


# --- the page of a session ----------------------------------------------------------------


def test_the_page_shows_what_a_test_try_shows(site):
    run_id = site.hand_run(
        "Reconcile the week", skill("gl:gl-recon"),
        answering(call("mcp__internal-gl__get_balances", account="1000"), "4321.17"),
        final="Two breaks found.", started_at="2026-11-03T12:00:00Z", cost_usd=0.46, duration_ms=98_000,
    )  # fmt: skip

    page = site.get(f"/runs/{run_id}")

    assert "Reconcile the week" in " ".join(page.headings)
    says(page, "$0.46", "1m 38s", ESTIMATE, on_day(2026, 11, 3), words(r"\bv1\b"), "Not checked yet")
    says(page.hook("got"), "Two breaks found.")
    assert len(page.hooks("step")) == 4  # prompt, skill, call, answer
    assert any("Pull balances" in stage.text and "4321.17" in stage.text for stage in page.hooks("stage"))
    page.hook("full-log")
    assert any(href.startswith(FOLDER) for _, href in page.links)


def test_an_unknown_version_cost_and_time_say_unknown(site):
    run_id = site.hand_run("Reconcile the week", known_version=False)

    page = site.get(f"/runs/{run_id}")

    says(page, words(r"version\W{0,5}(is |was )?(unknown|not known)|unknown version"))
    assert len(words("unknown").findall(page.text)) >= 3
    says_not(page, words(r"\bv1\b|\bNone\b|\$0"))


def test_the_files_it_wrote_can_be_read(site):
    book = xlsx({"Breaks": [["cause", "amount"], ["fee", 5]]})
    run_id = site.hand_run("Reconcile the week", work={"out/report.md": REPORT, "out/breaks.xlsx": book})

    says(site.get(f"/runs/{run_id}"), "out/report.md", QUOTE, "out/breaks.xlsx")


def test_files_that_were_not_kept_are_named_with_the_reason(site):
    kept_out = [{"path": "/work/export.csv", "reason": "too_large"}, {"path": "/work/.env", "reason": "credentials"}]
    run_id = site.hand_run("Reconcile the week", left_out=kept_out)

    note = site.get(f"/runs/{run_id}").hook("left-out")

    says(note, "export.csv", words(r"too (large|big)|size"), ".env", words(r"credential|keys?\b|password|secret"))
    says_not(note, "too_large", json.dumps(kept_out[0])[:20])


def test_a_checked_session_shows_its_grades_and_the_test(site):
    run_id = site.hand_run("Reconcile the week")
    site.lab.note_check(run_id, site.lab.case("november", title="Reconcile November"))
    site.grade(run_id, USED, "passed", "The skill was used.")
    site.grade(run_id, CAUSE, "failed", "It gives no cause.", quoted(QUOTE))

    page = site.get(f"/runs/{run_id}")

    says(page, "failed", "Reconcile November")
    says_not(page, "Not checked yet")
    says(page.entry("criterion", "Names the duplicate fee"), "It gives no cause.", QUOTE)
    says_not(site.get(f"{FOLDER}/runs").entry("run", "Reconcile the week"), "Not checked yet")


def test_a_session_never_counts_as_a_test_result(site):
    run_id = site.hand_run("Reconcile the week")
    site.lab.note_check(run_id, site.lab.case("november"))
    site.grade(run_id, USED, "passed", "Used.")
    site.grade(run_id, CAUSE, "passed", "Named.", quoted(QUOTE))

    for address in ("/", FOLDER, f"{FOLDER}/tests", f"{FOLDER}/history"):
        says_not(site.get(address), "1 of 1")
