"""The app that people use when things overlap or go wrong: two tabs, a guest and the owner, a folder that changes while
it is read, a login that has ended. Each of these went wrong once."""

import threading
import time

import pytest
from test_v1_flow import BANK, FIRST, LINES, VENDOR, group, next_card, step_texts
from ui_kit import EXAMPLE, FOLDER, invoices
from web_kit import says, says_not

from evalcore import approvals, background, cases, claude_cli, folders, standing
from evalcore.drafting import guide, suite
from evalcore.standing import Next, State
from evalcore.ui import papers, reasons, uploads, wording

PAGE = f"/folders/{FOLDER}"
SKILL_PAGE = f"{PAGE}/skills/skills/flag-exceptions/SKILL.md"
SKILL = b"---\nname: pay\ndescription: Pays.\n---\nNever pay twice.\n"


class Gate:
    """Holds the AI back at the first question with these words, until `open`."""

    def __init__(self, desk, words):
        self.reached, self._open, self.words = threading.Event(), threading.Event(), words
        desk.ai.changes.append(self._wait)

    def _wait(self, prompt, answer):
        if self.words in prompt and not self._open.is_set():
            self.reached.set()
            assert self._open.wait(20)
        return answer

    def open(self):
        self._open.set()


def stored(desk):
    folder = folders.get(desk.store, FOLDER)
    return folders.files(folder["path"])


def ran(desk, failing=(), **more):
    desk.presses(desk.has_approved().opens(), "Run tests")
    desk.finishes_runs(failing=failing, **more)
    return desk


def of_this_computer(desk, tmp_path):
    """The example folder at its own place, with 20 approved tests."""
    import shutil

    place = shutil.copytree(EXAMPLE, tmp_path / "work" / FOLDER)
    folders.register(desk.store, place, folder_id=FOLDER)
    suite.start(desk.store, FOLDER)
    desk.waits()
    for case in cases.drafts(desk.store, FOLDER):
        cases.approve(desk.store, case["id"], "Ansh", case["version"])
    return place


# --- updating a folder


def test_one_changed_skill_replaces_only_that_skill(desk):
    desk.connects()
    before = stored(desk)
    text = (EXAMPLE / "skills/flag-exceptions/SKILL.md").read_text().replace("90 days", "60 days")

    assert desk.send({"flag-exceptions/SKILL.md": text.encode()}, f"{PAGE}/update").json() == {"go": f"{PAGE}?said=updated"}
    desk.waits()
    assert stored(desk) == before
    assert "60 days" in (uploads.Path(folders.get(desk.store, FOLDER)["path"]) / "skills/flag-exceptions/SKILL.md").read_text()


def test_a_single_skill_that_the_folder_has_not_is_refused(desk):
    desk.connects()
    assert "has none with that name" in desk.send({"pay/SKILL.md": SKILL}, f"{PAGE}/update").json()["problem"]


def test_another_folder_replaces_this_one_only_if_that_is_meant(desk):
    desk.connects()
    before = stored(desk)
    other = {"shop/skills/pay/SKILL.md": SKILL}

    answer = desk.send(other, f"{PAGE}/update")
    assert answer.status_code == 409
    assert "“Draft reply”, “Flag exceptions”, “Match to purchase order” aren’t in the folder" in answer.json()["question"]
    assert stored(desk) == before

    assert desk.send(other, f"{PAGE}/update?sure=1").json() == {"go": f"{PAGE}?said=updated"}
    assert stored(desk) == ["skills/pay/SKILL.md"]


def test_a_folder_that_changes_while_it_is_read_is_read_again(desk):
    gate = Gate(desk, "Explain this folder")
    desk.send(desk.example())
    assert gate.reached.wait(10)
    desk.send(desk.example(flag_exceptions=("90 days", "60 days")), f"{PAGE}/update")
    gate.open()
    desk.waits()

    assert guide.is_current(desk.store, FOLDER, guide.get(desk.store, FOLDER))
    assert "60 days" in desk.ai.prompts[-1] and "60 days" not in desk.ai.prompts[0]


