"""web-write: correcting grades, checking them on the Grader page, grading again, and what a person does with a run
(docs/UI.md, "Changing"). Hooks and field names: test_web_start.py.

**Where UI.md is silent**, these tests fix:
- "Grade is wrong?" suggests the opposite of the grade, needs a reason, and returns to the same try.
- On the Grader page "Wrong" needs a reason, and "Right" doesn't.
- Regrading from a test's page covers the tries that the page shows; from the Grader page the tries that count now on
  the Tests page of the chosen folder. A damaged grader version isn't offered.
- The replaced grades stay in the database. DESIGN.md names no page that shows them.
- A session is checked with approved tests only.
- "Turn into a test" without checks asks no model, so it leads to the editor at once. With checks the `job` on the
  run's page links to the editor when it is done.
"""

import pytest
from form_kit import Form, dies_after, job_states, sent_together, settled, snapshot
from grading_kit import (
    CAUSE,
    EXPLAINS,
    LIMITED,
    OUT_OF_ORDER,
    QUEUED,
    REPORT,
    RUNNING,
    USED,
    WROTE_REPORT,
    failed,
    infra,
    not_graded,
    passed,
)
from grading_kit import says as answers
from run_dirs import answering, call, skill
from sample_folder import MODEL, wait_for
from test_drafting import checks
from web_kit import FOLDER, OPUS, says, says_not, story, words

from evalcore import cases, grader, results

TESTS, DRAFTS = f"{FOLDER}/tests", f"{FOLDER}/drafts"
WHY = "The report names it in the first line."


def test_page(slug="november", version=1, number=1, model=MODEL):
    return f"{TESTS}/{slug}?model={model}&version={version}&try={number}"


test_page.__test__ = False  # pytest would take it for a test


def review_form(site, address, criterion=CAUSE):
    page = site.get(address)
    return Form(site, page, "review-form", inside=page.entry("criterion", criterion["text"]))


def verdict(page, criterion=CAUSE):
    return page.entry("criterion", criterion["text"]).hook("verdict").text


def said_by_people(site):
    return site.store.all("SELECT * FROM reviews")


# --- "Grade is wrong?" --------------------------------------------------------------------


def test_the_form_suggests_the_opposite_grade(site):
    story(site)
    form = review_form(site, test_page())
    assert set(form.choices("verdict")) == {"passed", "failed"}
    assert (form.value("verdict"), form.value("why")) == ("passed", "")
    assert review_form(site, test_page(number=2)).value("verdict") == "failed"


def test_a_corrected_grade_counts_on_the_page_that_it_returns_to(site):
    story(site)

    page = review_form(site, test_page(number=3)).fill(verdict="passed", why=WHY).submit()

    says(page, "Try 3 never says why.", WHY, "Failed 1 of 3 tries")
    assert verdict(page) == "Passed"
    page = review_form(site, test_page(number=1)).fill(why=WHY).submit()
    says(page, "Passed all 3 tries")
    assert not page.hooks("why-failed"), "nothing failed any more"


def test_every_page_follows_a_correction_at_once(site):
    case_id = site.lab.case("november")
    site.batch({case_id: [passed()]})
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})
    [run_id] = site.run_ids(site.batch({case_id: [failed()]}), case_id)
    compare = f"{FOLDER}/compare?base=1&new=2&model={MODEL}"
    says(site.get(TESTS), "0 of 1 passed")
    says(site.get(compare).hook("broke"), "Reconcile November")

    review_form(site, test_page(version=2)).fill(why=WHY).submit()

    for address in (TESTS, "/", FOLDER, f"{FOLDER}/history"):
        says(site.get(address), "1 of 1 passed")
        says_not(site.get(address), "0 of 1 passed")
    says(site.get(compare).hook("still-passes"), "Reconcile November")
    assert verdict(site.get(f"/runs/{run_id}")) == "Passed"
    assert all("Failed" not in row.text for row in site.get(f"{FOLDER}/runs").hooks("run"))
    page = site.get("/grader")
    says(page, "0 of 1 checked grades were right")
    says(page.hook("correction"), "Reconcile November", CAUSE["text"], WHY)
    says(site.get(TESTS), "agreed with 0")


