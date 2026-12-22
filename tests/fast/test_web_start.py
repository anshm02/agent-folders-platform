"""web-write: starting and stopping test runs, and looking for a new version (docs/UI.md, "Changing").

Tests and drafts: test_web_edit.py. Grades and runs: test_web_grade.py. Attacks on posts, and what holds for every
form: test_web_posts.py. form_kit.py fills in and sends the forms.

**Interface.** As in web-read: `create_app(store, worker=None)`. The addresses of the pages are those of UI.md, and
other pages are reached through links. Nobody needs to know the address of a post: the form has it. A post that is
accepted answers 303 and leads to a page that shows what came of it. One that isn't gives a 4xx and the form again,
with everything that was typed. An unknown id gives a 404.

**Stable hooks** (`data-test="..."`), also for tests/e2e.

| Link | From | To |
|---|---|---|
| `run-tests` | Tests, and a test's page | the page with `run-form` |
| `add-tests` | Tests | the page with `draft-form` and the two links below |
| `write-test` | Add tests | the page with an empty `test-form` |
| `edit-test` | a test's page, and each `draft` | the page with its `test-form` |

| Form | On | Fields |
|---|---|---|
| `run-form` | its own page | see below |
| `cancel` | each `progress` | |
| `look-for-changes` | Overview | |
| `draft-form` | Add tests | `n` |
| `approve` `delete-draft` | each `draft` on the Drafts page | |
| `approve-all` | Drafts | |
| `approve-and-run` | Drafts | `models`, `tries` |
| `test-form` | writing and editing a test | see below |
| `review-form` | each graded `criterion` | `verdict` (passed, failed), `why` |
| `check-grade` | each `to-check` on the Grader page | `why` |
| `check-form` | a hand run | `test` (a slug) |
| `make-checks` | a hand run | |
| `turn-into-test` | any finished run | `with_checks` |
| `regrade-form` | a test's page, the Grader page | `grader_version`; on the Grader page also `folder` |

Fields of `run-form`: `version` and `also` (numbers of versions; `also` may be empty), `models`, `tests` (all, failed,
one), `test` (a slug), `tries`.

Fields of `test-form`: `title`, `prompt`, `expected`, `tools` (YAML), `tries`, `timeout_s`. For each file, from 1:
`file-1-path`, `file-1-text` (only of a text file that belongs to the test), `file-1-remove`. For each criterion, from
1: `criterion-1-text`, `criterion-1-kind` (rule, ai), `criterion-1-stage` (an id or empty), `criterion-1-instructions`,
`criterion-1-type` (of the rule), `criterion-1-settings` (YAML, without the type), `criterion-1-remove`.

| Button | In | Does |
|---|---|---|
| `update-estimate` | `run-form` | shows the form again with the estimate for these choices |
| `add-file` `add-criterion` | `test-form` | shows the form again with an empty row at the end; stores nothing |
| `right` `wrong` | `check-grade` | |

The main button of any other form has no hook.

| Element | Is |
|---|---|
| `estimate` | the estimate, in `run-form` |
| `problem` | a message about wrong input. The field, or the group it is in, names its id in `aria-describedby` |
| `draft` | a draft on the Drafts page |
| `job` | background work, where it was started; `data-state` is working, done, failed or interrupted |
| `newer` | on a refused save: the version that somebody else has saved meanwhile |

**Where UI.md is silent**, the tests of this file fix:
- The form offers the three current models and those that the folder was tested with. The latter are ticked.
- Three tries, or as many as the test says when it was opened from a test's page.
- "Failed only" on several models starts for each model the tests that failed on it.
- Sending one form twice starts one batch, also when the two reach different processes. A form that is opened again
  starts another one.
- With a model that the folder never ran, minutes, tokens and cost are "unknown" as a whole. A part of a sum would
  look like the sum.
"""

import json
import shutil

import pytest
from form_kit import Form, opened, query_of, sent_together, snapshot
from grading_kit import QUEUED, RESETS_AT, RUNNING, USED, failed, passed
from sample_folder import MODEL
from web_kit import ESTIMATE, FOLDER, OPUS, Site, model_name, says, says_not, words

from evalcore import cases

SONNET = "claude-sonnet-5-6"
TESTS = f"{FOLDER}/tests"
UNKNOWN = words(r"\bunknown\b")


def run_form(site, address=TESTS):
    return opened(site, address, "run-tests", "run-form")


