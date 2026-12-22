"""web-read: a test's page and a run's page, down to the single step. Hooks and addresses: test_web_pages.py.

What these tests fix where UI.md is silent:

- `?try=` counts from 1. Without it the page may choose; every other try is one click away.
- Expected result, criteria and test setup are those of the test version that the tries ran.
- A stage that the agent comes back to is a second stretch: the order of the steps comes first.
- "No JSON unless a person opens it": a step's input and answer, and the full log, are in the page (or, for the log,
  one link away), but closed.
"""

import json
import os
import re
import time

import pytest
from grading_kit import (
    CAUSE,
    POLITE,
    QUEUED,
    QUOTE,
    REPORT,
    USED,
    WROTE_REPORT,
    failed,
    infra,
    not_graded,
    passed,
    tried,
)
from run_dirs import answering, call, denied, skill, subagent, unanswered
from run_dirs import failed as went_wrong
from sample_folder import MODEL
from web_kit import (
    ANSWER,
    BALANCES,
    ESTIMATE,
    FEE_NOTE,
    FOLDER,
    NOT_IN_RUN,
    OPUS,
    Page,
    invented,
    model_name,
    on_day,
    quoted,
    says,
    says_not,
    seen,
    story,
    story_passed,
    words,
)

from evalcore import reviews


def address(slug="november", model=MODEL, version=1, number=None):
    return f"{FOLDER}/tests/{slug}?model={model}&version={version}" + (f"&try={number}" if number else "")


def one_run(site, *criteria, slug="november", outcome=None, **changes):
    """A test with one try. Returns the run's id. Every test checks that a skill was used; if `criteria` don't,
    that is added and has passed."""
    added = [] if USED in criteria else [USED]
    case_id = site.lab.case(slug, [*criteria, *added], **changes)
    [run_id] = site.run_ids(site.batch({case_id: [outcome or tried(final_text="Done.")]}), case_id)
    if criteria and added:
        site.grade(run_id, USED, "passed", "The skill was used.")
    return run_id


@pytest.fixture(params=["test", "run"])
def page_of(request, site):
    """The same detail is on a test's page and on the run's own page."""

    def read(run_id, slug="november"):
        return site.get(address(slug, number=1) if request.param == "test" else f"/runs/{run_id}")

    return read


# --- the result ---------------------------------------------------------------------------


def test_the_head_says_what_ran_and_what_came_of_it(site):
    story(site)

    page = site.get(address(number=1))

    assert "Reconcile November" in page.headings
    says(page, "Failed 2 of 3 tries", model_name(MODEL), words(r"\bv1\b"), "1m 38s", "$0.46", ESTIMATE)
    says(page, on_day(2026, 11, 3))
    assert any(href.split("?")[0].endswith(f"{FOLDER}/tests") for _, href in page.links), "no way back"


def test_the_results_of_other_models_are_one_click_away(site):
    story(site)
    case_id = site.store.one("SELECT id FROM cases")["id"]
    batch = site.batch({case_id: [story_passed(final_text="Answer of Opus.")] * 3}, model=OPUS)
    for run_id in site.run_ids(batch, case_id):
        site.log(run_id, final="Answer of Opus.")

    page = site.get(address(number=1))
    says(page, words(r"passed (all 3|3 of 3)"), model_name(OPUS))
    [other] = {href for _, href in page.links if OPUS in href and "/tests/november" in href}

    says(site.get(other).hook("got"), "Answer of Opus.")


def test_each_try_shows_its_own_answer_grades_and_steps(site):
    story(site)
    first = site.get(address(number=1))

    for number in (1, 2, 3):
        page = site.follow(first, f"Try {number}")
        says(page.hook("got"), f"Answer of try {number}.")
        says(page, f"fees of try {number}")
        for other in {1, 2, 3} - {number}:
            says_not(page.hook("got"), f"try {other}")
            says_not(page, f"fees of try {other}", f"Try {other} never says why.")
        verdict = page.entry("criterion", "Names the duplicate fee")
        says(verdict.hook("verdict"), "passed" if number == 2 else "failed")
        says(verdict, "The report names the fee." if number == 2 else f"Try {number} never says why.")