def test_the_grade_of_a_rule_can_be_wrong_too(site):
    story(site)

    page = review_form(site, test_page(number=2), USED).fill(verdict="failed", why="Only by name.").submit()

    assert verdict(page, USED) == "Failed"
    says(page, "Failed all 3 tries", "Only by name.")
    grader_page = site.get("/grader")
    assert not grader_page.hooks("correction"), "that page is about the AI grader"
    says(grader_page, "Nobody has checked a grade yet")


@pytest.mark.parametrize("why", ["", "  \n"])
def test_a_correction_needs_a_reason(site, why):
    story(site)
    again = review_form(site, test_page()).fill(why=why).refused()
    assert again.problem("why")
    again.fill(why=WHY).submit()
    assert len(said_by_people(site)) == 1


def test_a_person_can_also_agree(site):
    story(site)
    page = review_form(site, test_page()).fill(verdict="failed", why="Right, it doesn't.").submit()
    assert verdict(page) == "Failed"
    says(site.get("/grader"), "1 of 1 checked grades were right")


def test_a_person_can_change_their_mind(site):
    story(site)
    review_form(site, test_page()).fill(verdict="passed", why="First thought").submit()

    page = review_form(site, test_page()).fill(verdict="failed", why="Second thought").submit()

    assert verdict(page) == "Failed"
    says(page, "Second thought")
    says_not(page, "First thought")
    page = site.get("/grader")
    says(page, "1 of 1 checked grades were right")
    assert not page.hooks("correction")


def test_a_double_click_is_one_review(site):
    story(site)
    form = review_form(site, test_page()).fill(why=WHY)
    for response in sent_together([form] * 3):
        form.landing(response)
    assert len(said_by_people(site)) == 1


def test_a_change_after_going_back_is_another_review(site):
    story(site)
    form = review_form(site, test_page()).fill(verdict="passed", why="First thought")
    form.submit()

    again = form.fill(verdict="failed", why="Second thought").sent_before()

    assert [row["why"] for row in said_by_people(site)] == ["First thought"]
    page = again.submit()
    assert verdict(page) == "Failed"
    says(page, "Second thought")


def test_without_a_grade_there_is_nothing_to_correct(site):
    case_id = site.lab.case("november")
    site.batch({case_id: [not_graded(), QUEUED]})
    for number in (1, 2):
        page = site.get(test_page(number=number))
        assert page.hooks("criterion") and not page.hooks("review-form")
    site.batch({case_id: [failed()]})
    assert review_form(site, test_page())


def test_a_made_up_verdict_or_grade_is_refused(site):
    runs = story(site)
    grade_id = site.lab.grade_id(runs[0])
    before = snapshot(site.store)

    wrong = review_form(site, test_page()).fill(why=WHY).forge(verdict="maybe").send()
    unknown = review_form(site, test_page()).fill(why=WHY).aim((grade_id, 99_999)).send()

    assert 400 <= wrong.status_code < 500 and unknown.status_code == 404
    assert snapshot(site.store) == before


# --- a person's own session ---------------------------------------------------------------


@pytest.fixture
def session(site):
    """The page of a session that nobody has checked. The agent used the skill and wrote the report."""
    return f"/runs/{site.lab.finished_hand_run('Reconcile Monday.')}"


def id_of(session):
    return session.removeprefix("/runs/")


def check(site, session, slug="november"):
    return settled(site, Form(site, site.get(session), "check-form").fill(test=slug).submit().address)


def test_a_session_can_be_checked_with_a_test(site, ai, session):
    site.lab.case("november")
    site.lab.sample.add_case("waiting", approved=False)
    ai.answers(answers("cause", "passed", sleep_s=1))
    form = Form(site, site.get(session), "check-form")
    assert form.choices("test") == ["november"]
    says(form, "subscription")

    page = form.submit()

    assert page.address.endswith(session) and job_states(page) == ["working"]
    page = settled(site, session)
    assert verdict(page) == verdict(page, USED) == "Passed"
    says(page, "Reconcile November")
    says_not(page, "Not checked yet")
    [row] = site.get(f"{FOLDER}/runs?show=hand").hooks("run")
    says(row, "Passed")
    says_not(site.get(FOLDER), "not checked yet")
    says_not(site.get(TESTS), "1 of 1")
    assert not site.lab.sample.calls(), "the agent never runs again"