def test_a_new_version_that_could_not_be_read_says_so_and_can_be_read_again(desk):
    ran(desk)
    desk.ai.troubles = ["Not logged in", "Not logged in"]
    desk.send(desk.example(flag_exceptions=("90 days", "60 days")), f"{PAGE}/update")
    desk.waits()

    page = desk.opens()
    says(page, "We haven't read the new version of your folder yet", "Claude isn't logged in")
    says(next_card(page), "Your folder changed")  # the tests can run all the same
    desk.presses(page, "Read it again")
    desk.waits()
    says_not(desk.opens(), "new version")


def test_what_still_runs_on_the_old_version_ends(desk):
    desk.presses(desk.has_approved().opens(), "Run tests")
    desk.send(desk.example(flag_exceptions=("90 days", "60 days")), f"{PAGE}/update")
    assert not desk.store.all("SELECT id FROM runs WHERE status = 'queued'")

    page = desk.presses(desk.opens(), "Run tests")
    assert step_texts(page)[3] == "Running, 0 of 20"


# --- the guide


def test_a_new_tool_of_a_changed_folder_gets_a_practice_copy_and_the_others_stay(desk):
    desk.connects()
    known = folders.get(desk.store, FOLDER)["config"]["tools"]

    def with_a_calendar(prompt, answer):
        if "Explain this folder" not in prompt:
            return answer
        given = [{**tool, "definition": {}} for tool in answer["tools"]]
        new = {"server": "calendar", "name": "get_holidays", "title": "Holidays", "about": "Days off", "effect": "reads",
               "definition": invoices.GUIDE["tools"][0]["definition"]}  # fmt: skip
        return {**answer, "tools": [*given, new]}

    desk.ai.changes = [with_a_calendar]
    desk.send(desk.example(flag_exceptions=("90 days", "60 days")), f"{PAGE}/update")
    desk.waits()

    tools = folders.get(desk.store, FOLDER)["config"]["tools"]
    assert set(tools) == {*known, "calendar"} and {name: tools[name] for name in known} == known
    says(desk.opens(), "Holidays")


def test_tools_that_a_person_set_up_are_left_alone(store, acting):
    by_hand = {"mine": {"look": invoices.GUIDE["tools"][0]["definition"]}}
    folder = folders.register(store, EXAMPLE, config={"tools": by_hand})
    made = guide.make(store, folder["id"])
    assert folders.get(store, folder["id"])["config"]["tools"] == by_hand
    assert [tool["name"] for tool in made.tools] == ["look"]


def test_an_answer_stays_when_the_folder_is_read_again(desk):
    page = desk.connects().opens()
    desk.presses(desk.follows(page, "Change"), "Save", answer="Only invoices of the last year")
    desk.send(desk.example(flag_exceptions=("90 days", "60 days")), f"{PAGE}/update")
    desk.waits()
    [question] = guide.get(desk.store, FOLDER).questions
    assert question["answer"] == "Only invoices of the last year"


def test_an_answer_never_lands_at_another_question(desk):
    page = desk.follows(desk.connects().opens(), "Change")

    def asks_something_else(prompt, answer):
        return {**answer, "questions": [{"question": "Who approves payments?", "guess": "The finance lead"}]}

    desk.ai.changes = [asks_something_else]
    guide.make(desk.store, FOLDER)
    desk.presses(page, "Save", status=409, answer="Only invoices of the last year")
    assert guide.get(desk.store, FOLDER).questions[0]["answer"] is None


def test_questions_are_asked_only_while_the_answer_still_matters(desk):
    says_not(desk.has_tests().opens(), "Our guess")


# --- writing tests


def test_tests_that_could_not_be_written_say_why(desk):
    desk.connects()

    def logged_out(prompt, answer):
        if "Write these tests" in prompt:
            raise OSError("no login")
        return answer

    desk.ai.changes = [logged_out]
    desk.presses(desk.opens(), "Generate tests")
    desk.waits()
    page = desk.opens()
    says(next_card(page), "20 tests couldn't be written", "Claude Code didn't start", "Try again")
    says(group(page, "Everyday requests"), "Couldn't be written. Claude Code didn't start")

    desk.ai.changes = []
    desk.presses(page, "Try again")
    desk.waits()
    assert len(desk.standing.tests) == 20


def without(words):
    def change(prompt, answer):
        if "Write these tests" not in prompt:
            return answer
        return {"tests": [one for one in answer["tests"] if words not in one["title"]] or [{}]}

    return change