def test_a_failed_try_says_why_in_four_parts(site):
    story(site)

    page = site.get(address(number=3))
    why = page.hook("why-failed")

    says(page, "Why it failed")
    text = why.text
    parts = [("Context", "one break in try 3"), ("Task", "had to name its cause"), ("Action", "without a cause"),
             ("Result", "can't tell what to fix")]  # fmt: skip
    places = [text.index(words) for part in parts for words in part]
    assert places == sorted(places), text
    assert not site.get(address(number=2)).hooks("why-failed")


def test_a_failure_without_a_summary_says_so(site, page_of):
    run_id = one_run(site, CAUSE)
    site.grade(run_id, CAUSE, "failed", "No cause.")
    site.explain(run_id, error="The grader gave no usable answer")

    says(page_of(run_id).hook("why-failed"), "The grader gave no usable answer")


def test_expected_and_got_are_side_by_side(site, page_of):
    run_id = one_run(site, outcome=tried(final_text="Two breaks, 17.50 in all."), expected="One balance, 4321.17.")
    site.log(run_id, final="Two breaks, 17.50 in all.")

    page = page_of(run_id)

    says(page.hook("expected"), "One balance, 4321.17.")
    says(page.hook("got"), "Two breaks, 17.50 in all.")


def test_a_result_of_an_older_test_says_so_and_shows_that_test(site):
    story(site, expected="The old expectation.")
    case_id = site.store.one("SELECT id FROM cases")["id"]
    says_not(site.get(address()), "The test changed since this ran")

    site.lab.edit(case_id, expected="The new expectation.", criteria=[{**USED, "text": "Reworded"}])
    page = site.get(address(number=1))

    says(page, "The test changed since this ran")
    says(page.hook("expected"), "The old expectation.")
    page.entry("criterion", "Names the duplicate fee")
    assert not [entry for entry in page.hooks("criterion") if "Reworded" in entry.text]


@pytest.mark.parametrize("outcome, reason", [
    (infra("Fake tool server did not start: internal-gl"), "Fake tool server did not start: internal-gl"),
    (not_graded("Not logged in"), "Not logged in"),
])  # fmt: skip
def test_a_run_without_a_verdict_says_why_and_is_no_failure(site, page_of, outcome, reason):
    run_id = one_run(site, USED, CAUSE, outcome=outcome)
    if outcome["status"] == "done":
        site.log(run_id)

    page = page_of(run_id)

    says(page, reason)
    assert not page.hooks("why-failed")
    assert not [entry for entry in page.hooks("verdict") if words(r"\b(passed|failed)\b").search(entry.text)]


def test_an_agent_that_timed_out_failed_and_the_page_says_so(site, page_of):
    timeout = "Timeout: the agent did not finish within 900 s"
    run_id = one_run(site, USED, outcome=tried("error", error=timeout))
    site.log(run_id)
    site.grade(run_id, USED, "passed", "Used.")

    says(page_of(run_id), timeout, "failed")


def test_a_try_that_still_waits_has_no_result_yet(site):
    case_id = site.lab.case("november", (USED,))
    batch = site.batch({case_id: [failed(), QUEUED]})
    waiting = site.run_ids(batch, case_id)[1]

    for page in (site.get(address(number=2)), site.get(f"/runs/{waiting}")):
        says(page, words("wait|not (been )?run|queue"))
        assert not page.hooks("step") and not page.hooks("why-failed")


def test_a_test_that_never_ran_still_shows_what_it_asks(site):
    site.lab.case("november", (USED,), title="Reconcile November", expected="One balance.")

    page = site.get(f"{FOLDER}/tests/november")

    says(page, "Reconcile November", "One balance.", "Uses the skill")
    says(page, words(r"not (been )?(run|tested)|no results|never"))
    says_not(page, words(r"\$0|\b0 of 0\b"))


def test_unknown_cost_and_time_say_unknown(site, page_of):
    run_id = one_run(site, outcome=passed(cost_usd=None, duration_ms=None))
    site.log(run_id)

    page = page_of(run_id)

    says(page, "unknown")
    says_not(page, words(r"\$0|\b0(\.0+)? ?s\b"))


# --- criteria -----------------------------------------------------------------------------