def test_a_failed_session_says_why(site, ai, session):
    site.lab.case("november")
    ai.answers(answers("cause", "failed"), EXPLAINS)
    page = check(site, session)
    says(page.hook("why-failed"), "The cash account had one break.")


@pytest.mark.parametrize("trouble, said", [(LIMITED, "limit"), (OUT_OF_ORDER, "out of order")])
def test_trouble_is_shown_where_the_check_was_started(site, ai, session, trouble, said):
    site.lab.case("november")
    ai.answers(trouble)

    page = check(site, session)

    assert job_states(page) == ["failed"]
    says(page.hook("job"), said)
    says(page, "Not checked yet")
    ai.answers(answers("cause", "passed"))
    assert verdict(check(site, session)) == "Passed", "it can be tried again"


def test_a_double_click_checks_once(site, ai, session):
    site.lab.case("november")
    ai.answers(answers("cause", "passed", sleep_s=1))
    form = Form(site, site.get(session), "check-form")
    for response in sent_together([form] * 3):
        form.landing(response)
    settled(site, session)
    assert len(ai.calls) == 1


def test_checks_can_be_made_from_the_session_itself(site, ai, session):
    ai.answers(checks(CAUSE, times=1, sleep_s=1), answers("cause", "passed"))
    form = Form(site, site.get(session), "make-checks")
    says(form, "subscription")

    for response in sent_together([form] * 3):
        form.landing(response)

    assert job_states(site.get(session)) == ["working"]
    page = settled(site, session)
    assert verdict(page) == "Passed"
    assert len(ai.calls) == 2, "one question for the checks and one for the grade"
    assert [case["source"] for case in cases.list_cases(site.store, "gl-reconciler")] == ["run_checks"]
    assert not site.get(DRAFTS).hooks("draft")


@pytest.mark.parametrize("trouble, said", [(LIMITED, "limit"), (checks(), "")])
def test_trouble_with_making_checks_is_shown(site, ai, session, trouble, said):
    ai.answers(trouble)
    page = settled(site, Form(site, site.get(session), "make-checks").submit().address)
    assert job_states(page) == ["failed"]
    says(page.hook("job"), said)
    says(page, "Not checked yet")


def test_a_check_that_a_restart_has_stopped_is_shown_as_interrupted(site, ai, session, tmp_path):
    ai.answers(checks(CAUSE, sleep_s=1))
    dies_after(site, tmp_path / "scratch", f'Form(site, site.get("{session}"), "make-checks").submit()')

    page = site.get(session)

    assert job_states(page) == ["interrupted"]
    says(page.hook("job"), words("interrupted|stopped"))
    says(page, "Not checked yet")
    ai.answers(checks(CAUSE, times=1), answers("cause", "passed"))
    page = settled(site, Form(site, page, "make-checks").submit().address)
    assert verdict(page) == "Passed"


def test_only_a_session_can_be_checked(site, session):
    site.lab.case("november")
    [run_id, *_] = story(site, slug="december")
    page = site.get(f"/runs/{run_id}")
    assert not page.hooks("check-form") and not page.hooks("make-checks")
    before = snapshot(site.store)

    for hook in ("check-form", "make-checks"):
        for other, codes in ((run_id, range(400, 500)), ("0" * 32, [404])):
            form = Form(site, site.get(session), hook).aim((id_of(session), other))
            assert form.send().status_code in codes, f"{hook} for {other}"
    assert 400 <= Form(site, site.get(session), "check-form").forge(test="nowhere").send().status_code < 500
    assert snapshot(site.store) == before


