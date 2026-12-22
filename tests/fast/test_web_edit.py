"""web-write: writing, drafting, approving and editing tests (docs/UI.md, "Changing"). Hooks and field names:
test_web_start.py.

**Where UI.md is silent**, these tests fix:
- "Draft for me" leads to the Drafts page, which shows the state of the drafting and then what came of it. Work that a
  killed process has left behind is shown there as interrupted, also when the page is opened from anywhere else.
- A test that a person writes is a draft like any other (DESIGN.md, "Approval"). Its form begins with the check that
  the folder's skills are used, so that nobody has to know that rule.
- Editing an approved test keeps it approved (decision 14). Its address stays, also under a new title.
- "Approve all" approves the versions that were on the page. A draft that was changed or added since then waits.
- "Approve all and run" runs the tests that it has just approved, not those that were approved before.
- Saving without a change makes no new version. What the form doesn't show (how the test starts, its workspace, the
  ids and sources of its criteria) stays as it is, and so does a file that nobody changed, to the byte.
- A refused save shows the version that somebody else saved. Saving once more then replaces it, now knowingly; the
  other version stays in the history.
- A draft that was approved or edited meanwhile isn't deleted by an old page.
- An old page is about the test that it showed. A new test with the same address, and even with the same number in the
  database, is another one.
- "Approve all and run" on an old page may run the version that it named or refuse; both are fine.
- A test that was deleted while somebody edited it isn't written again. The form comes back with the reason.
"""

import json

import pytest
from form_kit import Form, dies_after, job_states, opened, sent_together, settled, snapshot, told
from grading_kit import CAUSE, LIMITED, OUT_OF_ORDER, USED, WROTE_REPORT, passed
from sample_folder import MODEL
from test_drafting import draft, drafts
from web_kit import FOLDER, says, says_not, words

from evalcore import cases

TESTS, DRAFTS = f"{FOLDER}/tests", f"{FOLDER}/drafts"
BINARY = b"\x89PNG\r\n\x1a\n\x00\xff"
WINDOWS_TEXT = b"date,amount\r\n2026-11-30,25.00\r\n"
NOT_CHECKED = "To be checked: this test was made from a run."

RULES = {
    "skill_used": {"any_of": ["gl-recon"]},
    "tool_called": {"tool": "mcp__internal-gl__get_balances", "args": {"account": "^1000$"}, "min": 1},
    "tool_not_called": {"tool": "*post_journal"},
    "args_cover": {"tool": "*get_balances", "arg": "account", "values": ["1000", "2026-11-30"]},
    "step_order": {"first": {"tool": "Read"}, "then": {"file": "report.md"}, "position": "before_first"},
    "file_exists": {"path": "report.md"},
    "file_changed": {"path": "out/*.csv"},
    "file_unchanged": {"path": "inputs/statement.csv"},
    "json_field": {"path": "out.json", "field": "a.b", "equals": None},
    "text": {"in": "final", "none": ["approved"], "regex": "(?i)wire\\s+fee"},
    "numbers": {"in": "outputs", "values": [4321.17, -2], "tolerance": 0.01, "signed": True},
    "table_rows": {"path": "t.xlsx", "key": "account", "expected": [{"account": "1000", "sum": 1}], "columns": ["sum"]},
    "table_sorted": {"path": "t.xlsx", "column": "sum", "by": "abs", "order": "desc"},
    "command": {"run": "dbt build", "expect_exit": 0},
    "sql": {"database": "shop.duckdb", "query": "select '007'", "expect": [["007"]]},
    "limits": {"max_turns": 30},
}


def edit_form(site, slug="november"):
    return opened(site, f"{TESTS}/{slug}", "edit-test", "test-form")


def new_form(site):
    add = site.get(TESTS).hook("add-tests").attrs["href"]
    return opened(site, add, "write-test", "test-form")


def stored(site, slug="november"):
    return cases.find(site.store, "gl-reconciler", slug)


def edited(site, slug="november", **changes):
    """What somebody else saves meanwhile."""
    site.lab.edit(stored(site, slug)["id"], **changes)


def versions_of(site, slug="november"):
    rows = site.store.all("SELECT doc_json FROM case_versions WHERE case_id = ? ORDER BY version",
                          (stored(site, slug)["id"],))  # fmt: skip
    return [json.loads(row["doc_json"]) for row in rows]


def number_of(form, text):
    """The number of the criterion with this text."""
    [found] = [
        name.split("-")[1]
        for name, values in form.values.items()
        if name.startswith("criterion-") and name.endswith("-text") and values == [text]
    ]
    return found


def last_row(form, kind):
    """The highest number among the files or criteria on the form."""
    return max(int(name.split("-")[1]) for name in form.values if name.startswith(f"{kind}-"))


# --- editing ------------------------------------------------------------------------------