def test_a_criterion_shows_verdict_grader_reason_and_evidence(site, page_of):
    run_id = one_run(site, USED, CAUSE, WROTE_REPORT)
    site.log(run_id)
    site.grade(run_id, USED, "passed", "The skill gl-recon was used.", seen("gl:gl-recon", "step 1"))
    site.grade(run_id, WROTE_REPORT, "failed", "No file matches report.md. The run made: summary.md.",
               seen("summary.md", "outputs"))  # fmt: skip
    site.grade(run_id, CAUSE, "failed", "It gives no cause.", quoted(QUOTE, "report.md, line 3", FEE_NOTE),
               version="v7")  # fmt: skip

    page = page_of(run_id)

    assert len(page.hooks("criterion")) == 3
    ai = page.entry("criterion", "Names the duplicate fee")
    says(ai.hook("verdict"), "failed")
    says(ai, "AI grader", "v7", "It gives no cause.", QUOTE, "report.md, line 3", FEE_NOTE)
    says_not(ai, NOT_IN_RUN)
    rule = page.entry("criterion", "Writes the report")
    says(rule.hook("verdict"), "failed")
    says(rule, words(r"\brule\b"), "No file matches report.md. The run made: summary.md.")
    says_not(rule, "AI grader", NOT_IN_RUN)  # code took it from the run, so nobody has to verify it
    says(page.entry("criterion", "Uses the skill").hook("verdict"), "passed")
    says(page.entry("criterion", "Uses the skill"), words(r"\brule\b"), "gl:gl-recon")


def test_a_quote_that_is_not_in_the_run_says_so(site, page_of):
    run_id = one_run(site, CAUSE, POLITE)
    site.log(run_id)
    site.grade(run_id, CAUSE, "failed", "No proof.", invented("The fee was waived"), quoted(QUOTE))
    site.grade(run_id, POLITE, "passed", "It greets.", quoted("Dear controller"))

    page = page_of(run_id)

    says(page.entry("criterion", "Names the duplicate fee"), "The fee was waived", QUOTE, NOT_IN_RUN)
    says_not(page.entry("criterion", "Is polite to the controller"), NOT_IN_RUN)


def test_criteria_stand_in_the_order_of_the_stages(site, page_of):
    run_id = one_run(site, POLITE, CAUSE, USED)
    site.log(run_id)
    for criterion in (POLITE, CAUSE, USED):
        site.grade(run_id, criterion, "passed", "Fine.", quoted(QUOTE))

    entries = page_of(run_id).hooks("criterion")

    order = ["Uses the skill", "Names the duplicate fee", "Is polite to the controller"]
    assert [next(text for text in order if text in entry.text) for entry in entries] == order
    text = page_of(run_id).text
    assert text.index("Pull balances") < text.index("Uses the skill")
    assert text.index("Trace causes") < text.index("Names the duplicate fee")


def test_only_the_newest_grades_are_shown(site, page_of):
    run_id = one_run(site, CAUSE)
    site.log(run_id)
    site.grade(run_id, CAUSE, "failed", "The old reason.", version="v1", current=0)
    site.grade(run_id, CAUSE, "passed", "The new reason.", quoted(QUOTE), version="v2")

    page = page_of(run_id)

    says(page.entry("criterion", "Names the duplicate fee"), "The new reason.", "v2", "passed")
    says_not(page, "The old reason.")
    says_not(page.entry("criterion", "Names the duplicate fee"), "failed")


def test_a_person_overrules_the_grader_and_the_page_says_so(site, page_of):
    run_id = one_run(site, CAUSE)
    site.log(run_id)
    reviews.review(site.store, site.grade(run_id, CAUSE, "failed", "It gives no cause."), False, "Line 3 gives it.")

    page = page_of(run_id)

    entry = page.entry("criterion", "Names the duplicate fee")
    assert entry.hook("verdict").text.lower() == "passed"
    says(entry, "Line 3 gives it.", "It gives no cause.", words(r"\b(you|person|people)\b"))
    assert not page.hooks("why-failed")


def test_what_the_grader_did_not_see_is_named(site, page_of):
    run_id = one_run(site, CAUSE)
    site.log(run_id)
    cut = "Step 4 was shown without the middle of its input or result: it is too long."
    site.grade(run_id, CAUSE, "failed", "Not found.", left_out=[cut])

    says(page_of(run_id).entry("criterion", "Names the duplicate fee"), cut)