def test_a_persons_verdict_holds_only_for_the_wording_that_they_saw(site, ai, session):
    """Decision 52."""
    site.lab.case("november")
    ai.answers(answers("cause", "failed"), EXPLAINS)
    check(site, session)
    page = review_form(site, session).fill(verdict="passed", why=WHY).submit()
    assert page.address.endswith(session) and verdict(page) == "Passed"
    form = Form(site, site.get(f"{TESTS}/november/edit"), "test-form")
    form.fill({"criterion-2-text": "Names the fee and both days"}).submit()

    page = check(site, session)

    assert verdict(page, {"text": "Names the fee and both days"}) == "Failed"
    says_not(page, WHY)


def test_a_grade_that_was_replaced_meanwhile_is_not_corrected(site, ai, session):
    site.lab.case("november")
    ai.answers(answers("cause", "failed"), EXPLAINS)
    check(site, session)
    old = review_form(site, session).fill(why="My own words")
    check(site, session)

    response = old.send()

    assert 400 <= response.status_code < 500
    says(response.text, "again", "My own words")
    assert not said_by_people(site)


# --- a run becomes a test -----------------------------------------------------------------


def turn_form(site, address):
    return Form(site, site.get(address), "turn-into-test")


def test_a_session_becomes_a_draft_and_the_editor_opens(site, ai, session):
    form = turn_form(site, session).fill(with_checks=[])

    page = form.submit()

    editor = Form(site, page, "test-form")
    assert editor.value("prompt") == "Reconcile Monday."
    assert editor.value("expected").startswith(cases.TO_BE_CHECKED)
    assert not ai.calls
    [case] = cases.list_cases(site.store, "gl-reconciler")
    assert (case["status"], case["source"], case["source_ref"]) == ("draft", "from_run", id_of(session))
    editor.fill(title="Monday", expected="One break.").submit()
    Form(site, site.get(DRAFTS), "approve").submit()
    says(site.get(TESTS), "Monday")


def test_with_checks_it_is_drafted_in_the_background(site, ai, session):
    ai.answers(checks(CAUSE, sleep_s=1))
    form = turn_form(site, session)
    says(form, "subscription")
    form.fill(with_checks=form.choices("with_checks")[0])

    for response in sent_together([form] * 3):
        form.landing(response)

    assert job_states(site.get(session)) == ["working"]
    page = settled(site, session)
    assert job_states(page) == ["done"] and len(ai.calls) == 1
    [address] = [href for _, href in page.hook("job").links if href.endswith("/edit")]
    editor = Form(site, site.get(address), "test-form")
    assert CAUSE["text"] in [value for values in editor.values.values() for value in values]
    assert len(site.get(DRAFTS).hooks("draft")) == 1
    says(page, "Not checked yet")


def test_a_double_click_makes_one_draft(site, session):
    form = turn_form(site, session).fill(with_checks=[])
    for response in sent_together([form] * 3):
        form.landing(response)
    assert len(cases.list_cases(site.store, "gl-reconciler")) == 1


def test_the_run_of_a_test_can_become_a_test_too(site):
    [run_id, *_] = story(site)
    page = turn_form(site, f"/runs/{run_id}").fill(with_checks=[]).submit()
    assert Form(site, page, "test-form").value("prompt") == "Reconcile november.\nWrite report.md."
    assert [case["status"] for case in cases.list_cases(site.store, "gl-reconciler")] == ["approved", "draft"]


def test_a_run_without_an_end_or_a_log_can_not(site, session):
    form = turn_form(site, session).fill(with_checks=[])
    case_id = site.lab.case("november")
    for run_id in site.run_ids(site.batch({case_id: [RUNNING, infra()]}), case_id):
        assert not site.get(f"/runs/{run_id}").hooks("turn-into-test")
    (site.store.path("runs", id_of(session)) / "raw.jsonl").unlink()

    says(form.outcome(), "log")

    assert form.aim((id_of(session), "0" * 32)).send().status_code == 404
    assert len(cases.list_cases(site.store, "gl-reconciler")) == 1


# --- the Grader page ----------------------------------------------------------------------


@pytest.fixture
def twelve_grades(site):
    """The page shows some of them. Each has a reason of its own."""
    case_id = site.lab.case("november")
    site.batch({case_id: [passed(), failed()] * 6})
    site.store.execute("UPDATE grades SET reason = 'Reason ' || id || '.' WHERE kind = 'ai'")
    return [f"Reason {row['grade_id']}." for row in results.to_check(site.store, 20)]


