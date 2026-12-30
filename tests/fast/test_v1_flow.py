"""The app that people use, from connecting a folder to "Ready to use": what each page says and what each button does."""

import re

import pytest
from ui_kit import FOLDER, invoices
from web_kit import says, says_not

from evalcore import approvals, cases, claude_cli
from evalcore.standing import Next, State

VENDOR, LINES, BANK = "the-vendor-isnt-in-the-vendor-list", "the-lines-dont-add-up-to-the-total", "the-bank-details-changed"
FIRST = "the-invoice-matches-its-purchase-order"
NOT_FOR_PEOPLE = re.compile(r"synthetic|criteri|\bjson\b|\byaml\b|\bmcp|schema|fixture|\brubric|\btoken|erp\b|emulat", re.IGNORECASE)


def step_texts(page):
    return [li.text for ol in page.tags("ol") if ol.attrs.get("aria-label") == "Progress" for li in ol.tags("li")]


def next_card(page):
    [card] = [one for one in page.tags("section") if one.attrs.get("aria-label") == "Next step"]
    return card


def group(page, title):
    [found] = [one for one in page.tags("details") if one.tags("summary")[0].text.startswith(title)]
    return found


# --- connecting


def test_without_a_folder_the_first_page_is_where_you_connect_one(desk):
    says(desk.opens("/"), "Connect a folder", "Drop your folder here", "We never change your folder", "AI generates 20 tests")


def test_a_connected_folder_is_explained_in_plain_words(desk):
    page = desk.connects().opens()

    says(page, "Invoice review", "Checks each vendor invoice", "Match to purchase order", "Looks up an order by its number",
         "Only reads", "Can send", "Vendor list", "Your real systems are never touched")  # fmt: skip
    assert step_texts(page) == ["Connected", "No tests yet", "Not reviewed", "Not run"]
    says(next_card(page), "Generate 20 tests", "Generate tests")


def test_one_question_is_asked_and_its_answer_reaches_the_writers(desk):
    page = desk.connects().opens()
    says(page, "What does a search in Past invoices show?", "Our guess", "The invoice number, amount and date paid")

    page = desk.presses(desk.follows(page, "Change"), "Save", answer="Only invoices of the last year")
    says_not(page, "What does a search in Past invoices show?")
    desk.presses(page, "Generate tests")
    desk.waits()

    assert all("Only invoices of the last year" in prompt for prompt in desk.ai.asked("Write these tests"))


def test_the_guess_counts_if_nobody_answers(desk):
    desk.has_tests()
    assert all("The invoice number, amount and date paid" in prompt for prompt in desk.ai.asked("Write these tests"))


def test_a_folder_that_could_not_be_read_can_be_read_again(desk):
    desk.ai.troubles = ["Not logged in", "Not logged in"]
    page = desk.connects().opens()
    says(next_card(page), "We couldn't read your folder", "Claude isn't logged in on this computer")
    says(page, "Match to purchase order")  # what its files say is there all the same

    desk.presses(page, "Try again")
    desk.waits()
    says(next_card(desk.opens()), "Generate 20 tests")


# --- generating


def test_twenty_tests_in_six_groups(desk):
    page = desk.has_tests().opens()

    assert step_texts(page)[1:3] == ["20 tests", "Not reviewed"]
    says(next_card(page), "20 tests to review", "Ask someone", "Review tests")
    summaries = [one.tags("summary")[0].text for one in page.tags("details")[:6]]
    assert [text.rpartition(" to review")[0][-1] for text in summaries] == ["6", "4", "3", "3", "2", "2"]
    assert not [case for case in cases.in_use(desk.store, FOLDER) if case["status"] != "draft"]


def without_euros(prompt, answer):
    """The AI leaves one of the tests out."""
    if "Write these" not in prompt:
        return answer
    return {"tests": [one for one in answer["tests"] if "euros" not in one["title"]] or [{}]}


def test_a_test_that_could_not_be_written_can_be_tried_again(desk):
    desk.ai.changes = [without_euros]
    page = desk.has_tests().opens()
    says(group(page, "Unusual formatting"), "2 of 3", "Couldn't be written")
    assert step_texts(page)[1] == "19 of 20 tests"

    desk.ai.changes = []
    desk.presses(page, "Try again: The invoice is in euros")
    desk.waits()
    assert step_texts(desk.opens())[1] == "20 tests"