# --- what happened ------------------------------------------------------------------------


def test_the_steps_are_shown_stage_by_stage(site, page_of):
    run_id = one_run(site)
    fix = answering(call("Edit", file_path="report.md", old_string="a", new_string="b"), "Changed")
    site.log(run_id, answering(call("Read", file_path="notes.txt"), "Look here first"), answering(BALANCES, ANSWER),
             answering(call("Write", file_path="report.md", content=REPORT), "File created"),
             answering(BALANCES, '{"rows": [], "count": 0}'), fix,
             prompt="Reconcile it.", final="All done.")  # fmt: skip

    page = page_of(run_id)

    steps = page.hooks("step")
    facts = ["Reconcile it.", "Look here first", "4321.17", "File created", '"count": 0', "Changed", "All done."]
    assert len(steps) == len(facts), [step.text[:80] for step in steps]
    for step, fact in zip(steps, facts, strict=True):
        says(step, fact)
    titles = [re.search("Pull balances|Trace causes", stage.text) for stage in page.hooks("stage")]
    assert [found[0] for found in titles if found] == ["Pull balances", "Trace causes"] * 2
    pulled = next(stage for stage in page.hooks("stage") if "4321.17" in stage.text)
    says(pulled, "Pull balances")
    says_not(pulled, "File created")


def test_a_tool_call_shows_input_and_answer_only_when_opened(site, page_of):
    run_id = one_run(site)
    site.log(run_id, answering(BALANCES, ANSWER))

    page = page_of(run_id)
    [step] = [step for step in page.hooks("step") if "get_balances" in step.text]

    says(step, "get_balances", words(r'"?account"?\W+1000'), "4321.17", "input", words("answer|output|result"))
    says(step.open_text, "get_balances")
    says_not(page.open_text, '{"')


def test_fake_tools_are_marked_and_real_ones_are_not(site, page_of):
    run_id = one_run(site)
    site.log(run_id, answering(BALANCES, ANSWER), answering(call("Bash", command="ls"), "report.md"))

    steps = page_of(run_id).hooks("step")

    says(next(step for step in steps if "get_balances" in step.text).open_text, "fake tool")
    says_not(next(step for step in steps if "report.md" in step.text), "fake")


def test_what_a_subagent_did_is_marked_with_its_name(site, page_of):
    run_id = one_run(site)
    inside = answering(call("Read", file_path="fees.csv"), "Fee list")
    site.log(run_id, subagent("gl:checker", inside), answering(call("Read", file_path="notes.txt"), "Own work"))

    steps = page_of(run_id).hooks("step")

    says(next(step for step in steps if "Fee list" in step.text).open_text, "checker")
    says_not(next(step for step in steps if "Own work" in step.text), "checker")


def test_calls_that_went_wrong_look_different(site, page_of):
    run_id = one_run(site)
    site.log(run_id, went_wrong(call("Bash", command="dbt build"), "Compilation problem in orders"),
             unanswered(call("Read", file_path="lost.txt")), answering(call("Read", file_path="fine.txt"), "Good"),
             denied(call("WebFetch", url="https://example.com")))  # fmt: skip

    steps = page_of(run_id).hooks("step")
    names = ("dbt build", "lost.txt", "fine.txt", "WebFetch")
    step = {name: next(one for one in steps if name in one.text) for name in names}

    trouble = words(r"\berror|\bfailed\b|went wrong|problem:")
    says(step["dbt build"].open_text, trouble)
    says(step["dbt build"], "Compilation problem in orders")
    says(step["lost.txt"], words(r"no (answer|result|output)|unknown|not recorded"))
    says(step["WebFetch"].open_text, words(r"denied|not allowed|refused|\berror|\bfailed"))
    says_not(step["fine.txt"], trouble)


def test_the_skills_that_were_used_are_steps(site, page_of):
    run_id = one_run(site)
    site.log(run_id, skill("gl:gl-recon"))

    says(next(step for step in page_of(run_id).hooks("step") if "gl-recon" in step.text), "skill")