def queued(site):
    """(version, test, model, try) of everything that waits to run."""
    rows = site.store.all(
        "SELECT v.number, c.slug, r.model, r.try_no FROM runs r JOIN cases c ON c.id = r.case_id "
        "JOIN folder_versions v ON v.id = r.version_id WHERE r.status = 'queued'"
    )
    found = sorted(tuple(row.values()) for row in rows)
    assert len(set(found)) == len(found), f"something is queued twice: {found}"
    return found


def batches(site):
    return site.store.all("SELECT * FROM batches ORDER BY id")


@pytest.fixture
def two_tests(site):
    return {slug: site.lab.case(slug, title=f"The {slug} case") for slug in ("fees", "freight")}


# --- the form -----------------------------------------------------------------------------


def test_the_form_offers_what_can_run(site, two_tests):
    site.lab.sample.add_case("waiting", approved=False)
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})

    form = run_form(site)

    assert (form.value("version"), set(form.choices("version"))) == ("2", {"1", "2"}), "the live version"
    assert (form.value("tests"), set(form.choices("tests"))) == ("all", {"all", "failed", "one"})
    assert set(form.choices("test")) - {""} == {"fees", "freight"}, "a draft can't run"
    assert {MODEL, SONNET, OPUS} <= set(form.choices("models")) and form.values["models"]
    assert form.value("tries") == "3"
    assert form.value("also") == ""
    says(form, "subscription", "grading comes on top")
    assert not batches(site)


def test_the_models_of_the_last_results_are_ticked(site, two_tests):
    site.batch({two_tests["fees"]: [passed()]}, model=OPUS)
    assert run_form(site).values["models"] == [OPUS]


def test_from_a_tests_page_that_test_is_chosen_with_its_own_tries(site, two_tests):
    site.lab.case("own", run={"tries": 5})

    form = run_form(site, f"{TESTS}/own")

    assert (form.value("tests"), form.value("test"), form.value("tries")) == ("one", "own", "5")


def test_without_an_approved_test_there_is_nothing_to_start(site):
    site.lab.sample.add_case("waiting", approved=False)
    page = site.get(TESTS)
    assert page.hook("add-tests"), "this is what a person can do now"
    if page.hooks("run-tests"):
        assert run_form(site).refused().problem("tests")
    assert not batches(site)


# --- starting -----------------------------------------------------------------------------


def test_all_tests_run_on_every_chosen_model_as_often_as_asked(site, two_tests):
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})

    page = run_form(site).fill(version=1, models=[MODEL, OPUS], tests="all", tries=2).submit()

    assert queued(site) == sorted(
        (1, slug, model, number) for slug in two_tests for model in (MODEL, OPUS) for number in (1, 2)
    )
    assert page.address.partition("?")[0].endswith(TESTS), "it returns to the Tests page"
    says(page.hook("progress"), "0 of 8", words(r"\bv1\b"), model_name(MODEL), model_name(OPUS))
    assert len(batches(site)) == 1


def test_one_test_can_run_alone(site, two_tests):
    run_form(site).fill(tests="one", test="freight", models=[MODEL], tries=1).submit()
    assert queued(site) == [(1, "freight", MODEL, 1)]


def test_failed_only_goes_by_model(site, two_tests):
    fees, freight = two_tests.values()
    site.batch({fees: [failed(), passed()], freight: [passed(), passed()]})
    site.batch({fees: [passed()], freight: [failed()]}, model=OPUS)

    run_form(site).fill(tests="failed", models=[MODEL, OPUS], tries=1).submit()

    assert queued(site) == [(1, "fees", MODEL, 1), (1, "freight", OPUS, 1)]


def test_failed_only_without_a_failed_test_starts_nothing(site, two_tests):
    site.batch({case_id: [passed()] for case_id in two_tests.values()})
    again = run_form(site).fill(tests="failed", models=[MODEL]).refused()
    says(again.problem("tests"), "failed")


@pytest.mark.parametrize("field, value", [
    ("tries", ""), ("tries", "0"), ("tries", "11"), ("tries", "many"), ("tries", "1.5"), ("models", []),
    ("models", ["--dangerously-skip-permissions"]), ("version", "99"), ("version", "live"), ("tests", "some"),
    ("also", "99"),
])  # fmt: skip
def test_a_wrong_choice_is_told_beside_its_field(site, two_tests, field, value):
    form = run_form(site).fill(tests="one", test="freight", tries=7, models=[MODEL])

    form.forge({field: value})
    before = snapshot(site.store)
    response = form.send()

    assert 400 <= response.status_code < 500
    assert snapshot(site.store) == before
    if field in ("tries", "models") and "--" not in str(value):  # what a person can do; the rest is forged
        assert form.refused().problem(field)