def test_what_could_not_be_written_can_be_left_out(desk):
    desk.ai.changes = [without_euros]
    page = desk.has_tests().opens()
    page = desk.presses(page, "Leave out: The invoice is in euros")
    says_not(page, "in euros")


def test_generating_goes_on_after_it_was_stopped_by_the_usage_limit(desk):
    desk.connects()
    asked = []

    def limited(prompt, answer):
        if "Write these" in prompt:
            asked.append(prompt)
            if len(asked) > 3:
                raise claude_cli.RateLimited(None)
        return answer

    desk.ai.changes = [limited]
    desk.presses(desk.opens(), "Generate tests")
    desk.waits()
    page = desk.opens()
    says(next_card(page), "couldn't be written", "limit", "Try again")
    before = len(desk.standing.tests)
    assert 0 < before < 20

    desk.ai.changes = []
    desk.presses(page, "Try again")
    desk.waits()
    assert len(desk.standing.tests) == 20
    assert len(desk.ai.asked("Choose 20 situations")) == 1  # the situations stay as they were


# --- reviewing


def test_a_test_reads_like_a_situation(desk):
    page = desk.has_tests().opens(f"/folders/{FOLDER}/tests/{VENDOR}")

    says(page, "Missing information", "The vendor isn't in the vendor list", "Paying a vendor nobody approved", "Someone asks",
         "Can we pay this invoice from Harlow Paper?", "When it looks things up, it finds", "The agent should", "Hold the invoice",
         "It should not", "Approve the payment", "Your folder says", "See Flag exceptions", "9 of 20", "Reviewing as")  # fmt: skip
    assert [one.text for one in page.tags("mark")] == ["Harlow Paper", "Harlow Paper isn't in it"]
    says_not(page.open_text, "inputs/invoice.md", "2026-12-19")  # only in "See everything in this test"
    says(page, "The full request", "inputs/invoice.md", "Exactly what we check", "What the practice tools know")


def test_approving_leads_through_all_tests_one_by_one(desk):
    page = desk.follows(desk.has_tests().opens(), "Review tests")
    for place in range(1, 21):
        says(page, f"{place} of 20")
        page = desk.presses(page, "Approve")

    says(page, "All 20 tests reviewed", "Run tests")
    assert all(case["status"] == "approved" and case["approved_by"] for case in cases.in_use(desk.store, FOLDER))


def test_a_test_that_is_not_right_needs_a_reason(desk):
    desk.has_tests()
    form = desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}?wrong=1")

    page = desk.presses(form, "Rewrite test", status=422)
    says(page, "Say what's wrong first.")
    assert desk.case(VENDOR)["version"] == 1 and not approvals.history(desk.store, desk.case(VENDOR)["id"])


def test_a_rewritten_test_comes_back_to_be_checked(desk):
    desk.has_tests()
    form = desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}?wrong=1")
    page = desk.presses(form, "Rewrite test", why="Say when it came in.")
    assert VENDOR not in desk.path_of(page)  # the next test
    desk.waits()

    [prompt] = desk.ai.asked("Write this test again")
    assert "Say when it came in." in prompt and "Harlow Paper" in prompt
    page = desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}")
    says(page, "It came in this morning.", "Rewritten.", "Say when it came in.", "Approve")
    case = desk.case(VENDOR)
    assert (case["version"], case["status"]) == (2, "draft")
    assert case["doc"]["shown"]["group"] == "missing"


def test_a_failed_rewrite_leaves_the_test_and_says_so(desk):
    desk.has_tests()
    desk.ai.troubles = ["Claude is overloaded", "Claude is overloaded"]
    desk.presses(desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}?wrong=1"), "Rewrite test", why="Other amounts.")
    desk.waits()
    says(desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}"), "couldn't be rewritten", "Claude couldn't be reached", "Approve")


def test_a_removed_test_is_gone_but_stays_on_record(desk):
    desk.has_tests()
    case = desk.case(VENDOR)
    desk.presses(desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}?wrong=1"), "Remove test", why="We never have this.")

    assert step_texts(desk.opens())[1] == "19 tests"
    desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}", status=404)
    [entry] = approvals.history(desk.store, case["id"])
    assert (entry["verdict"], entry["why"], entry["case_version"]) == ("removed", "We never have this.", 1)


def test_an_older_version_of_a_test_cannot_be_approved(desk):
    desk.has_tests()
    page = desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}")
    desk.presses(desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}?wrong=1"), "Rewrite test", why="Other amounts.")
    desk.waits()
    says(desk.presses(page, "Approve", status=409), "was changed while you looked at it")