@pytest.fixture
def full_test(site):
    """Something of everything that a test can have."""

    def add(name, data):
        return {"path": f"inputs/{name}", **cases.add_file(site.store, name, data)}

    rules = [
        {"id": name, "text": f"Rule {name}", "kind": "rule", "because": "The folder says so.", "stage": None,
         "rule": {"type": name, **settings}}
        for name, settings in RULES.items()
    ]  # fmt: skip
    site.lab.case(
        "november",
        [*rules, {**CAUSE, "because": "Step 3"}],
        prompt="\n  Reconcile <November> & \"December\".\n\nWrite report.md.\n",
        start={"how": "named", "name": "gl:gl-recon"},
        workspace="shop",
        files=[add("statement.csv", WINDOWS_TEXT), add("scan.png", BINARY),
               {"path": "policy.txt", "from": "folder:assets/policy.txt"}],
        tools={"internal-gl": {"tables": {"balances": [{"account": "007", "day": "2026-11-30", "amount": 4321.17}]},
                               "errors": {"post_journal": "Closed: no"}}},
        run={"tries": 4, "timeout_s": 600},
    )  # fmt: skip
    return stored(site)["doc"]


def test_the_form_shows_the_whole_test(site, full_test):
    form = edit_form(site)

    for name in ("title", "prompt", "expected"):
        assert form.value(name) == full_test[name]
    assert cases.parse_yaml(form.value("tools")) == full_test["tools"]
    assert (form.value("tries"), form.value("timeout_s")) == ("4", "600")
    assert form.value("file-1-path") == "inputs/statement.csv"
    assert form.value("file-1-text") == WINDOWS_TEXT.decode().replace("\r\n", "\n")
    assert not form.controls("file-2-text"), "nobody can edit a picture as text"
    assert (form.value("file-2-path"), form.value("file-3-path")) == ("inputs/scan.png", "policy.txt")
    says(form, "assets/policy.txt")
    for number, (name, settings) in enumerate(RULES.items(), 1):
        assert form.value(f"criterion-{number}-text") == f"Rule {name}"
        assert (form.value(f"criterion-{number}-kind"), form.value(f"criterion-{number}-type")) == ("rule", name)
        assert cases.parse_yaml(form.value(f"criterion-{number}-settings")) == settings
        assert set(RULES) == set(cases.RULE_FIELDS) <= set(form.choices(f"criterion-{number}-type"))
    judged = number_of(form, CAUSE["text"])
    assert form.value(f"criterion-{judged}-kind") == "ai"
    assert form.value(f"criterion-{judged}-instructions") == CAUSE["instructions"]
    assert form.value(f"criterion-{judged}-stage") == "trace"
    assert set(form.choices(f"criterion-{judged}-stage")) == {"", "pull", "trace"}


def test_saving_without_a_change_changes_nothing(site, full_test):
    edit_form(site).submit()
    assert versions_of(site) == [full_test]


def test_what_a_test_does_not_say_is_not_added_to_it(site):
    """No files, no tool data, no run settings."""
    site.lab.case("november", [CAUSE, {name: value for name, value in USED.items() if name != "stage"}], tools={})
    before = versions_of(site)
    edit_form(site).submit()
    assert versions_of(site) == before


def test_a_change_makes_a_new_version_and_leaves_the_rest_alone(site, full_test):
    page = edit_form(site).fill(title="Reconcile it all").submit()

    says(page, "Reconcile it all")
    assert versions_of(site) == [full_test, {**full_test, "title": "Reconcile it all"}]


def test_every_part_can_be_changed(site):
    site.lab.case("november", [USED, WROTE_REPORT, CAUSE])
    form = edit_form(site)
    rule, judged = number_of(form, WROTE_REPORT["text"]), number_of(form, CAUSE["text"])

    form.fill(
        {
            f"criterion-{rule}-text": "Lists the fee", f"criterion-{rule}-type": "text",
            f"criterion-{rule}-settings": "in: final\nall: [fee]\n", f"criterion-{rule}-stage": "trace",
            f"criterion-{judged}-instructions": "Look at\nboth days.", f"criterion-{judged}-stage": "",
        },
        prompt="Do it.\nNow.", expected="Two breaks.", tries=2, timeout_s=120,
        tools="internal-gl:\n  tables:\n    balances:\n      - {account: 007, day: 2026-11-30}\n",
    ).submit()  # fmt: skip

    doc = stored(site)["doc"]
    assert (doc["prompt"], doc["expected"]) == ("Do it.\nNow.", "Two breaks.")
    assert doc["run"] == {"tries": 2, "timeout_s": 120}
    assert doc["tools"]["internal-gl"]["tables"]["balances"][0]["day"] == "2026-11-30"
    used, listed, cause = doc["criteria"]
    assert used == USED
    assert (listed["id"], listed["text"], listed["stage"]) == ("report", "Lists the fee", "trace")
    assert listed["rule"] == {"type": "text", "in": "final", "all": ["fee"]}
    assert (cause["id"], cause["instructions"], cause.get("stage")) == ("cause", "Look at\nboth days.", None)


def test_a_rule_can_become_a_judgment_and_the_other_way_round(site):
    site.lab.case("november", [USED, WROTE_REPORT, CAUSE])
    form = edit_form(site)
    rule, judged = number_of(form, WROTE_REPORT["text"]), number_of(form, CAUSE["text"])

    form.fill(
        {
            f"criterion-{rule}-kind": "ai", f"criterion-{rule}-instructions": "Any report will do.",
            f"criterion-{judged}-kind": "rule", f"criterion-{judged}-type": "file_exists",
            f"criterion-{judged}-settings": "path: cause.md",
        }
    ).submit()  # fmt: skip

    _, report, cause = stored(site)["doc"]["criteria"]
    assert (report["kind"], report["instructions"], report.get("rule")) == ("ai", "Any report will do.", None)
    assert (cause["kind"], cause["rule"]) == ("rule", {"type": "file_exists", "path": "cause.md"})
    assert not cause.get("instructions")