def test_the_full_log_can_be_opened(site, page_of):
    """The raw rows, also those that make no step."""
    run_id = one_run(site)
    folder = site.log(run_id)
    with open(folder / "raw.jsonl", "a") as log:
        log.write(json.dumps({"type": "system", "subtype": "note", "text": "only-in-the-log"}) + "\n")

    page = page_of(run_id)
    log = page.hook("full-log")
    text = log.text
    if "only-in-the-log" not in text:
        links = [*log.links, *([("", log.attrs["href"])] if log.attrs.get("href") else [])]
        assert links, "the full log is neither here nor a link"
        text = site.client.get(links[0][1]).text

    says(text, "only-in-the-log")
    says_not(page.open_text, "only-in-the-log")


def test_a_run_whose_log_is_lost_still_has_a_page(site, page_of):
    run_id = one_run(site, USED, outcome=tried(final_text="Done."))
    site.grade(run_id, USED, "passed", "The skill was used.")
    folder = site.store.path("runs", run_id)
    assert not (folder / "raw.jsonl").exists()

    page = page_of(run_id)

    says(page, "The skill was used.",
         words(r"\bno (log|steps|record)|\b(log|record|steps?)\b.{0,30}\b(missing|lost|not|gone)"))  # fmt: skip


# --- the setup ----------------------------------------------------------------------------


def test_the_setup_shows_what_the_agent_was_given(site, page_of):
    from evalcore import cases

    attached = {**cases.add_file(site.store, "statement.txt", b"Fee: 5\n"), "path": "inputs/statement.txt"}
    run_id = one_run(
        site, USED, {**CAUSE, "instructions": "Look in the second table."}, prompt="Reconcile the cash account.",
        files=[attached], run={"tries": 1, "timeout_s": 840},
    )  # fmt: skip
    site.log(run_id)

    page = page_of(run_id)
    setup = page.hook("test-setup")

    says(setup, "Reconcile the cash account.", "inputs/statement.txt", "internal-gl", "balances", "4321.17")
    says(setup, words(r"\b840 s|\b14 ?m"), "Look in the second table.", "gl-recon")


def test_what_was_left_out_of_the_run_is_named(site, page_of):
    run_id = one_run(site)
    site.log(run_id, left_out=["hooks", "MCP servers"])

    says(page_of(run_id).hook("left-out"), "hooks", "MCP servers")


def test_nothing_is_said_when_nothing_was_left_out(site, page_of):
    run_id = one_run(site)
    site.log(run_id)

    assert not page_of(run_id).hooks("left-out")


def test_a_run_of_a_test_leads_to_the_test(site):
    run_id = story(site)[1]

    page = site.get(f"/runs/{run_id}")

    says(page, "Reconcile November", model_name(MODEL), words(r"\bv1\b"), "1m 38s", "$0.46", ESTIMATE)
    says(page.hook("got"), "Answer of try 2.")
    assert any("/tests/november" in href for _, href in page.links)


# --- many files, files that can't be read, quotes with signs ------------------------------