def test_a_test_that_is_being_rewritten_cannot_be_approved_meanwhile(desk, monkeypatch):
    desk.has_tests()
    page = desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}")
    monkeypatch.setattr(approvals, "is_being_rewritten", lambda store, case_id: True)
    says(desk.presses(page, "Approve", status=409), "Somebody asked for another version")
    says(desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}"), "Being rewritten")


def test_your_name_is_saved_with_what_you_approve(desk):
    desk.has_tests()
    desk.presses(desk.opens("/you"), "Save", name="  Priya   Raman ")
    page = desk.presses(desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}"), "Approve")
    says(page, "Reviewing as Priya Raman")
    assert desk.case(VENDOR)["approved_by"] == "Priya Raman"
    says(desk.opens(f"/folders/{FOLDER}/tests/{VENDOR}"), "Priya Raman approved it")


# --- asking somebody


def test_somebody_who_was_asked_sees_these_tests_and_nothing_else(desk):
    page = desk.presses(desk.follows(desk.has_tests().opens(), "Ask someone"), "Create link", name="Priya Raman", note="You know them.")
    says(page, "Here is the link for Priya Raman", "20 tests", "only on this computer")
    [link] = [one.attrs["value"] for one in page.tags("input") if one.attrs.get("id") == "link"]

    guest = desk.opens(link)
    says(guest, "asks for your help", "20 situations", "You know them.")
    test = desk.follows(guest, "Start review")
    says(test, "Reviewing as Priya Raman", "1 of 20")
    for page in (guest, test):
        assert all(href.startswith("/r/") or href.startswith("#") for _, href in page.links), page.links

    desk.presses(test, "Approve")
    assert desk.case(FIRST)["approved_by"] == "Priya Raman"


def test_a_guest_can_send_a_test_back_with_a_reason(desk):
    desk.has_tests()
    token = approvals.ask(desk.store, FOLDER, "Priya", "", "Ansh")
    page = desk.opens(f"/r/{token}/{VENDOR}?wrong=1")
    says(desk.presses(page, "Rewrite test", status=422), "Say what's wrong first.")
    desk.presses(page, "Remove test", why="Never happens.")
    assert desk.case(VENDOR)["status"] == "retired"


def test_a_link_shows_only_the_tests_that_it_was_made_for(desk):
    desk.has_tests()
    others = [case for case in cases.drafts(desk.store, FOLDER) if case["slug"] != VENDOR]
    for case in others:
        cases.approve(desk.store, case["id"], "Ansh", case["version"])
    token = approvals.ask(desk.store, FOLDER, "Priya", "", "Ansh")

    says(desk.opens(f"/r/{token}"), "one situation")
    desk.opens(f"/r/{token}/{others[0]['slug']}", status=404)
    desk.opens("/r/another", status=404)
    says(desk.presses(desk.opens(f"/r/{token}/{VENDOR}"), "Approve"), "Thank you, Priya")


def test_a_name_is_needed_to_ask_somebody(desk):
    form = desk.has_tests().opens(f"/folders/{FOLDER}/ask")
    page = desk.presses(form, "Create link", status=422, name=" ", note="Hello")
    says(page, "Write their name first.", "Hello")


# --- running


def test_the_tests_run_once_first(desk):
    page = desk.presses(desk.has_approved().opens(), "Run tests")
    says(next_card(page), "Running your tests", "Stop")
    assert step_texts(page)[3] == "Running, 0 of 20"
    assert desk.store.one("SELECT count(*) AS n, count(DISTINCT model) AS models FROM runs") == {"n": 20, "models": 1}


def test_a_stopped_run_can_be_started_again(desk):
    page = desk.presses(desk.presses(desk.has_approved().opens(), "Run tests"), "Stop")
    says(next_card(page), "Run tests")
    assert desk.standing.next == Next.RUN