def test_criteria_and_files_can_be_added_and_removed(site):
    statement = {"path": "inputs/statement.csv", **cases.add_file(site.store, "statement.csv", WINDOWS_TEXT)}
    picture = {"path": "inputs/scan.png", **cases.add_file(site.store, "scan.png", BINARY)}
    site.lab.case("november", [USED, WROTE_REPORT], files=[statement, picture])

    form = edit_form(site).fill(title="With more in it").press("add-criterion").press("add-criterion")
    assert form.value("title") == "With more in it"
    second = last_row(form, "criterion")
    for number in (second - 1, second):
        form.fill({f"criterion-{number}-text": "Is polite", f"criterion-{number}-kind": "ai",
                   f"criterion-{number}-instructions": f"A greeting, {number}."})  # fmt: skip
    form.fill({f"criterion-{number_of(form, WROTE_REPORT['text'])}-remove": form.choices("criterion-2-remove")[0]})
    form = form.press("add-file")
    new = last_row(form, "file")
    form.fill({f"file-{new}-path": "inputs/new.txt", f"file-{new}-text": "One\nTwo\n",
               "file-1-remove": form.choices("file-1-remove")[0]})  # fmt: skip
    form.submit()

    doc = stored(site)["doc"]
    assert [one["text"] for one in doc["criteria"]] == [USED["text"], "Is polite", "Is polite"]
    assert len({one["id"] for one in doc["criteria"]}) == 3, "two of the same name are still two"
    assert doc["files"][0] == picture and len(doc["files"]) == 2
    files = cases.resolve_files(site.store, doc, site.version_dir())
    assert files["inputs/new.txt"].read_bytes() == b"One\nTwo\n"


def test_the_text_of_a_file_can_be_changed(site, full_test):
    edit_form(site).fill({"file-1-text": "date,amount\n2026-12-01,30.00\n"}).submit()

    doc = stored(site)["doc"]
    files = cases.resolve_files(site.store, doc, site.version_dir())
    assert files["inputs/statement.csv"].read_bytes().replace(b"\r\n", b"\n") == b"date,amount\n2026-12-01,30.00\n"
    assert files["inputs/scan.png"].read_bytes() == BINARY
    assert doc["files"][1:] == full_test["files"][1:]


@pytest.mark.parametrize("field, typed, said", [
    ("title", " ", ""), ("prompt", "", ""), ("expected", "\n", ""),
    ("tools", "internal-gl: [", "yaml"), ("tools", "nowhere: {tables: {}}", "nowhere"),
    ("tools", "internal-gl:\n  tables:\n    payments: []", "payments"),
    ("tries", "0", "10"), ("tries", "often", "10"), ("timeout_s", "5", "30"),
    ("file-1-path", "../secret.txt", "inside"), ("file-1-path", "/etc/hosts", "inside"), ("file-1-path", "", ""),
    ("file-2-path", "Inputs/A.txt", "another file"),
    ("criterion-1-settings", "any_of: []", "any_of"),
    ("criterion-2-text", "", ""), ("criterion-2-settings", "path: [", "yaml"), ("criterion-2-settings", "", "path"),
    ("criterion-2-settings", "path: ../../x", "inside"), ("criterion-2-settings", "- report.md", ""),
    ("criterion-2-settings", "path: a.md\npath: b.md", "repeated"),
    ("criterion-2-settings", "path: a.md\ncolour: red", "colour"),
    ("criterion-3-text", "  ", ""), ("criterion-3-instructions", "", "instructions"),
])  # fmt: skip
def test_a_mistake_is_told_beside_its_field_and_nothing_is_lost(site, field, typed, said):
    files = [{"path": f"inputs/{name}.txt", **cases.add_file(site.store, name, b"x")} for name in ("a", "b")]
    site.lab.case("november", [USED, WROTE_REPORT, CAUSE], files=files, run={"tries": 3, "timeout_s": 600})
    form = edit_form(site).fill(expected="Typed with care.\n\n  Indented <b>.")

    again = form.fill({field: typed}).refused()

    problem = again.problem(field)
    says(problem, said)
    says_not(problem, "Traceback", "criterion-2", "doc_json")
    again.fill(title="Good again", prompt="Good again", expected="Good again", tools="", tries=1, timeout_s=60)
    again.fill({"file-1-path": "a.txt", "file-2-path": "b.txt", "criterion-1-settings": "any_of: [gl-recon]",
                "criterion-2-text": "Good", "criterion-2-settings": "path: a.md", "criterion-3-text": "Good",
                "criterion-3-instructions": "Good"}).submit()  # fmt: skip
    assert stored(site)["version"] == 2, "the form that came back can be sent"


def test_several_mistakes_are_told_at_once(site):
    site.lab.case("november", [USED, CAUSE])
    again = edit_form(site).fill({"criterion-2-instructions": ""}, title="", tries=99).refused()
    assert again.problem("title") and again.problem("tries") and again.problem("criterion-2-instructions")