@pytest.mark.parametrize("slug", ["waiting", "nowhere"])
def test_only_an_approved_test_of_the_folder_can_be_started(site, two_tests, slug):
    site.lab.sample.add_case("waiting", approved=False)
    before = snapshot(site.store)

    response = run_form(site).fill(models=[MODEL]).forge(tests="one", test=slug).send()

    assert 400 <= response.status_code < 500
    assert snapshot(site.store) == before


def test_a_test_whose_workspace_is_gone_is_named(site):
    site.lab.case("shop", title="The shop", workspace="shop")

    again = run_form(site).fill(models=[MODEL]).refused()

    says(again.page, "shop")
    assert again.page.hooks("problem")


def test_the_same_form_starts_one_batch(site, two_tests):
    form = run_form(site).fill(models=[MODEL], tries=1)

    first = form.landing(form.send())
    second = form.landing(form.send())

    assert first == second
    assert len(batches(site)) == 1 and len(queued(site)) == 2


def test_a_double_click_starts_one_batch(site, two_tests):
    form = run_form(site).fill(models=[MODEL], tries=1)

    for response in sent_together([form] * 4):
        form.landing(response)

    assert len(batches(site)) == 1


def test_two_processes_start_one_batch(site, two_tests):
    """Such as when evalcore was restarted, and the browser sends the form again."""
    form = run_form(site).fill(models=[MODEL], tries=1)

    form.landing(form.send())
    form.landing(form.send(client=Site(site.store, site.lab).client))

    assert len(batches(site)) == 1


def test_only_what_failed_starts_once_too(site, two_tests):
    """After the first click nothing counts as failed any more, because it runs again."""
    site.batch({two_tests["fees"]: [failed()], two_tests["freight"]: [passed()]})
    form = run_form(site).fill(tests="failed", models=[MODEL], tries=1)

    places = [form.landing(response) for response in [form.send(), form.send(), *sent_together([form] * 3)]]

    assert len(set(places)) == 1
    assert queued(site) == [(1, "fees", MODEL, 1)] and len(batches(site)) == 2


def test_other_choices_in_a_form_that_was_sent_are_not_dropped(site, two_tests):
    """The browser's Back, another choice, and the same button."""
    form = run_form(site).fill(tests="one", test="fees", models=[MODEL], tries=1)
    form.submit()

    again = form.fill(test="freight", models=[OPUS]).sent_before()

    assert queued(site) == [(1, "fees", MODEL, 1)]
    again.submit()
    assert queued(site) == [(1, "fees", MODEL, 1), (1, "freight", OPUS, 1)]


def test_a_form_that_is_opened_again_starts_another_batch(site, two_tests):
    for _ in range(2):
        run_form(site).fill(tests="one", test="fees", models=[MODEL], tries=1).submit()
    assert len(batches(site)) == 2


# --- two versions -------------------------------------------------------------------------


def test_the_same_tests_can_run_on_a_second_version_too(site, two_tests):
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})

    page = run_form(site).fill(version=2, also=1, models=[MODEL], tries=1).submit()

    assert queued(site) == [(number, slug, MODEL, 1) for number in (1, 2) for slug in ("fees", "freight")]
    assert len(page.hooks("progress")) == 2
    chosen = query_of(page.link("compare"))
    assert (chosen["base"], chosen["new"]) == ("1", "2")
    site.get(page.link("compare"))


def test_what_failed_on_one_version_runs_on_both(site, two_tests):
    """Otherwise there would be nothing to compare."""
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})
    site.batch({two_tests["fees"]: [failed()], two_tests["freight"]: [passed()]})

    run_form(site).fill(version=2, also=1, tests="failed", models=[MODEL], tries=1).submit()

    assert queued(site) == [(1, "fees", MODEL, 1), (2, "fees", MODEL, 1)]


def test_two_versions_and_a_double_click_make_two_batches(site, two_tests):
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})
    form = run_form(site).fill(version=2, also=1, models=[MODEL], tries=1)

    sent_together([form] * 3)

    assert sorted(batch["version_id"] for batch in batches(site)) == sorted(
        row["id"] for row in site.store.all("SELECT id FROM folder_versions")
    )


def test_a_version_is_not_compared_with_itself(site, two_tests):
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})
    form = run_form(site).fill(version=2, models=[MODEL])
    assert form.forge(also=2).refused_or_forged("also")


# --- the estimate -------------------------------------------------------------------------