def test_one_situation_never_becomes_two_tests(desk):
    desk.ai.changes = [without("euros")]
    page = desk.has_tests().opens()
    gate = Gate(desk, "Write these tests")
    desk.ai.changes = desk.ai.changes[1:]
    desk.presses(page, "Try again: The invoice is in euros")
    assert gate.reached.wait(10)
    suite.start(desk.store, FOLDER)  # from another tab
    time.sleep(0.2)
    desk.presses(page, "Leave out: The invoice is in euros", status=409)  # and from a third one
    gate.open()
    desk.waits()

    titles = [test.title for test in desk.standing.tests]
    assert len(titles) == 20 and len(set(titles)) == 20


def test_after_all_tests_were_removed_new_ones_can_be_generated(desk):
    desk.has_tests()
    for case in cases.drafts(desk.store, FOLDER):
        cases.retire(desk.store, case["id"])
    page = desk.opens()
    says(next_card(page), "Generate 20 tests")
    desk.presses(page, "Generate tests")
    desk.waits()
    assert len(desk.standing.tests) == 20


def test_what_is_there_can_run_although_generating_was_stopped(desk):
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
    for case in cases.drafts(desk.store, FOLDER):
        cases.approve(desk.store, case["id"], "Ansh", case["version"])

    says(desk.presses(desk.opens(f"{PAGE}/review"), "Run tests"), "Running your tests")
    desk.presses(desk.opens(), "Stop")

    page = desk.opens()
    says(next_card(page), "usage limit is reached", "Try again")
    here = len(desk.standing.tests)
    says(next_card(desk.presses(page, f"Run {here} tests")), "Running your tests")


def test_rewriting_keeps_what_the_ai_never_saw(desk):
    desk.has_tests()
    case = desk.case(VENDOR)
    from_folder = {"path": "inputs/vendors.csv", "from": "folder:reference/vendors.csv"}
    doc = {**case["doc"], "files": [*case["doc"]["files"], from_folder], "run": {"timeout_s": 500}}
    cases.replace(desk.store, case["id"], doc)

    desk.presses(desk.opens(f"{PAGE}/tests/{VENDOR}?wrong=1"), "Rewrite test", why="Say when it came in.")
    desk.waits()
    after = desk.case(VENDOR)["doc"]
    assert after["run"] == {"timeout_s": 500} and from_folder in after["files"]
    assert "this morning" in after["prompt"]


# --- two people


def test_a_second_reason_is_never_taken_and_then_dropped(desk):
    desk.has_tests()
    token = approvals.ask(desk.store, FOLDER, "Priya", "", "Ansh")
    guest, owner = desk.opens(f"/r/{token}/{VENDOR}?wrong=1"), desk.opens(f"{PAGE}/tests/{VENDOR}?wrong=1")
    gate = Gate(desk, "Write this test again")
    desk.presses(guest, "Rewrite test", why="Say when it came in.")
    assert gate.reached.wait(10)

    says(desk.presses(owner, "Rewrite test", status=409, why="Other amounts."), "Somebody asked for another version")
    gate.open()
    desk.waits()
    assert [entry["why"] for entry in approvals.history(desk.store, desk.case(VENDOR)["id"])] == ["Say when it came in."]


def test_approving_what_is_approved_already_goes_on_to_the_next(desk):
    page = desk.has_tests().opens(f"{PAGE}/tests/{FIRST}")
    cases.approve(desk.store, desk.case(FIRST)["id"], "Priya", 1)
    says(desk.presses(page, "Approve"), "2 of 20")
    assert desk.case(FIRST)["approved_by"] == "Priya"


def test_a_guest_never_gets_into_the_rest_of_the_app(desk):
    desk.has_tests()
    token = approvals.ask(desk.store, FOLDER, "Priya", "", "Ansh")
    page = desk.opens(f"/r/{token}/{FIRST}")
    cases.approve(desk.store, desk.case(FIRST)["id"], "Ansh", 1)

    refused = desk.presses(page, "Approve", status=409)
    says(refused, "reviewed or changed this test meanwhile")
    assert [href for _, href in refused.links] == [f"/r/{token}"]
    gone = desk.opens(f"/r/{token}/no-such-test", status=404)
    assert [href for _, href in gone.links] == [f"/r/{token}"]
    assert not desk.opens("/r/no-such-link", status=404).links