def test_a_stage_that_the_folder_does_not_have_is_refused(site):
    site.lab.case("november", [USED])
    form = edit_form(site).forge({"criterion-1-stage": "nowhere"})
    before = snapshot(site.store)
    assert 400 <= form.send().status_code < 500
    assert snapshot(site.store) == before


def test_a_test_always_checks_that_the_skills_are_used(site):
    site.lab.case("november", [USED, WROTE_REPORT])
    form = edit_form(site)
    form.fill({"criterion-1-remove": form.choices("criterion-1-remove")[0]})

    page = form.refused().page

    says(" ".join(one.text for one in page.hooks("problem")), "skill")


def test_editing_keeps_the_approval_and_the_address(site):
    case_id = site.lab.case("november", [USED, CAUSE])
    site.batch({case_id: [passed()]})

    edit_form(site).fill(title="Reconcile it again").submit()

    now = stored(site)
    assert (now["id"], now["version"], now["status"]) == (case_id, 2, "approved")
    assert now["approved_by"] and now["approved_at"]
    says(site.get(TESTS).entry("test", "Reconcile it again"), "The test changed since this ran")
    says(site.get(f"{TESTS}/november"), "The test changed since this ran")


def test_an_edited_draft_is_still_a_draft(site):
    site.lab.sample.add_case("november", approved=False)
    edit_form(site).fill(title="A better title").submit()
    assert stored(site)["status"] == "draft"
    assert site.get(DRAFTS).entry("draft", "A better title")


@pytest.mark.parametrize("slug", ["nowhere", "for-one-session"])
def test_only_tests_of_the_folder_can_be_edited(site, slug):
    checks = cases.save(site.store, "gl-reconciler", {**draft("for-one-session"), "files": []}, source="run_checks")
    assert checks["slug"] == "for-one-session"
    ours = site.lab.case("november")
    theirs = checks["id"] if slug == checks["slug"] else 999

    site.get(f"{TESTS}/{slug}/edit", status=404)

    before = snapshot(site.store)
    assert edit_form(site).aim(("november", slug), (ours, theirs)).fill(title="Changed").send().status_code == 404
    assert snapshot(site.store) == before


# --- two edits at once --------------------------------------------------------------------


def test_the_later_of_two_edits_is_refused_with_both_shown(site):
    site.lab.case("november")
    mine, theirs = edit_form(site), edit_form(site)
    theirs.fill(title="Their title", prompt="Their request").submit()

    again = mine.fill(title="My title", expected="My result").refused()

    says(again.page.hook("newer"), "Their title", "Their request")
    assert again.value("title") == "My title"
    says(again.page, words(r"\bchanged\b|\bnewer\b"))
    assert stored(site)["doc"]["title"] == "Their title"

    again.submit()
    assert [doc["title"] for doc in versions_of(site)] == ["Reconcile November", "Their title", "My title"]


def test_the_same_edit_by_two_people_is_told(site):
    """Nothing is lost, but the second person has to know what became of their click."""
    site.lab.case("november")
    forms = [edit_form(site).fill(title="The same title") for _ in range(2)]
    forms[0].submit()

    page = forms[1].outcome()

    if not words(r"nothing (was|has been|has) changed").search(page.text):
        told(page, forms[1].page)
    assert [doc["title"] for doc in versions_of(site)] == ["Reconcile November", "The same title"]


def test_another_order_of_the_checks_is_a_change_too(site):
    site.lab.case("november", [USED, WROTE_REPORT, CAUSE])
    mine = edit_form(site)
    edited(site, criteria=[CAUSE, USED, WROTE_REPORT])

    told(mine.refused().page, mine.page)

    assert [one["id"] for one in stored(site)["doc"]["criteria"]] == ["cause", "used", "report"]


def test_after_a_refusal_a_third_edit_is_noticed_too(site):
    site.lab.case("november")
    mine = edit_form(site).fill(title="My title")
    edited(site, title="Their title")
    again = mine.refused()
    edited(site, title="Another title")

    says(again.refused().page.hook("newer"), "Another title")


def test_a_mistake_does_not_hide_that_the_test_was_changed_meanwhile(site):
    """The form that comes back still knows which version it was opened with."""
    site.lab.case("november")
    again = edit_form(site).fill(title="").refused()
    edited(site, title="Their title")

    again.fill(title="My title").refused()

    assert stored(site)["doc"]["title"] == "Their title"


OTHER_STATEMENT = b"date,amount\n2026-12-05,88.41\n"