def known(site, case_id, model=MODEL):
    """Two minutes, half a dollar and 10,500 tokens a run."""
    outcome = passed(duration_ms=120_000, cost_usd=0.50, tokens_in=10_000, tokens_out=500)
    site.batch({case_id: [outcome]}, model=model)


def estimate_for(site, **choices):
    """What the page says without JavaScript, after a click on "update"."""
    return run_form(site).fill(choices).press("update-estimate")


def test_the_estimate_comes_from_earlier_runs_of_the_test(site, two_tests):
    known(site, two_tests["fees"])

    form = estimate_for(site, tests="one", test="fees", models=[MODEL], tries=4)

    assert (form.value("test"), form.value("tries")) == ("fees", "4"), "the choices stay"
    says(
        form.page.hook("estimate"), words(r"\b4 runs"), words(r"\b4(\.0)? min"), words(r"\b42[,.\s]?(000|k)\b"),
        "$2.00", ESTIMATE, "same test", "grading comes on top",
    )  # fmt: skip
    says_not(form.page.hook("estimate"), UNKNOWN)


def test_a_test_that_never_ran_is_estimated_by_the_model(site, two_tests):
    known(site, two_tests["fees"])

    estimate = estimate_for(site, tests="all", models=[MODEL], tries=2).page.hook("estimate")

    says(estimate, words(r"\b4 runs"), "$2.00", words(r"\bmodel\b"))
    says_not(estimate, "same test", UNKNOWN)


@pytest.mark.parametrize("models", [[OPUS], [MODEL, OPUS]], ids=["alone", "beside a known one"])
def test_a_model_that_never_ran_is_unknown_and_not_guessed(site, two_tests, models):
    known(site, two_tests["fees"])

    form = estimate_for(site, tests="one", test="fees", models=models, tries=2)

    says(form.page.hook("estimate"), words(rf"\b{2 * len(models)} runs"), UNKNOWN)
    says_not(form.page.hook("estimate"), "$", words(r"\d min"))


def test_a_second_version_doubles_the_estimate(site, two_tests):
    known(site, two_tests["fees"])
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})

    form = estimate_for(site, version=2, also=1, tests="one", test="fees", models=[MODEL], tries=2)

    says(form.page.hook("estimate"), words(r"\b4 runs"), "$2.00")


def test_an_estimate_of_nothing_says_what_is_missing(site, two_tests):
    assert estimate_for(site, models=[]).problem("models")


# --- progress and cancel ------------------------------------------------------------------


def test_cancel_stops_this_batch_only(site, two_tests):
    first = site.batch({two_tests["fees"]: [RUNNING, QUEUED, QUEUED]})
    second = site.batch({two_tests["freight"]: [QUEUED]}, model=OPUS)
    [*_, before] = batches(site)
    section = site.get(TESTS).entry("progress", "of 3")

    page = Form(site, _page_of(section), "cancel", inside=section).submit()

    assert page.address.partition("?")[0].endswith(TESTS)
    says(page.entry("progress", "of 3"), "cancel")
    status = {batch["id"]: batch["status"] for batch in batches(site)}
    assert (status[first], status[second]) == ("cancelled", before["status"])
    assert [run["status"] for run in site.lab.runs(first)] == ["running", "infra_error", "infra_error"]
    assert queued(site) == [(1, "freight", OPUS, 1)]


def _page_of(element):
    while element.parent:
        element = element.parent
    return element


def test_cancelling_at_once_brings_the_earlier_results_back(site):
    """Decision 68. On every page, and they can be graded again."""
    case_id = site.lab.case("fees", title="The fees case")
    site.batch({case_id: [failed()] * 3})
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})
    site.batch({case_id: [passed()] * 3})
    site.batch({case_id: [QUEUED] * 3})

    Form(site, site.get(TESTS), "cancel").submit()

    for address in (TESTS, "/", FOLDER):
        says(site.get(address), "1 of 1 passed")
    says(site.get(f"{FOLDER}/history").entry("version", "v2"), "1 of 1 passed")
    says(site.get(f"{FOLDER}/compare?base=1&new=2&model={MODEL}").hook("fixed"), "The fees case")
    page = site.get(f"{TESTS}/fees?model={MODEL}&version=2&try=1")
    says(page, "Passed all 3 tries")
    assert page.hooks("regrade-form")