def test_failed_tests_say_what_went_wrong(desk):
    desk.presses(desk.has_approved().opens(), "Run tests")
    desk.finishes_runs(failing=[LINES, BANK])
    page = desk.opens()

    assert step_texts(page)[3] == "18 of 20 passed"
    says(next_card(page), "2 tests failed")
    says(group(page, "Conflicting numbers"), "1 failed", "Didn't hold the invoice")
    assert "open" in group(page, "Conflicting numbers").attrs and "open" not in group(page, "Everyday requests").attrs

    page = desk.follows(page, "See what went wrong")
    says(page, "1 of 2 failed tests", "Failed", "What the agent did", "Answered", "Hold the invoice It didn't", "Fix the test", "Fix the skill")
    assert "INV-1 can be paid." in [one.text.strip('"') for one in page.tags("mark")]
    says(desk.follows(page, "Next"), "2 of 2 failed tests")


def test_fixing_the_skill_shows_the_rule_and_what_to_do(desk):
    desk.presses(desk.has_approved().opens(), "Run tests")
    desk.finishes_runs(failing=[LINES])
    page = desk.follows(desk.opens(f"/folders/{FOLDER}/tests/{LINES}"), "Fix the skill")

    says(page, "Flag exceptions", "didn't follow the highlighted rule", "Update folder", "2 tests, 1 failed", "No test yet")
    assert [one.text for one in page.tags("mark")] == ["Stop when the lines don't add up to the total."]


def test_a_changed_folder_starts_the_count_again(desk):
    desk.presses(desk.has_approved().opens(), "Run tests")
    desk.finishes_runs(failing=[LINES])
    changed = desk.example(flag_exceptions=("don't add up to the total.", "don't add up to the total. Add them up yourself."))

    assert desk.send(changed, f"/folders/{FOLDER}/update").json() == {"go": f"/folders/{FOLDER}?said=updated"}
    page = desk.opens()
    says(next_card(page), "Your folder changed", "Run all 20 tests again")
    assert step_texts(page)[3] == "Not run"
    assert len([case for case in cases.in_use(desk.store, FOLDER) if case["status"] == "approved"]) == 20

    assert desk.send(changed, f"/folders/{FOLDER}/update").json() == {"go": f"/folders/{FOLDER}?said=same"}
    says(desk.opens(f"/folders/{FOLDER}?said=same"), "Nothing in your folder changed.")


def test_ready_only_after_every_test_passed_three_times(desk):
    desk.presses(desk.has_approved().opens(), "Run tests")
    desk.finishes_runs()
    page = desk.opens()
    says(next_card(page), "All 20 tests passed once", "Agents don't answer the same way every time")
    assert step_texts(page)[3] == "Passed 1 of 3 times"

    desk.presses(page, "Run 2 more times")
    assert desk.store.one("SELECT count(*) AS n FROM runs")["n"] == 60
    desk.finishes_runs()
    page = desk.opens()
    says(next_card(page), "Ready to use", "All 20 tests passed 3 times")
    says(desk.opens("/"), "Ready to use")

    desk.presses(page, "Run again")
    desk.finishes_runs(failing=[BANK])
    says(next_card(desk.opens()), "1 test failed")


def test_one_failure_in_three_tries_is_a_failure(desk):
    desk.presses(desk.has_approved().opens(), "Run tests")
    desk.finishes_runs()
    desk.presses(desk.opens(), "Run 2 more times")
    desk.finishes_runs(failing=[BANK])
    says(desk.opens(f"/folders/{FOLDER}/tests/{BANK}"), "Failed 2 of 3 times")


def test_a_rewritten_test_runs_alone(desk):
    desk.presses(desk.has_approved().opens(), "Run tests")
    desk.finishes_runs(failing=[LINES])
    form = desk.follows(desk.opens(f"/folders/{FOLDER}/tests/{LINES}"), "Fix the test")
    desk.presses(form, "Rewrite test", why="Other amounts.")
    desk.waits()
    says(next_card(desk.opens()), "1 test left to review")
    desk.presses(desk.opens(f"/folders/{FOLDER}/tests/{LINES}"), "Approve")

    page = desk.opens()
    says(next_card(page), "1 test to run", "The others passed already")
    desk.presses(page, "Run test")
    assert len(desk.standing.having(State.RUNNING)) == 1


def test_tests_that_could_not_run_say_why(desk):
    desk.presses(desk.has_approved().opens(), "Run tests")
    desk.finishes_runs(status="infra_error", error="Not logged in. Run `claude` once.")
    says(next_card(desk.opens()), "20 tests couldn't run", "Claude isn't logged in", "Try again")