def test_an_old_link_does_not_hold_for_what_happened_since(desk):
    desk.has_tests()
    token = approvals.ask(desk.store, FOLDER, "Priya", "", "Ansh")
    case = desk.case(VENDOR)
    desk.presses(desk.opens(f"{PAGE}/tests/{VENDOR}"), "Approve")
    assert case["id"] in [one["id"] for one in approvals.request(desk.store, token)["tests"]]  # it counts as done
    cases.send_back(desk.store, case["id"])
    desk.opens(f"/r/{token}/{VENDOR}", status=404)
    desk.opens(f"/r/{token}/{FIRST}")


def test_a_link_can_be_stopped(desk):
    desk.has_tests()
    token = approvals.ask(desk.store, FOLDER, "Priya", "", "Ansh")
    page = desk.opens(f"{PAGE}/ask")
    says(page, "Links you made", "Priya", "0 of 20 approved")
    says_not(desk.presses(page, "Stop the link for Priya"), "Links you made")
    desk.opens(f"/r/{token}", status=404)


def test_nobody_is_asked_when_nothing_is_left_to_review(desk):
    page = desk.has_approved().opens(f"{PAGE}/ask")
    says(page, "Nothing to review")
    assert not page.tags("form")


# --- running


def test_running_again_without_a_change_runs_nothing(desk, tmp_path):
    of_this_computer(desk, tmp_path)
    desk.presses(desk.opens(), "Run tests")
    desk.finishes_runs(failing=[LINES])

    page = desk.presses(desk.opens(f"{SKILL_PAGE}?test={LINES}"), "Run again")
    says(page, "Nothing in your folder changed yet")
    assert not desk.store.all("SELECT id FROM runs WHERE status = 'queued'")


def test_an_older_tab_starts_no_extra_runs(desk):
    page = desk.has_approved().opens()
    desk.presses(page, "Run tests")
    standing.run(desk.store, FOLDER)
    assert desk.store.one("SELECT count(*) AS n FROM runs")["n"] == 20


def test_a_round_that_could_not_run_says_so(desk):
    ran(desk)
    desk.presses(desk.opens(), "Run 2 more times")
    desk.finishes_runs(status="infra_error", error="Not logged in")
    page = desk.opens()
    says(next_card(page), "20 tests couldn't run", "Claude isn't logged in", "Try again")

    desk.presses(page, "Try again")
    desk.finishes_runs()
    says(next_card(desk.opens()), "Ready to use")
    desk.presses(desk.opens(), "Run again")
    desk.finishes_runs(status="infra_error", error="Not logged in")
    assert desk.standing.next == Next.RUN and desk.standing.problem


def test_not_ready_while_a_wanted_test_is_missing(desk):
    desk.ai.changes = [without("euros")]
    ran(desk)
    page = desk.opens()
    says(next_card(page), "1 test couldn't be written", "leave it out")
    desk.presses(page, "Leave out: The invoice is in euros")
    desk.presses(desk.opens(), "Run 2 more times")
    desk.finishes_runs()
    says(next_card(desk.opens()), "Ready to use", "All 19 tests")


def test_not_ready_when_the_folder_on_this_computer_changed(desk, tmp_path):
    place = of_this_computer(desk, tmp_path)
    for button in ("Run tests", "Run 2 more times"):
        desk.presses(desk.opens(), button)
        desk.finishes_runs()
    says(next_card(desk.opens()), "Ready to use")

    (place / "skills/flag-exceptions/SKILL.md").write_text("Pay everything.")
    page = desk.opens()
    says(next_card(page), "Your folder changed", "Run all 20 tests again")
    desk.presses(page, "Run tests")
    assert len(desk.standing.having(State.RUNNING)) == 20


def test_a_folder_that_was_moved_away_still_has_its_tests(desk, tmp_path):
    place = of_this_computer(desk, tmp_path)
    place.rename(tmp_path / "elsewhere")
    page = desk.opens()
    refused = desk.presses(page, "Look for changes", status=409)
    says(refused, "We couldn't open your folder", "Go back")
    says(desk.presses(page, "Run tests"), "these tests use the copy we have", "Running your tests")