@pytest.mark.parametrize("count, size, fewest, most", [(400, 2_000, 10, 40), (30, 190_000, 1, 15)])
def test_of_many_files_the_first_are_shown_and_the_rest_named(site, page_of, count, size, fewest, most):
    """The limit is on the number of files and on what they hold together."""
    run_id = one_run(site)
    names = [f"out/{number:03}.txt" for number in range(count)]
    site.log(run_id, work={name: f"content-of-{name}\n" + "one line\n" * (size // 9) for name in names})

    started = time.monotonic()
    page = page_of(run_id)

    assert time.monotonic() - started < 10
    assert len(page.html) < 3_500_000
    shown = [name for name in names if f"content-of-{name}" in page.text]
    assert fewest <= len(shown) <= most and shown == names[: len(shown)]
    links = [href for _, href in page.links]
    for name in names:
        says(page, name)
        assert any(href.endswith(f"/runs/{run_id}/files/{name}") for href in links), f"{name} can't be saved"
    rest = count - len(shown)
    says(page, words(rf"\b{rest}\b.{{0,60}}\bfiles?\b|\bfirst {len(shown)}\b|\b{len(shown)} of (the )?{count}\b"))
    assert site.client.get(f"/runs/{run_id}/files/{names[-1]}").text.startswith(f"content-of-{names[-1]}")


def test_few_files_are_all_shown(site, page_of):
    run_id = one_run(site)
    site.log(run_id, work={f"{number}.txt": f"content {number}" for number in range(5)})

    says(page_of(run_id), *[f"content {number}" for number in range(5)])


CANT_BE_READ = r"((can(no|')t|couldn't) be read|\bno\b.{0,40}\bcan be read)"


@pytest.fixture
def locked():
    """Takes away the permission to read a file, and gives it back at the end."""
    if os.geteuid() == 0:
        pytest.skip("root can read everything")
    files = []

    def lock(path):
        files.append(path)
        path.chmod(0)

    yield lock
    for path in files:
        path.chmod(0o600)


def assert_refused(site, path):
    """A page in plain words, not a mistake of the app."""
    response = site.client.get(path)
    assert response.status_code in (403, 404)
    says(Page(response), words(CANT_BE_READ + r"|\bno\b"))


def test_a_log_without_permission_is_said_to_be_unreadable(site, page_of, locked):
    run_id = one_run(site)
    site.grade(run_id, USED, "passed", "The skill was used.")
    locked(site.log(run_id) / "raw.jsonl")

    says(page_of(run_id), "The skill was used.", words(CANT_BE_READ))
    assert_refused(site, f"/runs/{run_id}/log")


def test_an_output_file_without_permission_is_said_to_be_unreadable(site, page_of, locked):
    run_id = one_run(site)
    folder = site.log(run_id, work={"fine.md": "All good", "report.md": REPORT})
    locked(folder / "after" / "report.md")

    says(page_of(run_id), "All good", words(rf"report\.md.{{0,80}}{CANT_BE_READ}"))
    assert_refused(site, f"/runs/{run_id}/files/report.md")


def test_quotes_are_shown_without_markdown_signs(site, page_of):
    run_id = one_run(site, CAUSE, WROTE_REPORT)
    site.log(run_id)
    context = "## Breaks\n\n**Wire fee** was booked twice, see #5 on Monday."
    evidence = [quoted("**Wire fee** was booked twice", context=context), quoted("## Breaks", context=context)]
    grade_id = site.grade(run_id, CAUSE, "passed", "It names it.", *evidence)
    site.grade(run_id, WROTE_REPORT, "failed", "Not there.", seen("# **Total**: 5"))
    stored = site.store.one("SELECT evidence_json FROM grades WHERE id = ?", (grade_id,))

    page = page_of(run_id)

    ai, rule = (page.entry("criterion", text) for text in ("Names the duplicate fee", "Writes the report"))
    says(ai, "Breaks Wire fee was booked twice, see #5 on Monday.")
    says(rule, "Total: 5")
    for shown in (ai, rule, *site.get("/grader").hooks("to-check")):
        says_not(shown, "**", words(r"#+ "))
    says(site.get("/grader").hook("to-check"), "Wire fee was booked twice")
    assert site.store.one("SELECT evidence_json FROM grades WHERE id = ?", (grade_id,)) == stored


@pytest.mark.parametrize("where, text", [
    ("report.md", "The limit is 2**31 rows"), ("report.md", "It calls f(**kwargs) twice"),
    ("report.md", "All of src/**/x was read"), ("fix.py", "low = 2**31 and high = 2**32"),
    ("fix.py", "def f(**options): return g(**options)"), ("fix.py", "# Drop the duplicate"),
    ("logs/run.log", "# comment of 3 rows"), ("step 1, result", "# comment of 3 rows"),
])  # fmt: skip
def test_signs_that_are_not_markdown_stay_in_a_quote(site, page_of, where, text):
    run_id = one_run(site, CAUSE)
    site.log(run_id)
    site.grade(run_id, CAUSE, "passed", "It is there.", quoted(text, where, context=f"First.\n{text}\nLast."))

    says(page_of(run_id).entry("criterion", "Names the duplicate fee"), text)
    says(site.get("/grader").hook("to-check"), text)


def test_bold_signs_around_a_quote_are_taken_off_too(site, page_of):
    """The two signs of a pair can stand on both sides of the quote."""
    run_id = one_run(site, CAUSE)
    site.log(run_id)
    context = "The **Wire fee** was booked for 2**31 accounts."
    site.grade(run_id, CAUSE, "passed", "It is there.", quoted("Wire fee", context=context))

    says(page_of(run_id).entry("criterion", "Names the duplicate fee"), "The Wire fee was booked for 2**31 accounts.")