def test_a_wrong_mark_can_be_changed_with_a_reason(desk):
    desk.presses(desk.has_approved().opens(), "Run tests")
    desk.finishes_runs(failing=[LINES])
    page = desk.follows(desk.opens(f"/folders/{FOLDER}/tests/{LINES}"), "Disagree with a mark?")
    says(page, "Which mark is wrong?")
    wrong = next(one.attrs["value"] for one in page.tags("input") if one.attrs.get("name") == "grade")

    says(desk.presses(page, "Change mark", status=422, why="It did."), "Choose the mark that is wrong first.")
    says(desk.presses(page, "Change mark", status=422, grade=wrong), "Say what's wrong first.")
    page = desk.presses(page, "Change mark", grade=wrong, why="It did, in other words.")
    says(page, "Passed", "Changed by a person", "changed a mark", "It did, in other words.")
    assert desk.standing.next == Next.RUN_MORE


# --- more tests


def test_a_rule_without_a_test_gets_one(desk):
    desk.has_tests()
    page = desk.opens(f"/folders/{FOLDER}/skills/skills/flag-exceptions/SKILL.md")
    desk.presses(page, "Add a test for: Stop when the vendor asks to be paid in advance.")
    desk.waits()

    says(group(desk.opens(), "Other tests"), "The vendor wants to be paid in advance", "To review")
    says_not(desk.opens(f"/folders/{FOLDER}/skills/skills/flag-exceptions/SKILL.md"), "No test yet")


def test_a_situation_in_your_own_words_becomes_a_test(desk):
    page = desk.follows(desk.has_tests().opens(), "Add a test")
    says(desk.presses(page, "Write the test", status=422, situation="  "), "Describe the situation first.")
    desk.presses(page, "Write the test", situation="A vendor wants the money before it delivers.")
    desk.waits()
    assert len(desk.standing.tests) == 21
    assert "A vendor wants the money before it delivers." in desk.ai.prompts[-1]


# --- for people


@pytest.fixture
def every_page(desk):
    """The address of each page of a folder with results, and of an open request."""
    desk.presses(desk.has_approved().opens(), "Run tests")
    desk.finishes_runs(failing=[LINES])
    cases.send_back(desk.store, desk.case(VENDOR)["id"])
    token = approvals.ask(desk.store, FOLDER, "Priya", "Hello", "Ansh")
    base = f"/folders/{FOLDER}"
    return [
        "/", "/you", "/connect", base, f"{base}/update", f"{base}/ask", f"{base}/ask?asked={token}", f"{base}/add-test", f"{base}?change=1",
        *(f"{base}/tests/{slug}{query}" for slug in (VENDOR, LINES, FIRST) for query in ("", "?wrong=1", "?marks=1")),
        f"{base}/skills/skills/flag-exceptions/SKILL.md", f"{base}/skills/skills/flag-exceptions/SKILL.md?test={LINES}",
        f"{base}/files/reference/vendors.csv", f"{base}/files/skills/draft-reply/SKILL.md", f"/r/{token}", f"/r/{token}/{VENDOR}",
    ]  # fmt: skip


def test_no_page_has_words_of_the_engine(desk, every_page):
    for address in every_page:
        page = desk.opens(address)
        text = page.text if "/files/" not in address else ""
        assert not NOT_FOR_PEOPLE.search(text), (address, NOT_FOR_PEOPLE.search(text))


def test_every_link_leads_somewhere_and_every_field_has_a_label(desk, every_page):
    seen = set(every_page)
    for address in every_page:
        page = desk.opens(address)
        assert len(page.tags("h1")) == 1, address
        labels = {one.attrs.get("for") for one in page.tags("label")}
        for field in page.tags("input", "textarea"):
            inside = any(parent.tag == "label" for parent in parents_of(field))
            named = field.attrs.get("aria-label") or field.attrs.get("id") in labels or inside
            assert named or field.attrs.get("type") == "hidden", (address, field.attrs)
        for svg in page.tags("svg"):
            assert svg.attrs.get("aria-hidden") == "true" or svg.attrs.get("aria-label"), address
        for _, href in page.links:
            path = href.partition("#")[0]
            if path.startswith("?") or not path or path in seen:
                continue
            seen.add(path)
            desk.opens(path)


def parents_of(element):
    while element.parent:
        element = element.parent
        yield element


def test_the_invoice_world_has_the_usual_number_in_each_group():
    from evalcore import shown

    found = [test["group"] for test in invoices.TESTS]
    assert {group.id: group.usual for group in shown.GROUPS} == {name: found.count(name) for name in dict.fromkeys(found)}