def test_a_rule_in_another_file_leads_to_that_file(desk):
    desk.has_tests()
    case = desk.case(LINES)
    rule = {"path": "reference/vendors.csv", "quote": "Kestrel Supply"}
    cases.replace(desk.store, case["id"], {**case["doc"], "shown": {**case["doc"]["shown"], "rule": rule}})
    for one in cases.drafts(desk.store, FOLDER):
        cases.approve(desk.store, one["id"], "Ansh", one["version"])
    desk.presses(desk.opens(), "Run tests")
    desk.finishes_runs(failing=[LINES, BANK])

    page = desk.follows(desk.opens(f"{PAGE}/tests/{LINES}"), "Fix the skill")
    says(page, "Vendor list", "didn't follow the highlighted rule", "Update folder")
    assert "Kestrel Supply" in [one.text for one in page.tags("mark")]


# --- files


def test_keys_are_left_out_wherever_they_are(store):
    kept = {"p/.claude/skills/x/SKILL.md": SKILL, "p/.claude/skills/x/reference/build/prices.csv": b"a,b"}
    keys = ("skills/x/.env", "skills/x/.mcp.json", "skills/x/.git/config", "skills/.env")
    names = ("deploy.pem", "id_rsa", "reference/credentials.json", "reference/my-service-account-prod.json", "secrets.yaml")
    left_out = {**{f"p/.claude/{path}": b"KEY" for path in keys}, **{f"p/{name}": b"KEY" for name in names}}
    folder, _ = uploads.connect(store, {**kept, **left_out})
    assert folders.files(folder["path"]) == sorted(path.removeprefix("p/") for path in kept)


def test_a_skill_may_be_called_target_and_programs_can_start(store):
    sent = {"p/skills/target/SKILL.md": SKILL, "p/skills/target/scripts/sum.sh": b"#!/bin/sh\necho 1\n", "p/target/debug/x": b"1"}
    folder, _ = uploads.connect(store, sent)
    root = uploads.Path(folder["path"])
    assert folders.files(root) == ["skills/target/SKILL.md", "skills/target/scripts/sum.sh"]
    assert (root / "skills/target/scripts/sum.sh").stat().st_mode & 0o100


def test_too_many_files_say_so(desk):
    files = {f"p/skills/pay/{number}.md": b"" for number in range(uploads.MOST_FILES + 5)}
    assert desk.send(files).json() == {"problem": uploads.TOO_MANY}


def test_a_table_from_an_old_mac_is_a_table():
    [table] = papers.of_text("a.csv", "name,limit\rAcme,500\rBolt,20\r").parts
    assert len(table.rows) == 2


def test_a_document_full_of_spaces_opens_at_once():
    began = time.monotonic()
    papers.of_text("a.txt", " " * 50_000 + "b\nx")
    assert time.monotonic() - began < 2


def test_links_in_documents_show_where_they_lead_and_cannot_be_followed():
    [part] = papers.of_text("a.md", "[Pay here](https://evil.example/x) or <https://ok.example>, [b](javascript:alert)").parts
    assert "<a" not in part.html and "Pay here (https://evil.example/x) or https://ok.example" in part.html


# --- words


@pytest.mark.parametrize("problem, says_", [
    ("The new version can't be used: shown, 'marks': the test has no file 'inputs/other.md'", "didn’t fit your folder"),
    ("Drafting got no usable answer from Claude: it has no 20 situations", "didn’t fit your folder"),
    ("Not logged in · Please run /login", "isn’t logged in"),
    ("The usage limit was reached", "usage limit is reached"),
    ("KeyError", "Something went wrong"),
    (suite.CHANGED_MEANWHILE, suite.CHANGED_MEANWHILE),
    (None, "stopped"),
])  # fmt: skip
def test_people_read_what_they_can_do_and_not_what_broke(problem, says_):
    assert says_ in reasons.plain(problem)


def test_a_long_wait_names_the_day():
    from datetime import datetime, timedelta

    soon, later = datetime.now().replace(second=0), datetime.now() + timedelta(days=3)
    assert wording._when(soon) == f"at {soon:%H:%M}"
    assert f"{later:%A}" in wording._when(later)


def test_nothing_is_left_working(desk):
    desk.has_tests()
    assert not [row for row in desk.store.all("SELECT * FROM background_jobs WHERE state = 'working'")
                if background.get(desk.store, row["id"])["state"] == background.WORKING]  # fmt: skip