@pytest.mark.parametrize("part, shown", [
    ("files", ["inputs/december.csv", "88.41"]), ("tools", ["balances", "7319.55"]), ("rule", ["other-report.md"]),
    ("instructions", ["Only the second day counts."]), ("run", [words(r"\b7\b"), words(r"\b1[,.]?234\b")]),
])  # fmt: skip
def test_a_conflict_shows_every_part_that_the_other_person_changed(site, part, shown):
    """Saving once more replaces it, so nobody may have to guess what is lost."""
    site.lab.case("november", [USED, WROTE_REPORT, CAUSE], run={"tries": 3, "timeout_s": 600})
    mine = edit_form(site).fill(title="My title")
    december = cases.add_file(site.store, "december.csv", OTHER_STATEMENT)
    other_rule = {"type": "file_exists", "path": "other-report.md"}
    change = {
        "files": {"files": [{"path": "inputs/december.csv", **december}]},
        "tools": {"tools": {"internal-gl": {"tables": {"balances": [{"account": "1000", "amount": 7319.55}]}}}},
        "rule": {"criteria": [USED, {**WROTE_REPORT, "rule": other_rule}, CAUSE]},
        "instructions": {"criteria": [USED, WROTE_REPORT, {**CAUSE, "instructions": "Only the second day counts."}]},
        "run": {"run": {"tries": 7, "timeout_s": 1234}},
    }[part]  # fmt: skip
    edited(site, **change)

    says(mine.refused().page.hook("newer"), *shown)


def test_a_change_after_going_back_is_not_dropped(site):
    """The browser's Back brings the form as it was filled in, with its key."""
    site.lab.case("november")
    form = edit_form(site).fill(title="First title")
    form.submit()

    again = form.fill(title="Second title").sent_before()

    assert stored(site)["doc"]["title"] == "First title"
    if again.send().status_code != 303:  # the version that was saved before may be shown first
        again = again.refused()
        says(again.page.hook("newer"), "First title")
        again.submit()
    assert [doc["title"] for doc in versions_of(site)] == ["Reconcile November", "First title", "Second title"]


@pytest.mark.parametrize("is_retired", [False, True], ids=["deleted", "retired"])
def test_what_was_typed_outlives_the_deletion_of_the_test(site, is_retired):
    case_id = site.lab.sample.add_case("november", approved=is_retired)
    form = edit_form(site)
    before = form.page
    form.fill(title="My title", expected="Typed with care.")
    if is_retired:
        site.batch({case_id: [passed()]})
    cases.delete(site.store, case_id)

    told(form.refused().page, before)


@pytest.mark.parametrize("has", [["workspace", "start"], ["workspace"], ["start"], []], ids=" and ".join)
def test_what_a_deleted_test_can_not_pass_on_is_named(site, has):
    """The form doesn't show how a test starts, so nobody would notice that the new one starts differently."""
    parts = {"workspace": "shop", "start": {"how": "named", "name": "gl:gl-recon"}}
    case_id = site.lab.sample.add_case("november", approved=False, **{name: parts[name] for name in has})
    form = edit_form(site).fill(title="My title")
    cases.delete_draft(site.store, case_id)

    page = form.refused().page

    said = " ".join(one.text for one in page.hooks("problem"))
    says(said, "deleted")
    for name, pattern in {"workspace": r"\bworkspace\b", "start": r"\bstart(s|ed)?\b"}.items():
        (says if name in has else says_not)(said, words(pattern))


def test_a_refusal_without_a_reason_is_a_refusal(site, monkeypatch):
    """Such as an error without a text. The form must not be stored on the way to showing it again."""
    site.lab.case("november")
    form = edit_form(site).fill(title="My title")
    save, asked = cases.save, []

    def fails_once(*args, **options):
        asked.append(args)
        if len(asked) == 1:
            raise ValueError
        return save(*args, **options)

    monkeypatch.setattr(cases, "save", fails_once)

    page = form.refused().page

    assert asked, "this test proves nothing: saving goes another way"
    says(page, words(r"(nothing|not|n't) (was |been |be )?(yet )?saved"))
    assert len(versions_of(site)) == 1