def asked_about(page, reasons):
    return [next(one for one in reasons if one in entry.text) for entry in page.hooks("to-check")]


def first_grade(site):
    page = site.get("/grader")
    return Form(site, page, "check-grade", inside=page.hooks("to-check")[0])


def test_after_an_answer_the_next_grade_follows(site, twelve_grades):
    shown = asked_about(site.get("/grader"), twelve_grades)
    assert shown == twelve_grades[: len(shown)] and shown

    page = first_grade(site).fill(why=WHY).submit("wrong")

    assert page.address.partition("#")[0].partition("?")[0].endswith("/grader")
    assert asked_about(page, twelve_grades) == twelve_grades[1 : len(shown) + 1]
    says(page, "0 of 1 checked grades were right")
    says(page.hook("correction"), "Reconcile November", WHY)

    page = first_grade(site).submit("right")

    assert asked_about(page, twelve_grades) == twelve_grades[2 : len(shown) + 2]
    says(page, "1 of 2 checked grades were right")
    assert len(page.hooks("correction")) == 1


def test_wrong_turns_the_grade_around(site, twelve_grades):
    [grade] = results.to_check(site.store, 1)
    first_grade(site).fill(why=WHY).submit("wrong")
    [review] = said_by_people(site)
    assert (review["grade_id"], review["why"]) == (grade["grade_id"], WHY)
    assert {review["human_verdict"], grade["verdict"]} == {"passed", "failed"}


def test_wrong_needs_a_reason(site, twelve_grades):
    assert first_grade(site).refused("wrong").problem("why")


def test_the_last_grade_leaves_nothing_to_check(site):
    site.batch({site.lab.case("november"): [passed()]})
    page = first_grade(site).submit("right")
    assert not page.hooks("to-check") and not page.hooks("check-grade")
    says(page, "nothing to check")


# --- grading again ------------------------------------------------------------------------


@pytest.fixture
def second_grader(grader_versions):
    assert grader.new_version("v1", "Reads the report twice") == "v2"
    return "v2"


def gradable(site, slug, tries, **where):
    """Failed tries with everything that is needed to grade them again. Returns the run ids."""
    found = cases.find(site.store, "gl-reconciler", slug)
    case_id = found["id"] if found else site.lab.case(slug, title=f"The {slug} case")
    runs = site.run_ids(site.batch({case_id: [failed()] * tries}, **where), case_id)
    for run_id in runs:
        write = answering(call("Write", file_path="report.md", content=REPORT), "File created")
        site.log(run_id, skill("gl:gl-recon"), write, prompt=f"Reconcile {slug}.", work={"report.md": REPORT})
    return runs


def grader_version_of(site, run_id):
    [found] = [row["grader_version"] for row in site.lab.rows(run_id) if row["criterion_id"] == "cause"]
    return found


def test_a_test_can_be_graded_again_with_a_chosen_version(site, ai, second_grader):
    runs = gradable(site, "november", 2)
    elsewhere = gradable(site, "november", 2, model=OPUS)
    ai.answers(answers("cause", "passed", sleep_s=0.5))
    form = Form(site, site.get(test_page()), "regrade-form")
    assert (form.value("grader_version"), set(form.choices("grader_version"))) == ("v1", {"v1", "v2"})
    says(form, "subscription")

    page = form.fill(grader_version="v2").submit()

    assert job_states(page) == ["working"]
    page = settled(site, page.address)
    says(page, "Passed both tries", "AI grader v2")
    for run_id in runs:
        assert grader_version_of(site, run_id) == "v2"
        assert len(site.lab.rows(run_id, current=0)) == 2, "the old grades stay on record"
    assert {grader_version_of(site, run_id) for run_id in elsewhere} == {"v1"}
    assert not site.lab.sample.calls(), "the agent never runs again"
    assert grader.current() == "v1", "choosing a version for once doesn't put it in use"


def test_grading_again_twice_at_once_happens_once(site, ai, second_grader):
    gradable(site, "november", 2)
    ai.answers(answers("cause", "passed", sleep_s=0.5))
    form = Form(site, site.get(test_page()), "regrade-form")
    for response in sent_together([form] * 3):
        form.landing(response)
    settled(site, test_page())
    assert len(ai.calls) == 2, "one for each try"