def test_a_batch_that_waits_for_a_limit_can_be_cancelled(site, two_tests):
    batch = site.batch({two_tests["fees"]: [QUEUED]})
    site.store.execute("UPDATE rate_limit SET until = ?", (RESETS_AT * 2,))
    page = site.get(TESTS)
    says(page.hook("progress"), "limit")

    after = Form(site, page, "cancel").submit()

    assert batches(site)[0]["status"] == "cancelled" and batches(site)[0]["finished_at"]
    assert not after.hooks("progress"), "nothing is left to do"
    assert site.lab.runs(batch)[0]["status"] == "infra_error"


def test_cancelling_too_late_changes_nothing(site, two_tests):
    batch = site.batch({two_tests["fees"]: [QUEUED]})
    form = Form(site, site.get(TESTS), "cancel")
    site.lab.finish(site.lab.runs(batch)[0], passed())
    site.set("batches", batch, status="done", finished_at="2026-12-22T10:00:00Z")
    before = snapshot(site.store)

    form.submit()

    assert snapshot(site.store) == before


def test_what_does_not_exist_can_not_be_cancelled(site, two_tests):
    batch = site.batch({two_tests["fees"]: [QUEUED]})
    form = Form(site, site.get(TESTS), "cancel").aim((batch, 999))
    before = snapshot(site.store)

    assert form.send().status_code == 404
    assert snapshot(site.store) == before


def test_a_batch_belongs_to_its_folder(site, two_tests):
    other = site.lab.sample.root / "other"
    (other / "skills").mkdir(parents=True)
    site.lab.sample.register(other, "second")
    site.batch({two_tests["fees"]: [QUEUED]})
    assert not site.get("/folders/second/tests").hooks("progress")

    form = Form(site, site.get(TESTS), "cancel")
    if "gl-reconciler" in json.dumps([form.element.attrs, form.values]):
        assert form.aim(("gl-reconciler", "second")).send().status_code == 404
        assert batches(site)[0]["status"] != "cancelled"


# --- a new version ------------------------------------------------------------------------


def versions(site):
    return site.store.all("SELECT * FROM folder_versions ORDER BY number")


def edit_on_disk(site):
    (site.lab.sample.source / "assets" / "policy.txt").write_text("Tolerance: 0.75\n")


def test_looking_for_changes_records_a_new_version(site):
    form = Form(site, site.get(FOLDER), "look-for-changes")
    edit_on_disk(site)

    page = form.submit()

    says(page, words(r"\bv2\b"))
    [_, new] = versions(site)
    assert json.loads(new["files_changed"]) == ["assets/policy.txt"]
    says(site.get(f"{FOLDER}/history").entry("version", "v2"), "assets/policy.txt")
    says(site.get(f"{FOLDER}/files/assets/policy.txt"), "0.75")
    assert run_form_version(site) == "2"


def run_form_version(site):
    site.lab.case("late")
    return run_form(site).value("version")


def test_without_a_change_it_says_so(site):
    page = Form(site, site.get(FOLDER), "look-for-changes").submit()

    says(page, "nothing changed")
    assert len(versions(site)) == 1
    says_not(site.get(FOLDER), "nothing changed")


def test_looking_twice_records_one_version(site):
    form = Form(site, site.get(FOLDER), "look-for-changes")
    edit_on_disk(site)

    for response in sent_together([form] * 3):
        form.landing(response)

    assert len(versions(site)) == 2


def test_a_folder_that_is_gone_is_not_an_unchanged_one(site):
    form = Form(site, site.get(FOLDER), "look-for-changes")
    shutil.move(site.lab.sample.source, site.lab.sample.source.with_name("moved"))

    page = form.outcome()

    says(page, words(r"(can't|cannot|couldn't|not|no longer) .*(found|there|find)|is gone|is missing"))
    says_not(page, "nothing changed")
    assert len(versions(site)) == 1


# --- addresses ----------------------------------------------------------------------------


def test_an_unknown_folder_gives_a_404(site, two_tests):
    for form in (run_form(site), Form(site, site.get(FOLDER), "look-for-changes")):
        before = snapshot(site.store)
        assert form.aim(("gl-reconciler", "nowhere")).send().status_code == 404, form.hook
        assert snapshot(site.store) == before


@pytest.mark.parametrize("slug", ["new", "run", "edit", "add"])
def test_a_test_may_have_the_name_of_a_page(site, slug):
    """Its address must not be taken by a form."""
    site.lab.case(slug, (USED,), title="An unlucky name")
    says(site.get(f"{TESTS}/{slug}"), "An unlucky name")
    assert cases.find(site.store, "gl-reconciler", slug)
    assert opened(site, f"{TESTS}/{slug}", "edit-test", "test-form").value("title") == "An unlucky name"