def test_of_edits_at_the_same_moment_one_is_saved(site):
    site.lab.case("november")
    forms = [edit_form(site).fill(title=f"Title {number}") for number in range(5)]

    answers = [response.status_code for response in sent_together(forms)]

    assert len(versions_of(site)) == 2, "one replaced another without a word"
    assert sorted(code // 100 for code in answers) == [3, 4, 4, 4, 4]


# --- writing one --------------------------------------------------------------------------


def test_a_test_can_be_written_by_hand(site):
    form = new_form(site)
    assert (form.value("title"), form.value("prompt"), form.value("expected")) == ("", "", "")
    form.fill(title="The fee, twice", prompt="Reconcile it.", expected="One fee too many.")
    form = form.press("add-criterion")
    new = last_row(form, "criterion")
    form.fill({f"criterion-{new}-text": "Names the fee", f"criterion-{new}-kind": "ai",
               f"criterion-{new}-instructions": "Any words will do."})  # fmt: skip

    page = form.submit()

    says(page, "The fee, twice")
    [case] = cases.list_cases(site.store, "gl-reconciler")
    assert case["status"] == "draft"
    first, second = case["doc"]["criteria"]
    assert first["rule"] == {"type": "skill_used", "any_of": ["gl-recon"]}
    assert (second["text"], second["kind"], second["instructions"]) == ("Names the fee", "ai", "Any words will do.")
    Form(site, site.get(DRAFTS), "approve").submit()
    assert stored(site, case["slug"])["status"] == "approved"


def test_two_tests_with_one_title_get_two_addresses(site):
    for _ in range(2):
        new_form(site).fill(title="Same title", prompt="Do it.", expected="Done.").submit()
    slugs = [case["slug"] for case in cases.list_cases(site.store, "gl-reconciler")]
    assert len(set(slugs)) == 2


def test_a_double_click_writes_one_test(site):
    form = new_form(site).fill(title="Once", prompt="Do it.", expected="Done.")
    sent_together([form] * 3)
    assert len(cases.list_cases(site.store, "gl-reconciler")) == 1


def test_a_change_after_going_back_is_another_test(site):
    form = new_form(site).fill(title="The first", prompt="Do it.", expected="Done.")
    form.submit()

    again = form.fill(title="The second", expected="Done twice.").sent_before()

    assert len(cases.list_cases(site.store, "gl-reconciler")) == 1
    again.submit()
    titles = [case["doc"]["title"] for case in cases.list_cases(site.store, "gl-reconciler")]
    assert sorted(titles) == ["The first", "The second"]


def test_an_unfinished_test_is_not_stored(site):
    again = new_form(site).fill(title="Without a request").refused()
    assert again.problem("prompt") and again.problem("expected")
    assert again.fill(prompt="Do it.", expected="Done.").submit()


def test_there_are_three_ways_to_add_a_test(site):
    page = site.get(site.get(TESTS).hook("add-tests").attrs["href"])
    assert page.hook("draft-form") and page.hook("write-test")
    assert any("/runs" in href for _, href in page.links), "from a run"


# --- "Draft for me" -----------------------------------------------------------------------


def draft_form(site):
    return opened(site, TESTS, "add-tests", "draft-form")


def test_drafting_runs_in_the_background_and_shows_what_came_of_it(site, ai):
    lost = draft("lost", title="Lost", criteria=[USED, {**CAUSE, "stage": "nowhere"}])
    ai.answers(drafts(draft("clean-day"), lost, times=1, sleep_s=1), drafts(lost))
    form = draft_form(site)
    says(form, "subscription")

    page = form.fill(n=2).submit()

    assert page.address.partition("?")[0].endswith(DRAFTS)
    assert job_states(page) == ["working"]
    assert not page.hooks("draft")
    page = settled(site, page.address)
    assert job_states(page) == ["done"]
    says(page.hook("job"), "Lost", "nowhere")
    [row] = page.hooks("draft")
    says(row, "The case clean-day", "The wire fee is on the statement twice", words(r"\b2 (checks|criteria)"))
    says(site.get(TESTS), "1 draft")


def test_no_more_are_kept_than_asked_for(site, ai):
    ai.answers(drafts(draft("one"), draft("two")))
    page = settled(site, draft_form(site).fill(n=1).submit().address)
    assert len(page.hooks("draft")) == 1


@pytest.mark.parametrize("n", ["0", "6", "10", "-1", "2.5", "some", ""])
def test_one_to_five_can_be_asked_for(site, ai, n):
    form = draft_form(site)
    assert 1 <= int(form.value("n")) <= 5
    if form.controls("n")[0].tag == "select":
        assert form.choices("n") == ["1", "2", "3", "4", "5"]

    assert form.forge(n=n).refused_or_forged("n")

    assert not ai.calls and not job_states(site.get(DRAFTS))


@pytest.mark.parametrize("trouble, said", [(LIMITED, "limit"), (OUT_OF_ORDER, "out of order")])
def test_trouble_with_drafting_is_shown(site, ai, trouble, said):
    ai.answers(trouble)

    page = settled(site, draft_form(site).fill(n=1).submit().address)

    assert job_states(page) == ["failed"]
    says(page.hook("job"), said)
    assert not page.hooks("draft")


def test_drafting_that_is_started_twice_runs_once(site, ai):
    ai.answers(drafts(draft(), sleep_s=1))
    form = draft_form(site).fill(n=1)

    for response in [*sent_together([form] * 3), draft_form(site).fill(n=1).send()]:
        form.landing(response)

    page = settled(site, DRAFTS)
    assert len(ai.calls) == 1 and len(page.hooks("draft")) == 1


def test_drafting_that_a_restart_has_stopped_is_shown_as_interrupted(site, ai, tmp_path):
    ai.answers(drafts(draft(), sleep_s=1))
    start = 'opened(site, FOLDER + "/tests", "add-tests", "draft-form").fill(n=1).submit()'
    dies_after(site, tmp_path / "scratch", start)

    page = site.get(DRAFTS)

    assert job_states(page) == ["interrupted"]
    says(page.hook("job"), words("interrupted|stopped"))
    ai.answers(drafts(draft()))
    draft_form(site).fill(n=1).submit()
    page = settled(site, DRAFTS)
    assert job_states(page) == ["done"] and len(page.hooks("draft")) == 1


# --- the Drafts page ----------------------------------------------------------------------


@pytest.fixture
def three_drafts(site):
    """Two are ready, and one was made from a run and never looked at. Beside them, what isn't a draft."""
    site.lab.case("old", title="Approved long ago")
    for slug in ("fees", "freight"):
        site.lab.sample.add_case(slug, approved=False, title=f"The {slug} case", expected=f"Finds the {slug}.")
    site.lab.sample.add_case("raw", approved=False, title="From a session", expected=NOT_CHECKED)
    checks = {**draft("checks"), "title": "For one session only", "files": []}
    cases.save(site.store, "gl-reconciler", checks, source="run_checks")
    return site


def statuses(site):
    return {case["slug"]: case["status"] for case in cases.list_cases(site.store, "gl-reconciler")}


def form_of(site, title, hook):
    page = site.get(DRAFTS)
    return Form(site, page, hook, inside=page.entry("draft", title))


def test_the_drafts_that_wait_are_listed(three_drafts):
    site = three_drafts
    page = site.get(DRAFTS)

    assert len(page.hooks("draft")) == 3
    says(page.entry("draft", "The fees case"), "Finds the fees.", words(r"\b1 (check|criterion)\b"))
    says_not(page, "For one session only", "Approved long ago")
    row = page.entry("draft", "The fees case")
    assert opened_from(site, row).value("title") == "The fees case"
    tests = site.get(TESTS)
    says(tests, "3 drafts")
    assert site.get(tests.link("drafts")).hooks("draft")


def opened_from(site, row):
    return Form(site, site.get(row.hook("edit-test").attrs["href"]), "test-form")


def test_the_page_says_what_the_drafting_model_saw_by_name_only(site):
    site.edit_folder({".mcp.json": json.dumps({"key": "secret-4711"})})
    cases.save(site.store, "gl-reconciler", {**draft(), "files": []}, source="drafted", source_ref="2")

    page = site.get(DRAFTS)

    says(page, ".mcp.json", words(r"by name|only (its|their|the) names?"))
    says_not(page, "secret-4711")


def test_a_draft_can_be_approved(three_drafts):
    site = three_drafts
    page = form_of(site, "The fees case", "approve").submit()

    assert statuses(site) == {"old": "approved", "fees": "approved", "freight": "draft", "raw": "draft",
                              "checks": "draft"}  # fmt: skip
    assert stored(site, "fees")["approved_by"]
    assert "The fees case" not in [row.text for row in page.hooks("draft")]
    assert len(site.get(DRAFTS).hooks("draft")) == 2
    says(site.get(TESTS), "The fees case", "2 drafts")


def test_a_draft_that_still_needs_work_can_not_be_approved(three_drafts):
    site = three_drafts
    page = site.get(DRAFTS)
    row = page.entry("draft", "From a session")
    says(row, cases.TO_BE_CHECKED)
    if row.hooks("approve"):
        says(Form(site, page, "approve", inside=row).outcome(), cases.TO_BE_CHECKED)
    assert statuses(site)["raw"] == "draft"

    opened_from(site, row).fill(expected="Finds two breaks.").submit()
    form_of(site, "From a session", "approve").submit()
    assert statuses(site)["raw"] == "approved"


def test_only_what_was_on_the_page_is_approved(three_drafts):
    site = three_drafts
    form = form_of(site, "The fees case", "approve")
    edited(site, "fees", prompt="Something that nobody has read")

    says(form.outcome(), words("changed|newer"))

    assert statuses(site)["fees"] == "draft"


@pytest.mark.parametrize("hook", ["approve", "delete-draft"])
def test_an_unknown_draft_gives_a_404(three_drafts, hook):
    site = three_drafts
    form = form_of(site, "The fees case", hook)
    id = stored(site, "fees")["id"]
    before = snapshot(site.store)

    assert form.aim(("fees", "nowhere"), (id, 999)).send().status_code == 404
    assert snapshot(site.store) == before


def test_approve_all_approves_what_it_can_and_names_the_rest(three_drafts):
    site = three_drafts
    page = Form(site, site.get(DRAFTS), "approve-all").submit()

    assert statuses(site) == {"old": "approved", "fees": "approved", "freight": "approved", "raw": "draft",
                              "checks": "draft"}  # fmt: skip
    says(page, "From a session", cases.TO_BE_CHECKED)
    assert not site.store.all("SELECT * FROM batches")


def test_approve_all_approves_only_what_was_on_the_page(three_drafts):
    site = three_drafts
    form = Form(site, site.get(DRAFTS), "approve-all")
    edited(site, "fees", prompt="Something that nobody has read")
    site.lab.sample.add_case("late", approved=False, title="A late one")

    says(form.submit(), "The fees case")

    now = statuses(site)
    assert (now["fees"], now["late"], now["freight"]) == ("draft", "draft", "approved")


def queued(site):
    rows = site.store.all("SELECT c.slug, r.model, r.try_no FROM runs r JOIN cases c ON c.id = r.case_id")
    return sorted(tuple(row.values()) for row in rows)


def test_approve_all_and_run_runs_what_it_approved(three_drafts):
    site = three_drafts
    form = Form(site, site.get(DRAFTS), "approve-and-run")
    says(form, "subscription")
    assert (form.value("tries"), bool(form.values["models"])) == ("3", True)

    page = form.fill(models=[MODEL], tries=2).submit()

    assert queued(site) == [(slug, MODEL, number) for slug in ("fees", "freight") for number in (1, 2)]
    says(page, "From a session")
    assert statuses(site)["raw"] == "draft"
    says(site.get(TESTS).hook("progress"), "0 of 4")


def test_approve_all_and_run_starts_once(three_drafts):
    site = three_drafts
    form = Form(site, site.get(DRAFTS), "approve-and-run").fill(models=[MODEL], tries=1)

    for response in [*sent_together([form] * 3), form.send()]:
        assert response.status_code < 500

    assert len(site.store.all("SELECT * FROM batches")) == 1


def test_without_a_model_nothing_is_approved_either(three_drafts):
    form = Form(three_drafts, three_drafts.get(DRAFTS), "approve-and-run")
    assert form.fill(models=[]).refused().problem("models")


def test_nothing_runs_if_nothing_could_be_approved(site):
    site.lab.case("old")
    site.lab.sample.add_case("raw", approved=False, title="From a session", expected=NOT_CHECKED)

    says(Form(site, site.get(DRAFTS), "approve-and-run").fill(models=[MODEL]).outcome(), "From a session")

    assert not site.store.all("SELECT * FROM batches")


def test_a_draft_can_be_deleted(three_drafts):
    site = three_drafts
    form_of(site, "The fees case", "delete-draft").submit()

    assert len(site.get(DRAFTS).hooks("draft")) == 2
    assert "fees" not in statuses(site)
    site.get(f"{TESTS}/fees", status=404)


def test_an_old_page_does_not_delete_an_approved_test(three_drafts):
    site = three_drafts
    form = form_of(site, "The fees case", "delete-draft")
    cases.approve(site.store, stored(site, "fees")["id"], "Ansh", 1)

    says(form.outcome(), "approved")

    assert statuses(site)["fees"] == "approved"


def test_an_old_page_does_not_delete_a_draft_that_was_edited(three_drafts):
    site = three_drafts
    form = form_of(site, "The fees case", "delete-draft")
    edited(site, "fees", prompt="Work that nobody wants to lose")

    told(form.outcome(), form.page)

    assert stored(site, "fees")["doc"]["prompt"] == "Work that nobody wants to lose"


OLD_FORMS = {
    "approve": lambda site: form_of(site, "The fees case", "approve"),
    "approve-all": lambda site: Form(site, site.get(DRAFTS), "approve-all"),
    "approve-and-run": lambda site: Form(site, site.get(DRAFTS), "approve-and-run").fill(models=[MODEL], tries=1),
    "delete-draft": lambda site: form_of(site, "The fees case", "delete-draft"),
    "test-form": lambda site: edit_form(site, "fees"),
}


def tests_and_runs(site):
    return {table: rows for table, rows in snapshot(site.store).items()
            if table in ("cases", "case_versions", "batches", "runs")}  # fmt: skip


@pytest.mark.parametrize("has_same_id", [True, False], ids=["the same id", "another id"])
@pytest.mark.parametrize("hook", OLD_FORMS)
def test_an_old_page_does_nothing_to_another_test_of_the_same_name(site, hook, has_same_id):
    """SQLite gives the id of the last row again after it was deleted."""
    fees = site.lab.sample.add_case("fees", approved=False, title="The fees case")
    if not has_same_id:
        site.lab.case("later", title="Written after it")
    form = OLD_FORMS[hook](site)
    before = form.page
    cases.delete_draft(site.store, fees)
    new = site.lab.sample.add_case("fees", approved=False, title="Other fees", prompt="Nobody has read this.")
    assert (new == fees) == has_same_id and stored(site, "fees")["version"] == 1
    was = tests_and_runs(site)

    if hook == "test-form":
        page = form.fill(title="My title", expected="Typed with care.").refused().page
    else:
        page = form.outcome()

    assert tests_and_runs(site) == was
    told(page, before)


@pytest.mark.parametrize("hook", ["approve", "approve-all", "approve-and-run"])
def test_an_old_page_does_not_bring_a_deleted_test_back(site, hook):
    """It was approved, has run and was then deleted. Its runs keep it as retired."""
    fees = site.lab.sample.add_case("fees", approved=False, title="The fees case")
    form = OLD_FORMS[hook](site)
    cases.approve(site.store, fees, "Ansh", 1)
    site.batch({fees: [passed()]})
    cases.delete(site.store, fees)
    was = tests_and_runs(site)
    assert statuses(site) == {"fees": "retired"}

    page = form.outcome()

    assert tests_and_runs(site) == was
    told(page, form.page)


def test_approve_all_and_run_never_runs_another_version_than_it_said(three_drafts):
    site = three_drafts
    form = OLD_FORMS["approve-and-run"](site)
    says(form, words(r"\bv1\b"))
    before = statuses(site)
    site.edit_folder({"assets/policy.txt": "Tolerance: 0.75\n"})

    page = form.outcome()

    ran = site.store.all("SELECT DISTINCT v.number FROM runs r JOIN folder_versions v ON v.id = r.version_id")
    if ran:
        assert [row["number"] for row in ran] == [1], "it ran a version that the page didn't name"
    else:
        told(page, form.page)
        assert statuses(site) == before


def test_without_drafts_the_page_says_so(site):
    page = site.get(DRAFTS)
    says(page, words(r"no (tests? )?drafts|nothing (is )?wait"))
    assert not page.hooks("approve-all") and not page.hooks("approve-and-run")


def test_the_drafts_of_an_unknown_folder_give_a_404(site):
    site.get(DRAFTS)
    site.get("/folders/nowhere/drafts", status=404)