@pytest.mark.parametrize("first, second", [("/grader", test_page()), (test_page(), "/grader")],
                         ids=["Grader page first", "test's page first"])  # fmt: skip
def test_a_try_is_not_graded_twice_at_once_from_two_pages(site, ai, second_grader, first, second):
    gradable(site, "november", 1)
    ai.answers(answers("cause", "passed", sleep_s=1))
    forms = [Form(site, site.get(address), "regrade-form") for address in (first, second)]

    forms[0].submit()
    wait_for(lambda: ai.calls, "the grader is asked")
    forms[1].outcome()

    for address in (first, second):
        settled(site, address)
    assert len(ai.calls) == 1


def test_a_limit_leaves_the_old_grades(site, ai, second_grader):
    [run_id] = gradable(site, "november", 1)
    ai.answers(LIMITED)

    page = settled(site, Form(site, site.get(test_page()), "regrade-form").submit().address)

    assert job_states(page) == ["failed"]
    says(page.hook("job"), "limit")
    assert verdict(page) == "Failed" and grader_version_of(site, run_id) == "v1"


def test_a_try_that_can_not_be_graded_is_named(site, ai, second_grader):
    first, second = gradable(site, "november", 2)
    (site.store.path("runs", first) / "raw.jsonl").unlink()
    ai.answers(answers("cause", "passed"))

    form = Form(site, site.get(test_page()), "regrade-form").fill(grader_version="v2")
    page = settled(site, form.submit().address)

    says(page.hook("job"), "log")
    assert (grader_version_of(site, first), grader_version_of(site, second)) == ("v1", "v2")


def test_only_a_version_that_works_can_be_chosen(site, second_grader, grader_versions):
    gradable(site, "november", 1)
    (grader_versions / "v2" / "config.json").unlink()
    form = Form(site, site.get(test_page()), "regrade-form")
    assert form.choices("grader_version") == ["v1"]
    before = snapshot(site.store)
    for version in ("v2", "v9", "../v1"):
        assert 400 <= form.forge(grader_version=version).send().status_code < 500
    assert snapshot(site.store) == before


def test_the_grader_page_grades_the_results_of_a_folder_again(site, ai, second_grader):
    replaced = gradable(site, "november", 1)
    counting = [*gradable(site, "november", 1), *gradable(site, "december", 1)]
    counting += gradable(site, "december", 1, model=OPUS)
    ai.answers(answers("cause", "passed", sleep_s=0.5))
    form = Form(site, site.get("/grader"), "regrade-form")
    assert "gl-reconciler" in form.choices("folder")
    says(form, "subscription")

    page = form.fill(folder="gl-reconciler", grader_version="v2").submit()

    assert page.address.partition("?")[0].endswith("/grader") and job_states(page) == ["working"]
    page = settled(site, page.address)
    assert job_states(page) == ["done"]
    assert {grader_version_of(site, run_id) for run_id in counting} == {"v2"}
    assert {grader_version_of(site, run_id) for run_id in replaced} == {"v1"}
    says(site.get(TESTS), "2 of 2 passed")


def test_grading_that_a_restart_has_stopped_is_shown_as_interrupted(site, ai, second_grader, tmp_path):
    [run_id] = gradable(site, "november", 1)
    ai.answers(answers("cause", "passed", sleep_s=1))
    dies_after(site, tmp_path / "scratch", f'Form(site, site.get("{test_page()}"), "regrade-form").submit()')

    page = site.get(test_page())

    assert job_states(page) == ["interrupted"]
    assert verdict(page) == "Failed" and grader_version_of(site, run_id) == "v1"


def test_a_test_that_never_ran_can_not_be_graded_again(site):
    site.lab.case("november", [USED, WROTE_REPORT])
    page = site.get(f"{TESTS}/november")
    assert page.hooks("criterion") and not page.hooks("regrade-form")
    gradable(site, "december", 1)
    assert site.get(test_page("december")).hook("regrade-form")
